"""Bilibili 风控诊断、请求间隔和 UTC 冷却。"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import logging
import math
import time
from typing import TYPE_CHECKING, Callable
from urllib.parse import urlsplit

if TYPE_CHECKING:
    from ..database import Database


BILIBILI_RISK_CODES = frozenset({-352, -412})
BILIBILI_RISK_HTTP_STATUSES = frozenset({412})
DEFAULT_RISK_COOLDOWN_SECONDS = 900.0
MAX_RISK_COOLDOWN_SECONDS = 7200.0
DEFAULT_REQUEST_INTERVAL_SECONDS = 1.0
PROBE_LEASE_SECONDS = 120.0
LOGGER = logging.getLogger("daily_intelligence.bilibili")


@dataclass
class _RiskState:
    """保存单个接口类别最近的脱敏风控响应及 UTC 时间。"""

    endpoint: str
    failure_count: int
    failed_at: float
    cooldown_until: float
    code: int | None
    http_status: int | None


def _utc_text(seconds: float) -> str:
    """把 Unix 秒转成用于诊断的 UTC 时间。"""
    try:
        return datetime.fromtimestamp(seconds, timezone.utc).isoformat()
    except (OverflowError, OSError, ValueError):
        return f"UTC Unix {seconds:g}"


def _retry_after_seconds(value: str | None, now: float) -> float:
    """接受 HTTP Retry-After 秒数或日期，忽略无效响应头。"""
    if not value:
        return 0.0
    raw = value.strip()
    if raw.isascii() and raw.isdecimal():
        seconds = float(raw)
        return seconds if math.isfinite(seconds) else 0.0
    try:
        deadline = parsedate_to_datetime(raw)
        return max(0.0, deadline.timestamp() - now) if deadline.tzinfo else 0.0
    except (ValueError, OverflowError):
        return 0.0


class BilibiliRiskControlError(RuntimeError):
    """携带可供日报展示的脱敏诊断，并区分失败和冷却跳过。"""

    def __init__(self, endpoint_key: str, state: _RiskState, now: float, *, skipped: bool) -> None:
        """从接口状态构造诊断，仅输出固定接口路径和状态码。"""
        self.endpoint = state.endpoint
        self.endpoint_key = endpoint_key
        self.code = state.code
        self.http_status = state.http_status
        self.skipped = skipped
        self.retry_after_seconds = max(0.0, state.cooldown_until - now)
        self.failed_at = _utc_text(state.failed_at)
        self.next_check_at = _utc_text(state.cooldown_until)
        if self.http_status is not None:
            status = f"HTTP {self.http_status}"
        elif self.code is not None:
            status = f"code={self.code}"
        else:
            status = "无响应状态码"
        action = "冷却跳过（未发请求）" if skipped else "请求失败"
        manual_check = "，持续失败，请人工检查平台可达性和授权" if state.failure_count > 1 else ""
        super().__init__(
            f"Bilibili {endpoint_key} {action}（{status}，接口 {self.endpoint}），"
            f"检查时间 {_utc_text(now)}，最近失败 {self.failed_at}，下次可检查 {self.next_check_at}"
            f"{manual_check}"
        )


class BilibiliRiskController:
    """按接口类别共享冷却，并用单次正常请求检查恢复。"""

    def __init__(
        self,
        base_cooldown_seconds: float = DEFAULT_RISK_COOLDOWN_SECONDS,
        max_cooldown_seconds: float = MAX_RISK_COOLDOWN_SECONDS,
        minimum_request_interval_seconds: float = DEFAULT_REQUEST_INTERVAL_SECONDS,
        clock: Callable[[], float] | None = None,
        sleep: Callable[[float], None] | None = None,
        database: Database | None = None,
    ) -> None:
        """绑定数据库及可注入时钟。生产 CLI 使用持久状态，独立客户端可使用内存。"""
        self.base_cooldown_seconds = max(0.0, base_cooldown_seconds)
        self.max_cooldown_seconds = max(self.base_cooldown_seconds, max_cooldown_seconds)
        self.minimum_request_interval_seconds = max(0.0, minimum_request_interval_seconds)
        self._clock = clock or time.time
        self._interval_clock = clock or time.monotonic
        self._sleep = sleep or time.sleep
        self._database = database
        self._states: dict[str, _RiskState] = {}
        self._last_request_at: float | None = None

    @staticmethod
    def is_risk_control(code: int | None = None, http_status: int | None = None) -> bool:
        """识别平台风控业务码和 HTTP 状态。"""
        return code in BILIBILI_RISK_CODES or http_status in BILIBILI_RISK_HTTP_STATUSES

    def _get_state(self, endpoint_key: str) -> _RiskState | None:
        """从共享 SQLite 或独立客户端内存读取接口状态。"""
        if self._database is None:
            return self._states.get(endpoint_key)
        row = self._database.get_bilibili_cooldown(endpoint_key)
        if row is None:
            return None
        row.pop("endpoint_key")
        return _RiskState(**row)

    def ensure_available(self, endpoint_key: str) -> _RiskState | None:
        """冷却中直接跳过，冷却结束时返回供探测使用的前次状态。"""
        state = self._get_state(endpoint_key)
        now = self._clock()
        if state is not None and state.cooldown_until > now:
            error = BilibiliRiskControlError(endpoint_key, state, now, skipped=True)
            LOGGER.info("%s", error)
            raise error
        return state

    def before_request(self, endpoint_key: str) -> float | None:
        """执行节流，并在恢复期领取一次限时探测资格。"""
        self.ensure_available(endpoint_key)
        now = self._interval_clock()
        if self._last_request_at is not None:
            wait = self.minimum_request_interval_seconds - (now - self._last_request_at)
            if wait > 0:
                self._sleep(wait)
        state = self.ensure_available(endpoint_key)
        self._last_request_at = self._interval_clock()
        if state is None:
            return None
        lease = self._clock() + PROBE_LEASE_SECONDS
        if self._database is not None:
            if not self._database.claim_bilibili_probe(endpoint_key, state.cooldown_until, lease):
                self.ensure_available(endpoint_key)
                return None
        else:
            state.cooldown_until = lease
        return lease

    def record_success(self, endpoint_key: str, probe: float | None = None) -> None:
        """成功探测后清除当前接口的连续失败记录。"""
        if self._database is None:
            self._states.pop(endpoint_key, None)
        elif probe is not None:
            self._database.clear_bilibili_cooldown(endpoint_key, probe)

    def record_failure(
        self,
        endpoint_key: str,
        *,
        endpoint: str,
        code: int | None = None,
        http_status: int | None = None,
        retry_after: str | None = None,
        probe: float | None = None,
    ) -> BilibiliRiskControlError | None:
        """记录真实失败。探测失败也延长降级，返回风控诊断供日报展示。"""
        now = self._clock()
        safe_endpoint = urlsplit(endpoint).path
        server_wait = _retry_after_seconds(retry_after, now)
        if probe is None and not server_wait and not self.is_risk_control(code, http_status):
            LOGGER.warning(
                "Bilibili %s 请求失败，接口 %s，HTTP %s，业务码 %s，检查时间 %s，下次可检查 未设冷却",
                endpoint_key, safe_endpoint, http_status, code, _utc_text(now),
            )
            return None
        previous = self._get_state(endpoint_key)
        failures = (previous.failure_count if previous else 0) + 1
        cooldown = min(self.max_cooldown_seconds, self.base_cooldown_seconds * 2 ** min(failures - 1, 53))
        cooldown = max(cooldown, server_wait)
        previous_deadline = previous.cooldown_until if previous and probe is None else now
        state = _RiskState(safe_endpoint, failures, now, max(previous_deadline, now + cooldown), code, http_status)
        if self._database is not None:
            # 探测租约只负责互斥，探测结束后以实际冷却策略替换它。
            self._database.save_bilibili_cooldown(endpoint_key, asdict(state), probe=probe)
        else:
            self._states[endpoint_key] = state
        error = BilibiliRiskControlError(endpoint_key, state, now, skipped=False)
        LOGGER.warning("%s", error)
        return error
