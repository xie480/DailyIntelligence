"""使用可控时钟验证日报定时场次的早醒与延迟处理。"""

from datetime import datetime, timedelta
import unittest
from zoneinfo import ZoneInfo

from daily_intelligence.scheduling import wait_for_scheduled_report


TIMEZONE_NAME = "Asia/Shanghai"
SCHEDULED_FOR = "2026-12-18T09:00:00+08:00"


class ControllableClock:
    """通过显式推进时间替代真实等待。"""

    def __init__(self, current: datetime) -> None:
        """保存初始时刻并记录每次等待时长。"""
        self.current = current
        self.sleeps: list[float] = []

    def now(self, timezone_name: str) -> datetime:
        """返回指定业务时区下的当前模拟时间。"""
        return self.current.astimezone(ZoneInfo(timezone_name))

    def sleep(self, seconds: float) -> None:
        """推进模拟时间，不调用系统休眠。"""
        self.sleeps.append(seconds)
        self.current += timedelta(seconds=seconds)


class ScheduledReportTimeTestCase(unittest.TestCase):
    """验证带时区计划时间对应的日报场次和实际启动时刻。"""

    def test_early_trigger_waits_until_nine(self) -> None:
        """08:59:47 的定时触发等待 13 秒，并以 09:00 固定截止点。"""
        zone = ZoneInfo(TIMEZONE_NAME)
        clock = ControllableClock(datetime(2026, 12, 18, 8, 59, 47, tzinfo=zone))

        scheduled_date, started_at = wait_for_scheduled_report(
            SCHEDULED_FOR,
            TIMEZONE_NAME,
            now=clock.now,
            sleep=clock.sleep,
        )

        self.assertEqual(clock.sleeps, [13.0])
        self.assertEqual(scheduled_date.isoformat(), "2026-12-18")
        self.assertEqual(started_at, datetime(2026, 12, 18, 9, 0, tzinfo=zone))

    def test_on_time_trigger_does_not_wait(self) -> None:
        """09:00:00 的正常定时触发直接开始。"""
        zone = ZoneInfo(TIMEZONE_NAME)
        clock = ControllableClock(datetime(2026, 12, 18, 9, 0, tzinfo=zone))

        scheduled_date, started_at = wait_for_scheduled_report(
            SCHEDULED_FOR,
            TIMEZONE_NAME,
            now=clock.now,
            sleep=clock.sleep,
        )

        self.assertEqual(clock.sleeps, [])
        self.assertEqual(scheduled_date.isoformat(), "2026-12-18")
        self.assertEqual(started_at, clock.current)

    def test_delayed_trigger_uses_plan_date_and_actual_start(self) -> None:
        """09:05 才触发时仍归入 09:00 场次，实际启动点为 09:05。"""
        zone = ZoneInfo(TIMEZONE_NAME)
        clock = ControllableClock(datetime(2026, 12, 18, 9, 5, tzinfo=zone))

        scheduled_date, started_at = wait_for_scheduled_report(
            SCHEDULED_FOR,
            TIMEZONE_NAME,
            now=clock.now,
            sleep=clock.sleep,
        )

        self.assertEqual(clock.sleeps, [])
        self.assertEqual(scheduled_date.isoformat(), "2026-12-18")
        self.assertEqual(started_at, clock.current)

    def test_rejects_timezone_less_plan(self) -> None:
        """计划时间缺少时区时不能识别为可信定时场次。"""
        zone = ZoneInfo(TIMEZONE_NAME)
        clock = ControllableClock(datetime(2026, 12, 18, 8, 59, tzinfo=zone))

        with self.assertRaisesRegex(ValueError, "时区"):
            wait_for_scheduled_report(
                "2026-12-18T09:00:00",
                TIMEZONE_NAME,
                now=clock.now,
                sleep=clock.sleep,
            )
    def test_rejects_plan_outside_daily_schedule(self) -> None:
        """09:05 不是本任务的计划场次，不能被当作定时补跑。"""
        zone = ZoneInfo(TIMEZONE_NAME)
        clock = ControllableClock(datetime(2026, 12, 18, 8, 59, tzinfo=zone))

        with self.assertRaisesRegex(ValueError, "每天 09:00"):
            wait_for_scheduled_report(
                "2026-12-18T09:05:00+08:00",
                TIMEZONE_NAME,
                now=clock.now,
                sleep=clock.sleep,
            )

    def test_rejects_plan_from_a_future_local_date(self) -> None:
        """前一天误收到次日场次时立即失败，不等待数小时。"""
        zone = ZoneInfo(TIMEZONE_NAME)
        clock = ControllableClock(datetime(2026, 12, 17, 23, 59, tzinfo=zone))

        with self.assertRaisesRegex(ValueError, "日期尚未到达"):
            wait_for_scheduled_report(
                SCHEDULED_FOR,
                TIMEZONE_NAME,
                now=clock.now,
                sleep=clock.sleep,
            )
