"""日报每次运行的交接校验和本地投递状态，不接入聊天 API。"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from hashlib import sha256
import json
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from .config import RuntimePaths
from .database import Database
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


def _date_only(value: Any) -> date | None:
    """解析来源只提供的 YYYY-MM-DD 发布日期，不推测具体时分。"""
    if not isinstance(value, str) or len(value) != 10:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


class ReportRun:
    """以启动时间隔离可选的单次搜索，并约束日报使用的时间窗口。"""

    def __init__(self, started: str | None, timezone_name: str, now: datetime,
                 cutoff: str | None = None) -> None:
        """校验运行标识；未提供时读取通用 Hermes handoff。"""
        self.timezone_name = timezone_name
        self.zone = ZoneInfo(timezone_name)
        self.started = started
        self.now = now
        self.cutoff = _aware_time(cutoff)
        self.started_at = _aware_time(started) if started is not None else now
        if cutoff is not None and (
            self.cutoff is None or self.started_at is None or self.cutoff >= self.started_at
        ):
            raise HandoffValidationError("投递窗口起点必须带时区且早于截稿时间")
        if started is None:
            self.key = None
        elif (
            self.started_at is None or self.started_at > now
            or self.started_at.astimezone(self.zone).date() != now.astimezone(self.zone).date()
        ):
            raise HandoffValidationError("日报运行开始时间必须带时区，且属于今天并早于或等于当前时间")
        else:
            self.key = f"report-web-search:{started}"
        self.project_cutoff = self.cutoff or self.started_at - timedelta(hours=NEWS_WINDOW_HOURS)

    def handoff_path(self, paths: RuntimePaths) -> Path:
        """按运行保留交接；兼容未绑定单次运行的 Hermes 通用 handoff。"""
        if self.started is None:
            return paths.handoff_path
        key = sha256(self.started.encode("utf-8")).hexdigest()
        return paths.config_dir / "report-handoffs" / f"{key}.json"

    def validate(self, payload: dict[str, Any]) -> dict[str, Any]:
        """校验本次搜索的身份、状态和新闻原文日期，返回可导入的交接。"""
        generated = _aware_time(payload["generated_at"])
        if self.started is None:
            if (
                generated is None
                or generated > self.now
                or payload["timezone"] != self.timezone_name
                or payload["window_hours"] != NEWS_WINDOW_HOURS
                or payload["collection_stats"].get("example_only")
            ):
                raise HandoffValidationError("交接时间或日报窗口无效")
            return payload
        if (
            payload["collection_stats"].get("report_run_started_at")
            != self.started
            and payload["collection_stats"].get("luna_run_started_at")
            != self.started
            or generated is None
            or not self.started_at <= generated <= self.now
            or payload["timezone"] != self.timezone_name
            or (self.cutoff is None and payload["window_hours"] != NEWS_WINDOW_HOURS)
            or payload["collection_stats"].get("example_only")
        ):
            raise HandoffValidationError("交接不属于本次搜索或时间窗口无效")
        end = self.started_at if self.cutoff else generated
        since = self.cutoff or end - timedelta(hours=NEWS_WINDOW_HOURS)
        reading = payload["collection_stats"].get("reading_urls", [])
        if not isinstance(reading, list) or not all(isinstance(url, str) for url in reading):
            raise HandoffValidationError("近期补读需要原文链接列表")
        events = payload["collection_stats"].get("events", {})
        if not isinstance(events, dict) or not all(isinstance(key, str) for key in events.values()):
            raise HandoffValidationError("事件分组必须使用原文链接和事件名")
        categories_with_news: set[str] = set()
        for item in payload["news"]:
            published = _aware_time(item["published_at"])
            event_value = item["event_at"] or item["published_at"]
            event = _aware_time(event_value)
            status = payload["search_status"][item["category"]]
            is_reading = item["url"] in reading
            cutoff = end - timedelta(hours=READING_HOURS) if is_reading else since
            has_date_only = published is None or event is None
            if has_date_only:
                current_day = generated.astimezone(self.zone).date()
                oldest_reading_day = current_day - timedelta(days=2)
                date_only_valid = (
                    is_reading
                    and all(
                        stamp is not None
                        or (
                            (day := _date_only(value)) is not None
                            and oldest_reading_day <= day <= current_day
                        )
                        for value, stamp in zip(
                            (item["published_at"], event_value),
                            (published, event),
                        )
                    )
                )
                precise_valid = all(
                    stamp is None or cutoff < stamp <= end
                    for stamp in (published, event)
                )
            else:
                date_only_valid = True
                precise_valid = cutoff < published <= end and cutoff < event <= end
            if (
                status not in RESULT_STATUSES
                or not item["source_verified"]
                or any(not urlsplit(url).hostname or urlsplit(url).username is not None
                       or any(char.isspace() for char in url)
                       for url in [item["url"], *item["evidence_urls"]])
                or not item["evidence_urls"]
                or not (date_only_valid and precise_valid)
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
        if self.key is None:
            try:
                return self.validate(load_handoff(self.handoff_path(paths)))
            except (HandoffValidationError, OSError):
                return {
                    "handoff_error": "没有可用的已验证搜索交接",
                    "search_status": dict.fromkeys(SEARCH_CATEGORIES, "not_run"),
                }
        run = database.get_run(self.key)
        if run is None or run["status"] != "success":
            return {
                "handoff_error": "本次搜索没有可用交接" if run is None else "本次日报交接导入失败",
                "search_status": dict.fromkeys(SEARCH_CATEGORIES, "not_run"),
            }
        try:
            return self.validate(load_handoff(self.handoff_path(paths)))
        except HandoffValidationError:
            return {
                "handoff_error": "本次日报交接校验失败",
                "search_status": dict.fromkeys(SEARCH_CATEGORIES, "not_run"),
            }


class ReportDeliveryStore:
    """按日报日期和私聊目标保存产物，并原子更新独立投递状态。"""

    def __init__(self, database: Database, report_date: date, target: str) -> None:
        """绑定当前数据库、日报日期和聊天的稳定标识。"""
        self.database = database
        self.key = (report_date.isoformat(), target)

    def previous_end(self) -> datetime | None:
        """只取同目标最近一次已送达日报的截稿时刻，草稿和失败记录不推进窗口。"""
        row = self.database.connection.execute(
            "SELECT payload FROM report_deliveries WHERE report_date < ? AND target = ? "
            "AND state = 'sent' ORDER BY report_date DESC LIMIT 1", self.key,
        ).fetchone()
        if not row:
            return None
        payload = json.loads(row["payload"])
        return _aware_time(payload.get("window_end") or (payload.get("creator_status") or {}).get("window_end"))

    def result(self) -> dict[str, Any] | None:
        """返回已有报告和投递状态，文件缺失时阻止静默重新生成。"""
        row = self.database.connection.execute(
            "SELECT payload, state FROM report_deliveries WHERE report_date = ? AND target = ?", self.key,
        ).fetchone()
        if row is None:
            return None
        if row["state"] == "generating":
            raise ValueError("日报正在生成或上次生成中断，请先检查状态")
        payload = json.loads(row["payload"])
        if not Path(payload["report_path"]).is_file():
            raise ValueError("本次已生成的日报文件缺失，请核对存储，避免生成不同版本后重复投递")
        if "report_sha256" in payload:
            if sha256(Path(payload["report_path"]).read_bytes()).hexdigest() != payload["report_sha256"]:
                raise ValueError("已保存的中文日报发生变化，不能复用")
        return {**payload, "delivery_status": row["state"], "reused": True}

    def claim_generation(self) -> bool:
        """预留一个日报日期和聊天目标的生成资格。"""
        with self.database.transaction() as connection:
            cursor = connection.execute(
                "INSERT INTO report_deliveries (report_date, target, state) VALUES (?, ?, 'generating') "
                "ON CONFLICT(report_date, target) DO NOTHING",
                self.key,
            )
        return cursor.rowcount == 1

    def save(self, payload: dict[str, Any]) -> None:
        """生成完成后保存实际报告路径及采集状态。"""
        with self.database.transaction() as connection:
            connection.execute(
                "UPDATE report_deliveries SET payload = ?, state = 'ready' WHERE report_date = ? AND target = ?",
                (json.dumps(payload, ensure_ascii=False), *self.key),
            )

    def release_generation(self) -> None:
        """释放已确认未生成可交付报告的占位，允许恢复生成。"""
        with self.database.transaction() as connection:
            connection.execute(
                "DELETE FROM report_deliveries WHERE report_date = ? AND target = ? AND state = 'generating'",
                self.key,
            )

    def transition(self, state: str) -> dict[str, Any]:
        """记录一次投递变更，只有明确失败的投递才能重新进入发送中。"""
        allowed = DELIVERY_TRANSITIONS[state]
        with self.database.transaction() as connection:
            cursor = connection.execute(
                "UPDATE report_deliveries SET state = ? WHERE report_date = ? AND target = ? "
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
        return paths.reports_dir / "gpt-dots" / digest
