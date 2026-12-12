"""Luna 每次运行的交接校验和本地投递状态，不接入聊天 API。"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from hashlib import sha256
import json
from pathlib import Path
from typing import Any, Callable
from zoneinfo import ZoneInfo

from .config import RuntimePaths
from .database import Database
from .deduplication import normalize_url
from .handoff import HandoffValidationError, SEARCH_CATEGORIES, load_handoff


NEWS_WINDOW_HOURS = 24
READING_HOURS = 72
RESULT_STATUSES = frozenset({"success", "partial"})
DELIVERY_TRANSITIONS = {
    "sending": ("ready", "failed"),
    "sent": ("sending",),
    "failed": ("sending",),
}


def _aware_time(value: Any) -> datetime | None:
    """解析包含 UTC 偏移的时间，拒绝无法明确定位的日期。"""
    if not isinstance(value, str):
        return None
    try:
        canonical = value[:-1] + "+00:00" if value.endswith("Z") else value
        parsed = datetime.fromisoformat(canonical)
    except ValueError:
        return None
    return parsed if parsed.utcoffset() is not None else None


class LunaRun:
    """以启动时间标识单次搜索，约束时区与新闻窗口。"""

    def __init__(self, started: str, timezone_name: str, now: datetime) -> None:
        """校验运行标识属于指定时区下的当天，且该运行已经开始。"""
        self.timezone_name = timezone_name
        self.zone = ZoneInfo(timezone_name)
        timestamp = _aware_time(started)
        if (
            timestamp is None or timestamp > now
            or timestamp.astimezone(self.zone).date() != now.astimezone(self.zone).date()
        ):
            raise HandoffValidationError("Luna 运行开始时间必须带时区，且属于今天并早于或等于当前时间")
        self.started = started
        self.started_at = timestamp
        self.now = now
        self.key = f"luna-web-search:{started}"

    def handoff_path(self, paths: RuntimePaths) -> Path:
        """按运行保留通过校验的交接，隔离 Hermes 和其他运行。"""
        key = sha256(self.started.encode("utf-8")).hexdigest()
        return paths.config_dir / "luna-handoffs" / f"{key}.json"

    def validate(self, payload: dict[str, Any]) -> dict[str, Any]:
        """校验本次搜索的身份、状态和新闻原文日期，返回可导入的交接。"""
        generated = _aware_time(payload["generated_at"])
        if (
            payload["collection_stats"].get("luna_run_started_at") != self.started
            or generated is None
            or not self.started_at <= generated <= self.now
            or payload["timezone"] != self.timezone_name
            or payload["window_hours"] != NEWS_WINDOW_HOURS
            or payload["collection_stats"].get("example_only")
        ):
            raise HandoffValidationError("交接不属于本次 Luna 搜索或时间窗口无效")
        since = generated - timedelta(hours=NEWS_WINDOW_HOURS)
        reading = payload["collection_stats"].get("reading_urls", [])
        if not isinstance(reading, list):
            raise HandoffValidationError("近期补读需要原文链接列表")
        categories_with_news: set[str] = set()
        for item in payload["news"]:
            published = _aware_time(item["published_at"])
            event = _aware_time(item["event_at"]) if item["event_at"] else published
            status = payload["search_status"][item["category"]]
            cutoff = generated - timedelta(hours=READING_HOURS) if item["url"] in reading else since
            if (
                status not in RESULT_STATUSES
                or not item["source_verified"]
                or not item["evidence_urls"]
                or published is None
                or not cutoff < published <= generated
                or event is None
                or not cutoff < event <= generated
            ):
                raise HandoffValidationError("新闻缺少本次搜索的原文证据或日期超出窗口")
            categories_with_news.add(item["category"])
        for category, status in payload["search_status"].items():
            if status == "success" and (
                category not in categories_with_news or not payload["search_queries"][category]
            ):
                raise HandoffValidationError("搜索成功需要实际查询和已核实新闻，空结果请使用 empty")
            if status in {"partial", "empty"} and not payload["search_queries"][category]:
                raise HandoffValidationError("部分结果和空结果需要实际执行查询")
        return payload

    def report_status(self, paths: RuntimePaths, database: Database) -> dict[str, Any]:
        """只加载本次已完成导入的交接，失败时让日报继续并注明缺口。"""
        run = database.get_run(self.key)
        if run is None or run["status"] != "success":
            return {
                "handoff_error": "本次 Luna 搜索没有可用交接",
                "search_status": dict.fromkeys(SEARCH_CATEGORIES, "not_run"),
            }
        try:
            return self.validate(load_handoff(self.handoff_path(paths)))
        except HandoffValidationError:
            return {
                "handoff_error": "本次 Luna 交接校验失败",
                "search_status": dict.fromkeys(SEARCH_CATEGORIES, "not_run"),
            }

    def news_filter(
        self, handoff: dict[str, Any], rss_available: bool,
    ) -> Callable[[dict[str, Any]], bool]:
        """返回推荐候选过滤器，保留本次原文及窗口内有日期的 RSS 新闻。"""
        current_urls = {normalize_url(item["url"]) for item in handoff.get("news", [])}
        since = self.started_at - timedelta(hours=NEWS_WINDOW_HOURS)

        def eligible(item: dict[str, Any]) -> bool:
            """保持 GitHub 候选不变，拒绝旧闻和旧交接中的搜索新闻。"""
            if item["item_type"] != "news":
                return True
            published = _aware_time(item.get("published_at"))
            if published is None or not since < published <= self.now:
                return False
            if item["normalized_url"] in current_urls:
                return True
            metadata = item["metadata"]
            collected = _aware_time(metadata.get("collected_at"))
            return (
                rss_available and metadata.get("has_publication_date") is True
                and collected is not None
                and collected.astimezone(self.zone).date() == self.now.astimezone(self.zone).date()
            )

        return eligible


class LunaReportStore:
    """按日报日期和私聊目标保存产物，并原子更新独立投递状态。"""

    def __init__(self, database: Database, report_date: date, target: str) -> None:
        """绑定当前数据库、日报日期和聊天的稳定标识。"""
        self.database = database
        self.key = (report_date.isoformat(), target)

    def result(self) -> dict[str, Any] | None:
        """返回已有报告和投递状态，文件缺失时阻止静默重新生成。"""
        row = self.database.connection.execute(
            "SELECT payload, state FROM luna_reports WHERE report_date = ? AND target = ?", self.key,
        ).fetchone()
        if row is None:
            return None
        if row["state"] == "generating":
            raise ValueError("日报正在生成或上次生成中断，请先检查状态")
        payload = json.loads(row["payload"])
        if not Path(payload["report_path"]).is_file():
            raise ValueError("本次已生成的日报文件缺失，请核对存储，避免生成不同版本后重复投递")
        return {**payload, "delivery_status": row["state"], "reused": True}

    def claim_generation(self) -> bool:
        """预留一个日报日期和聊天目标的生成资格。"""
        with self.database.transaction() as connection:
            cursor = connection.execute(
                "INSERT INTO luna_reports (report_date, target, state) VALUES (?, ?, 'generating') "
                "ON CONFLICT(report_date, target) DO NOTHING",
                self.key,
            )
        return cursor.rowcount == 1

    def save(self, payload: dict[str, Any]) -> None:
        """生成完成后保存实际报告路径及采集状态。"""
        with self.database.transaction() as connection:
            connection.execute(
                "UPDATE luna_reports SET payload = ?, state = 'ready' WHERE report_date = ? AND target = ?",
                (json.dumps(payload, ensure_ascii=False), *self.key),
            )

    def release_generation(self) -> None:
        """释放已确认未生成可交付报告的占位，允许恢复生成。"""
        with self.database.transaction() as connection:
            connection.execute(
                "DELETE FROM luna_reports WHERE report_date = ? AND target = ? AND state = 'generating'",
                self.key,
            )

    def transition(self, state: str) -> dict[str, Any]:
        """记录一次投递变更，只有明确失败的投递才能重新进入发送中。"""
        allowed = DELIVERY_TRANSITIONS[state]
        with self.database.transaction() as connection:
            cursor = connection.execute(
                "UPDATE luna_reports SET state = ? WHERE report_date = ? AND target = ? "
                "AND state IN (?, ?)",
                (state, *self.key, allowed[0], allowed[-1]),
            )
            if cursor.rowcount != 1:
                raise ValueError("当前投递状态不允许此变更，请先查询聊天中的实际投递结果")
            result = self.result()
            assert result is not None
        return result

    def report_dir(self, paths: RuntimePaths) -> Path:
        """为不同私聊目标分配独立产物目录，防止相同日期相互覆盖。"""
        digest = sha256(self.key[1].encode("utf-8")).hexdigest()
        return paths.reports_dir / "luna" / digest
