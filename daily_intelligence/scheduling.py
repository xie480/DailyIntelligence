"""定时日报入口的计划时间校验与早到等待。"""

from __future__ import annotations

from datetime import date, datetime, time
from typing import Callable
from zoneinfo import ZoneInfo


DAILY_REPORT_SCHEDULE_TIME = time(hour=9, minute=0)


def wait_for_scheduled_report(
    scheduled_for: str,
    timezone_name: str,
    *,
    now: Callable[[str], datetime],
    sleep: Callable[[float], None],
) -> tuple[date, datetime]:
    """等待已到来的 09:00 场次，并返回场次日期和实际启动时刻。

    参数：
        scheduled_for: 调度器提供的带时区计划时间。
        timezone_name: 计划场次使用的业务时区。
        now: 返回指定业务时区当前时间的时钟函数。
        sleep: 按秒等待的函数，测试时可替换为可控时钟。
    返回：
        场次本地日期与等待结束后的实际启动时刻。
    异常：
        计划时间、业务时区或执行器时钟不符合场次契约时抛出 ValueError。
    """
    canonical = scheduled_for[:-1] + "+00:00" if scheduled_for.endswith("Z") else scheduled_for
    try:
        planned = datetime.fromisoformat(canonical)
    except ValueError as error:
        raise ValueError("--scheduled-for 必须是带时区的 ISO 8601 时间") from error
    if planned.utcoffset() is None:
        raise ValueError("--scheduled-for 必须包含时区偏移")

    zone = ZoneInfo(timezone_name)
    planned_local = planned.astimezone(zone)
    if planned_local.timetz().replace(tzinfo=None) != DAILY_REPORT_SCHEDULE_TIME:
        raise ValueError("--scheduled-for 必须对应业务时区每天 09:00 的计划场次")

    current = now(timezone_name)
    if current.utcoffset() is None:
        raise ValueError("执行器时钟必须返回带时区的时间")
    current_local = current.astimezone(zone)
    if current_local.date() < planned_local.date():
        raise ValueError("计划场次所在日期尚未到达，拒绝提前等待整日")

    # 只在同日早醒时等待；计划时间不作为采集截止点，返回的实际时钟才用于固定窗口。
    while current_local < planned_local:
        sleep((planned_local - current_local).total_seconds())
        current = now(timezone_name)
        if current.utcoffset() is None:
            raise ValueError("执行器时钟必须返回带时区的时间")
        current_local = current.astimezone(zone)

    return planned_local.date(), current_local
