"""YouTube 频道 Atom Feed 客户端与视频采集器。"""

from __future__ import annotations

from datetime import datetime, timezone
from html import unescape
import random
import re
import time
from typing import Any, Callable
from urllib.error import HTTPError, URLError
from urllib.request import Request, build_opener
import xml.etree.ElementTree as ElementTree

from ..creator_service import CreatorCoverageGap, CreatorWindow
from ..creator_urls import extract_youtube_channel_id
from ..models import CreatorAccount, CreatorUpdate


YOUTUBE_FEED_API = "https://www.youtube.com/feeds/videos.xml"


YOUTUBE_USER_AGENT = "DailyIntelligence/creator-updates"


DEFAULT_TIMEOUT_SECONDS = 15


DEFAULT_RETRIES = 2


YOUTUBE_FEED_VISIBLE_LIMIT = 15


class CreatorHttpError(RuntimeError):
    """表示创作者平台请求失败或返回了不可解析的数据。"""

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        url: str | None = None,
        retry_after: str | None = None,
    ) -> None:
        """保存可供上层分类的 HTTP 状态和脱敏 URL。"""
        self.status_code = status_code
        self.url = url.split('?')[0] if url else None
        self.retry_after = retry_after
        super().__init__(message)


class _HttpClient:
    """提供可注入 opener、有限重试和退避的标准库 HTTP 基类。"""

    def __init__(
        self,
        opener: Any | None = None,
        retries: int = DEFAULT_RETRIES,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        sleep: Callable[[float], None] | None = None,
    ) -> None:
        """初始化可测试的 HTTP 客户端。"""
        self.opener = opener or build_opener()
        self.retries = max(
            0,
            retries,
        )
        self.timeout = timeout
        self.sleep = sleep or time.sleep

    def _request_bytes(
        self,
        url: str,
        headers: dict[str, str] | None = None,
        *,
        response_headers: dict[str, str] | None = None,
        single_attempt: bool = False,
    ) -> bytes:
        """发送 GET 请求并对临时失败执行有限指数退避。"""
        last_error: Exception | None = None
        retries = 0 if single_attempt else self.retries
        for attempt in range(retries + 1):
            request = Request(
                url,
                headers=headers or {},
                method="GET",
            )
            try:
                response = self.opener.open(
                    request,
                    timeout=self.timeout,
                )
                try:
                    if response_headers is not None:
                        received = getattr(response, "headers", None)
                        retry_after = received.get("Retry-After") if received else None
                        if retry_after:
                            response_headers["Retry-After"] = retry_after
                    return response.read()
                finally:
                    close = getattr(
                        response,
                        "close",
                        None,
                    )
                    if close:
                        close()
            except HTTPError as error:
                last_error = error
                retry_after = error.headers.get("Retry-After") if error.headers else None
                error.close()
                retryable = error.code in {
                    408,
                    425,
                    429,
                } or error.code >= 500
                if not retryable or attempt >= retries or (response_headers is not None and retry_after):
                    raise CreatorHttpError(
                        f"HTTP {error.code} 请求失败: {url.split('?')[0]}",
                        status_code=error.code,
                        url=url,
                        retry_after=retry_after,
                    ) from None
            except (
                OSError,
                TimeoutError,
                URLError,
            ) as error:
                last_error = error
                if attempt >= retries:
                    raise CreatorHttpError(
                        f"网络请求失败: {type(error).__name__}"
                    ) from error
            delay = min(
                8.0,
                0.5 * (2**attempt),
            ) + random.uniform(
                0.0,
                0.2,
            )
            self.sleep(delay)
        raise CreatorHttpError("请求失败") from last_error


class YouTubeClient(_HttpClient):
    """读取公开 YouTube 频道页面和 Atom Feed。"""

    def fetch_feed(
        self,
        channel_id: str,
    ) -> bytes:
        """读取频道公开 Atom Feed，不需要 API Key。"""
        url = f"{YOUTUBE_FEED_API}?channel_id={channel_id}"
        return self._request_bytes(
            url,
            headers={
                "Accept": "application/atom+xml,application/xml",
                "User-Agent": YOUTUBE_USER_AGENT,
            },
        )

    def resolve_channel(
        self,
        url: str,
    ) -> tuple[str, str]:
        """从 handle 或旧式频道页解析真实 Channel ID 和名称。"""
        page = self._request_bytes(
            url,
            headers={
                "Accept": "text/html",
                "User-Agent": YOUTUBE_USER_AGENT,
            },
        ).decode("utf-8", errors="replace")
        channel_id = extract_youtube_channel_id(page)
        if not channel_id:
            raise CreatorHttpError(
                "无法从 YouTube 频道页解析真实 Channel ID，请提供 /channel/UC... 链接"
            )
        title_match = re.search(
            r"<title[^>]*>(.*?)</title>",
            page,
            flags=re.IGNORECASE | re.DOTALL,
        )
        name = unescape(
            re.sub(
                r"\s+",
                " ",
                title_match.group(1),
            ).strip()
            if title_match
            else channel_id
        )
        return channel_id, name.removesuffix(" - YouTube").strip()


class YouTubeCollector:
    """把公开 Atom Feed 转换为窗口内 YouTube 视频事件。"""

    def __init__(
        self,
        client: YouTubeClient,
    ) -> None:
        """绑定 YouTube 客户端。"""
        self.client = client

    def collect_videos(
        self,
        account: CreatorAccount | dict[str, Any],
        window: CreatorWindow,
    ) -> list[CreatorUpdate]:
        """读取频道 Feed 并按 Video ID 去重、过滤时间窗口。"""
        channel_id = _account_value(
            account,
            "account_key",
        )
        return parse_youtube_feed(
            self.client.fetch_feed(channel_id),
            window,
            default_creator_name=_account_value(account, "display_name"),
            channel_id=channel_id,
            check_visibility=True,
        )


def parse_youtube_feed(
    payload: bytes,
    window: CreatorWindow,
    default_creator_name: str = "",
    channel_id: str = "",
    *,
    check_visibility: bool = False,
) -> list[CreatorUpdate]:
    """解析 YouTube Atom XML，并拒绝重复或显式直播条目。"""
    try:
        root = ElementTree.fromstring(payload)
    except ElementTree.ParseError as error:
        raise CreatorHttpError("YouTube Atom Feed XML 解析失败") from error
    feed_title = _xml_child_text(
        root,
        "title",
    )
    result: list[CreatorUpdate] = []
    seen: set[str] = set()
    entries = list(_xml_children(root, "entry"))
    oldest = window.window_end
    for entry in entries:
        video_id = _xml_child_text(
            entry,
            "videoId",
        )
        published_value = _xml_child_text(
            entry,
            "published",
        )
        published = _parse_platform_datetime(published_value)
        if published:
            oldest = min(oldest, published)
        if _xml_has_live_marker(entry) or not video_id or video_id in seen or not published:
            continue
        if not window.contains(published):
            continue
        seen.add(video_id)
        title = _xml_child_text(
            entry,
            "title",
        ) or video_id
        author = _xml_descendant_text(
            entry,
            "name",
        ) or default_creator_name or feed_title or channel_id
        link = _xml_link(entry)
        thumbnail = _xml_thumbnail(entry)
        result.append(
            CreatorUpdate(
                platform="youtube",
                content_type="video",
                external_id=video_id,
                creator_name=author,
                title=_clean_text(title),
                url=link
                or f"https://www.youtube.com/watch?v={video_id}",
                published_at=published.isoformat(),
                summary=_clean_text(title),
                metadata={
                    "video_id": video_id,
                    "channel_id": channel_id,
                    "thumbnail": thumbnail,
                },
            )
        )
    result.sort(
        key=lambda item: item.published_at,
        reverse=True,
    )
    if check_visibility and len(entries) >= YOUTUBE_FEED_VISIBLE_LIMIT and oldest > window.window_start:
        raise CreatorCoverageGap(window, oldest, result)
    return result


def _account_value(
    account: CreatorAccount | dict[str, Any],
    key: str,
) -> str:
    """从 dataclass 或数据库字典读取必需的账号字段。"""
    if isinstance(account, dict):
        return str(account.get(key) or "").strip()
    return str(getattr(account, key, "") or "").strip()


def _parse_platform_datetime(
    value: Any,
) -> datetime | None:
    """解析 epoch 秒或 ISO 时间为 UTC datetime。"""
    if value in {
        None,
        "",
    }:
        return None
    try:
        if isinstance(value, (int, float)) or str(value).isdigit():
            return datetime.fromtimestamp(
                float(value),
                tz=timezone.utc,
            )
        parsed = datetime.fromisoformat(
            str(value).replace(
                "Z",
                "+00:00",
            )
        )
        if parsed.tzinfo is None:
            parsed = parsed.replace(
                tzinfo=timezone.utc,
            )
        return parsed.astimezone(timezone.utc)
    except (
        TypeError,
        ValueError,
        OverflowError,
    ):
        return None


def _clean_text(
    value: Any,
) -> str:
    """清理 HTML 标签和连续空白，限制为外部文本内容。"""
    text = unescape(
        re.sub(
            r"<[^>]+>",
            " ",
            str(value or ""),
        )
    )
    return re.sub(
        r"\s+",
        " ",
        text,
    ).strip()


def _xml_children(
    element: ElementTree.Element,
    local_name: str,
) -> list[ElementTree.Element]:
    """按本地标签名读取 XML 直接子节点。"""
    return [
        child
        for child in list(element)
        if child.tag.rsplit(
            "}",
            1,
        )[-1] == local_name
    ]


def _xml_descendants(
    element: ElementTree.Element,
    local_name: str,
) -> list[ElementTree.Element]:
    """按本地标签名读取 XML 后代节点。"""
    return [
        child
        for child in element.iter()
        if child.tag.rsplit(
            "}",
            1,
        )[-1] == local_name
    ]


def _xml_child_text(
    element: ElementTree.Element,
    local_name: str,
) -> str:
    """读取 XML 节点文本。"""
    values = _xml_children(
        element,
        local_name,
    )
    return _clean_text(
        values[0].text
        if values
        else ""
    )


def _xml_descendant_text(
    element: ElementTree.Element,
    local_name: str,
) -> str:
    """读取第一个后代节点文本。"""
    values = _xml_descendants(
        element,
        local_name,
    )
    return _clean_text(
        values[0].text
        if values
        else ""
    )


def _xml_link(
    entry: ElementTree.Element,
) -> str:
    """读取 Atom alternate 链接。"""
    for link in _xml_children(
        entry,
        "link",
    ):
        if link.attrib.get("rel") in {
            None,
            "alternate",
        }:
            return str(link.attrib.get("href") or "").strip()
    return ""


def _xml_thumbnail(
    entry: ElementTree.Element,
) -> str:
    """读取 media:thumbnail 图片地址。"""
    thumbnails = _xml_descendants(
        entry,
        "thumbnail",
    )
    return str(
        thumbnails[0].attrib.get("url")
        if thumbnails
        else ""
    ).strip()


def _xml_has_live_marker(
    entry: ElementTree.Element,
) -> bool:
    """识别 Atom 中明确标记为直播的条目，避免误采集直播。"""
    for node in entry.iter():
        local_name = node.tag.rsplit(
            "}",
            1,
        )[-1].lower()
        if "livebroadcast" in local_name or local_name == "livestream":
            return True
        value = (node.text or "").strip().lower()
        if value in {
            "live",
            "livestream",
        } and local_name in {
            "videotype",
            "broadcastcontent",
        }:
            return True
    return False
