"""供 Luna 云端 run.py 导入的接线模板，不自行启动任务。"""

from datetime import date
import logging
from pathlib import Path


def after_luna_delivery(
    database_path: Path,
    report_date: date,
    target: str,
    *,
    body_confirmed: bool,
    attachment_confirmed: bool,
    ledger_committed: bool,
) -> str:
    """核对同一日报的三项回执，返回通知状态，隔离邮件错误与日报重试。"""
    if not (body_confirmed and attachment_confirmed and ledger_committed):
        return "unconfirmed"

    # 将可选模块的加载也留在投递事务和日报失败处理之外。
    try:
        from daily_intelligence.luna_email import notify_luna

        state = notify_luna(database_path, report_date, target).value
    except Exception as exc:
        # 异常文本可能含服务端响应或敏感参数，只记录类型。
        logging.error("Luna 邮件通知异常，需核对通知账本 (%s)", type(exc).__name__)
        return "notification_error"
    if state not in {"disabled", "sent"}:
        logging.warning("Luna 日报 %s 邮件状态 %s", report_date, state)
    return state
