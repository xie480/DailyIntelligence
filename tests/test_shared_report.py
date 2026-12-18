"""用固定时钟和临时 SQLite 验收共享日报 CLI 的选稿与投递协议。"""

from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
import io
import json
from pathlib import Path
from typing import Any
import unittest
from urllib.error import HTTPError
from unittest.mock import patch
from zoneinfo import ZoneInfo

from daily_intelligence.cli import main
from daily_intelligence.collectors.creators import YouTubeClient
from daily_intelligence.config import RuntimePaths
from daily_intelligence.creator_service import (
    CreatorAccountService,
    CreatorUpdatesService,
)
from daily_intelligence.database import Database
from daily_intelligence.handoff import import_handoff
from tests.test_support import temporary_directory


NOW = datetime(2026, 12, 10, 4, tzinfo=timezone.utc)
START = "2026-12-10T10:00:00+08:00"
REPORT_DATE = "2026-12-10"
SCHEDULED_FOR = "2026-12-10T09:00:00+08:00"
SHANGHAI = ZoneInfo("Asia/Shanghai")


class ControllableClock:
    """在 CLI 集成测试中推进模拟时钟而不实际等待。"""

    def __init__(self, current: datetime) -> None:
        """记录当前模拟时刻和 CLI 请求的等待时长。"""
        self.current = current
        self.sleeps: list[float] = []

    def now(self, timezone_name: str) -> datetime:
        """按 CLI 请求的时区返回当前模拟时刻。"""
        return self.current.astimezone(ZoneInfo(timezone_name))

    def sleep(self, seconds: float) -> None:
        """推进模拟时钟，替代真实 sleep。"""
        self.sleeps.append(seconds)
        self.current += timedelta(seconds=seconds)


class FakeResponse:
    """为 YouTube Feed 测试提供可关闭的 HTTP 响应替身。"""

    def __init__(self, body: bytes) -> None:
        """保存本次请求返回的字节正文。"""
        self.body = body

    def read(self) -> bytes:
        """返回预设响应正文。"""
        return self.body

    def close(self) -> None:
        """兼容 HTTP 客户端的响应清理调用。"""


class SequenceOpener:
    """按顺序返回测试响应或抛出预设网络错误。"""

    def __init__(self, responses: list[object]) -> None:
        """初始化响应序列并记录请求次数。"""
        self.responses = list(responses)
        self.requests: list[object] = []

    def open(self, request: object, timeout: float) -> object:
        """返回下一项预设结果。"""
        self.requests.append(request)
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


class FixedDateTime(datetime):
    """令导入命令和日报命令使用相同模拟日期。"""

    @classmethod
    def now(cls, tz=None):
        """返回固定时点，并转换为调用方指定的时区。"""
        return NOW.astimezone(tz)


class SharedReportCLITestCase(unittest.TestCase):
    """以 CLI 公开入口验证共享选稿、编辑和投递状态。"""

    def setUp(self):
        """创建隔离运行目录，并为两个 CLI 入口固定时钟。"""
        temp = temporary_directory(prefix="daily-intelligence-report-")
        self.addCleanup(temp.cleanup)
        self.paths = RuntimePaths.from_data_dir(temp.name).ensure()
        self.addCleanup(patch.stopall)
        patch("daily_intelligence.cli.datetime", FixedDateTime).start()
        patch("daily_intelligence.cli.creator_now", return_value=NOW).start()

    def call_cli(self, *args):
        """运行 CLI 并返回退出码、标准输出和标准错误。"""
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = main(["--data-dir", str(self.paths.data_dir), "--timezone", "Asia/Shanghai", *args])
        return code, out.getvalue(), err.getvalue()

    def handoff(self, generated, status="success", published="2026-12-10T09:00:00+08:00"):
        """写入真实 schema 形状的离线搜索夹具。"""
        sample = json.loads(Path("config/hermes-handoff.example.json").read_text(encoding="utf-8"))
        sample["generated_at"] = generated
        sample["collection_stats"] = {"report_run_started_at": START}
        sample["news"] = sample["news"][:1] if status == "success" else []
        sample["projects"] = []
        sample["search_status"] = {"ai": status, "agent": "empty", "software": "not_run"}
        if sample["news"]:
            sample["news"][0].update(
                published_at=published, event_at=None, title="离线 AI 新闻",
            )
        path = self.paths.data_dir / "incoming.json"
        path.write_text(json.dumps(sample, ensure_ascii=False), encoding="utf-8")
        return path

    def report(self, *args, target="chat:test"):
        """读取生成命令的结构化结果。"""
        code, out, err = self.call_cli("report", "--json", "--target", target, *args)
        self.assertEqual(code, 0, (out, err))
        return json.loads(out)

    def scheduled_report(
        self,
        clock: ControllableClock,
        *args: str,
    ) -> tuple[dict[str, Any], list[datetime | None]]:
        """运行定时日报并记录实际传入采集器的窗口截止点。

        参数：clock 为可推进的模拟时钟，args 为追加的 CLI 参数。
        返回：CLI 报告 JSON 和采集器收到的窗口截止点列表。
        """
        window_ends: list[datetime | None] = []
        original_collect = CreatorUpdatesService.collect

        def capture_window_end(
            service: CreatorUpdatesService,
            window_end: datetime | None = None,
            run_key: str | None = None,
        ) -> Any:
            """保存一次采集窗口终点后继续执行真实离线采集逻辑。"""
            window_ends.append(window_end)
            return original_collect(service, window_end=window_end, run_key=run_key)

        with (
            patch("daily_intelligence.cli.creator_now", side_effect=clock.now),
            patch("daily_intelligence.cli.time.sleep", side_effect=clock.sleep),
            patch(
                "daily_intelligence.cli.CreatorUpdatesService.collect",
                autospec=True,
                side_effect=capture_window_end,
            ),
        ):
            result = self.report("--scheduled-for", SCHEDULED_FOR, *args)
        return result, window_ends

    def delivery(self, *args):
        """访问指定日报日期和聊天的本地投递状态。"""
        code, out, _ = self.call_cli("delivery", "--date", REPORT_DATE, "--target", "chat:test", *args)
        return code, json.loads(out)

    def test_early_scheduled_report_waits_and_fixes_actual_window(self):
        """08:59:47 的定时入口等到 09:00 后才固定采集窗口。"""
        clock = ControllableClock(datetime(2026, 12, 10, 8, 59, 47, tzinfo=SHANGHAI))

        result, window_ends = self.scheduled_report(clock)

        self.assertEqual(clock.sleeps, [13.0])
        self.assertEqual(result["report_date"], REPORT_DATE)
        self.assertEqual(window_ends, [datetime(2026, 12, 10, 9, 0, tzinfo=SHANGHAI)])

    def test_on_time_scheduled_report_starts_without_wait(self):
        """09:00:00 通过 CLI 正常启动，不发生额外等待。"""
        clock = ControllableClock(datetime(2026, 12, 10, 9, 0, tzinfo=SHANGHAI))

        result, window_ends = self.scheduled_report(clock)

        self.assertEqual(clock.sleeps, [])
        self.assertEqual(result["report_date"], REPORT_DATE)
        self.assertEqual(window_ends, [datetime(2026, 12, 10, 9, 0, tzinfo=SHANGHAI)])

    def test_scheduled_report_uses_plan_date_and_late_actual_start(self):
        """09:05 的补跑保留计划日期，采集截止点使用实际启动时刻。"""
        clock = ControllableClock(datetime(2026, 12, 10, 9, 5, tzinfo=SHANGHAI))

        result, window_ends = self.scheduled_report(clock)

        self.assertEqual(clock.sleeps, [])
        self.assertEqual(result["report_date"], REPORT_DATE)
        self.assertEqual(window_ends, [datetime(2026, 12, 10, 9, 5, tzinfo=SHANGHAI)])

    def test_manual_report_before_nine_does_not_enter_schedule_wait(self):
        """不带计划时间的显式手动报告不触发定时等待分支。"""
        clock = ControllableClock(datetime(2026, 12, 10, 8, 59, 47, tzinfo=SHANGHAI))
        with (
            patch("daily_intelligence.cli.creator_now", side_effect=clock.now),
            patch("daily_intelligence.cli.time.sleep") as sleep,
        ):
            result = self.report()

        sleep.assert_not_called()
        self.assertEqual(result["report_date"], REPORT_DATE)

    def test_scheduled_retry_reuses_pending_and_sent_report(self):
        """重复场次复用待投递稿件，已 sent 的场次不能再次领取发送状态。"""
        first_clock = ControllableClock(datetime(2026, 12, 10, 9, 0, tzinfo=SHANGHAI))
        first, _ = self.scheduled_report(first_clock)
        self.assertEqual(first["delivery_status"], "ready")

        later_clock = ControllableClock(datetime(2026, 12, 10, 9, 5, tzinfo=SHANGHAI))
        with (
            patch("daily_intelligence.cli.creator_now", side_effect=later_clock.now),
            patch("daily_intelligence.cli.time.sleep", side_effect=later_clock.sleep),
            patch(
                "daily_intelligence.cli.CreatorUpdatesService.collect",
                autospec=True,
                side_effect=AssertionError("重试必须复用待投递稿件"),
            ),
        ):
            pending = self.report("--scheduled-for", SCHEDULED_FOR)

        self.assertTrue(pending["reused"])
        self.assertEqual(pending["delivery_status"], "ready")
        self.assertEqual(pending["report_path"], first["report_path"])
        self.assertEqual(self.delivery("--state", "sending")[0], 0)
        self.assertEqual(self.delivery("--state", "sent")[0], 0)

        sent_clock = ControllableClock(datetime(2026, 12, 10, 9, 6, tzinfo=SHANGHAI))
        with (
            patch("daily_intelligence.cli.creator_now", side_effect=sent_clock.now),
            patch("daily_intelligence.cli.time.sleep", side_effect=sent_clock.sleep),
            patch(
                "daily_intelligence.cli.CreatorUpdatesService.collect",
                autospec=True,
                side_effect=AssertionError("已送达日报不能重新生成"),
            ),
        ):
            duplicate = self.report("--scheduled-for", SCHEDULED_FOR)

        self.assertTrue(duplicate["reused"])
        self.assertEqual(duplicate["delivery_status"], "sent")
        self.assertEqual(duplicate["report_path"], first["report_path"])
        self.assertEqual(self.delivery("--state", "sending")[0], 1)

    def test_shared_preview_and_reviewed_retry(self):
        """预选不投递，审核后失败重试只读成稿，文件被修改时拒绝复用。"""
        path = self.handoff("2026-12-10T11:00:00+08:00")
        self.assertEqual(self.call_cli("import-handoff", "--file", str(path), "--run-start", START)[0], 0)
        draft = self.report("--run-start", START, "--draft")
        self.assertNotEqual(self.delivery()[0], 0)
        facts = json.loads(Path(draft["draft_path"]).read_text(encoding="utf-8"))
        key = facts["AI 与 Agent 新闻"][0]["edit_id"]
        edits = self.paths.data_dir / "edited.json"
        body = "团队可以拿旧任务做对照，再决定是否切换当前模型。"
        edits.write_text(json.dumps({key: body}), encoding="utf-8")
        result = self.report("--run-start", START, "--edits", str(edits))
        self.assertEqual(result["editorial_status"], "edited")
        self.assertTrue(Path(result["raw_path"]).is_file())
        saved = Path(result["report_path"])
        self.assertIn(body, saved.read_text(encoding="utf-8"))
        self.assertEqual(self.delivery("--state", "sending")[0], 0)
        self.assertEqual(self.delivery("--state", "failed")[0], 0)
        edits.write_text("{}", encoding="utf-8")
        self.assertEqual(self.report("--edits", str(edits))["report_sha256"], result["report_sha256"])
        saved.write_text("被修改", encoding="utf-8")
        self.assertNotEqual(self.delivery()[0], 0)

    def test_rate_limit_and_invalid_edit(self):
        """限流与未运行分开报告，编辑添加无证据数字时保留底稿。"""
        db = Database(self.paths.database_path)
        db.initialize()
        key = f"github:{REPORT_DATE}"
        db.begin_run("github", key)
        db.finish_run(key, "failed", "GitHub API secondary rate limit; private-detail")
        db.close()
        path = self.handoff("2026-12-10T11:00:00+08:00")
        self.assertEqual(self.call_cli("import-handoff", "--file", str(path), "--run-start", START)[0], 0)
        draft = self.report("--run-start", START, "--draft")
        facts = json.loads(Path(draft["draft_path"]).read_text(encoding="utf-8"))
        item = facts["AI 与 Agent 新闻"][0]
        path.write_text(json.dumps({item["edit_id"]: "全新的模型可以让工作效率提升 9999 倍。"}), encoding="utf-8")
        result = self.report("--run-start", START, "--edits", str(path))
        text = Path(result["report_path"]).read_text(encoding="utf-8")
        self.assertEqual(result["editorial_status"], "failed")
        for value in ("GitHub 限流", "RSS 未运行", "查无合格条目", "保留原稿", "还缺 9 条", item["summary"]):
            self.assertIn(value, text)
        self.assertNotIn("9999", text)
        self.assertNotIn("private-detail", text)

    def test_reading_requires_explicit_evidence_and_keeps_date(self):
        """补读需明确提名，展示原始北京时间，不能抵扣当日缺口。"""
        path = self.handoff("2026-12-10T11:00:00+08:00", published="2026-12-08T09:00:00+08:00")
        data = json.loads(path.read_text(encoding="utf-8"))
        data["collection_stats"]["reading_urls"] = [data["news"][0]["url"]]
        path.write_text(json.dumps(data), encoding="utf-8")
        self.assertEqual(self.call_cli("import-handoff", "--file", str(path), "--run-start", START)[0], 0)
        result = self.report("--run-start", START)
        text = Path(result["report_path"]).read_text(encoding="utf-8")
        self.assertIn("## 近期补读", text)
        self.assertIn("2026-12-08 09:00 北京时间", text)
        self.assertIn("近 24 小时新闻收录 0 条，还缺 10 条", text)

    def test_date_only_source_is_accepted_only_as_recent_reading(self):
        """官方页面只标发布日期时须提供补读证据，不能冒充 24 小时新闻。"""
        path = self.handoff("2026-12-10T11:00:00+08:00", published="2026-12-08")
        self.assertEqual(self.call_cli("import-handoff", "--file", str(path), "--run-start", START)[0], 1)

        payload = json.loads(path.read_text(encoding="utf-8"))
        payload["collection_stats"]["reading_urls"] = [payload["news"][0]["url"]]
        path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        self.assertEqual(self.call_cli("import-handoff", "--file", str(path), "--run-start", START)[0], 0)

        result = self.report("--run-start", START)
        text = Path(result["report_path"]).read_text(encoding="utf-8")
        self.assertIn("原始发布日期 2026-12-08（来源未提供时分）", text)
        self.assertIn("近 24 小时新闻收录 0 条，还缺 10 条", text)

    def test_stale_or_out_of_window_handoff_cannot_become_current_success(self):
        """旧 Hermes 交接和窗口外原文均不能出现在 共享日报。"""
        stale = self.handoff("2026-12-09T10:15:00+08:00")
        database = Database(self.paths.database_path)
        database.initialize()
        import_handoff(database, stale, self.paths.handoff_path)
        database.close()
        code, _, _ = self.call_cli("import-handoff", "--file", str(stale), "--run-start", START)
        self.assertEqual(code, 1)
        expired = self.handoff("2026-12-10T11:00:00+08:00", published="2026-12-08T09:00:00+08:00")
        code, _, _ = self.call_cli("import-handoff", "--file", str(expired), "--run-start", START)
        self.assertEqual(code, 1)
        result = self.report("--run-start", START)
        markdown = Path(result["report_path"]).read_text(encoding="utf-8")
        self.assertEqual(result["search_status"], dict.fromkeys(("ai", "agent", "software"), "not_run"))
        self.assertIn("本次搜索没有可用交接", markdown)
        self.assertNotIn("离线 AI 新闻", markdown)

    def test_empty_and_failure_statuses_survive_report(self):
        """有效交接能包含查询为空或网络失败，同次仍可生成主日报。"""
        path = self.handoff("2026-12-10T11:00:00+08:00", status="network_error")
        self.assertEqual(self.call_cli("import-handoff", "--file", str(path), "--run-start", START)[0], 0)
        result = self.report("--run-start", START)
        self.assertEqual(result["search_status"]["ai"], "network_error")
        self.assertEqual(result["search_status"]["agent"], "empty")

    def test_confirmed_failure_reuses_original_file_and_unknown_send_blocks(self):
        """验证原文渲染、同日同目标复用及发送中禁止再次领取。"""
        path = self.handoff("2026-12-10T11:00:00+08:00")
        self.assertEqual(self.call_cli("import-handoff", "--file", str(path), "--run-start", START)[0], 0)
        initial = self.report("--run-start", START)
        self.assertTrue(Path(initial["qq_report_path"]).is_file())
        original = Path(initial["report_path"])
        body = original.read_bytes()
        self.assertIn("离线 AI 新闻", body.decode("utf-8"))
        self.assertIn("https://example.com/ai-release", body.decode("utf-8"))
        self.assertEqual(self.delivery("--state", "sending")[0], 0)
        self.assertEqual(self.delivery("--state", "sending")[0], 1)
        self.assertEqual(self.delivery()[1]["delivery_status"], "sending")
        self.assertEqual(self.delivery("--state", "failed")[0], 0)
        with patch("daily_intelligence.cli.CreatorUpdatesService", side_effect=AssertionError("不能重新采集")):
            retry = self.report("--date", REPORT_DATE)
        self.assertEqual(retry["delivery_status"], "failed")
        self.assertTrue(retry["reused"])
        self.assertEqual(retry["report_path"], initial["report_path"])
        self.assertEqual(original.read_bytes(), body)
        self.assertEqual(self.delivery("--state", "sending")[0], 0)
        self.assertEqual(self.delivery("--state", "sent")[0], 0)
        self.assertEqual(self.delivery("--state", "sending")[0], 1)
        other = self.report("--run-start", START, target="chat:other")
        self.assertNotEqual(other["report_path"], initial["report_path"])
        self.assertEqual(other["delivery_status"], "ready")


    def test_legacy_bilibili_accounts_are_paused_and_not_collected(self):
        """旧 B 站账号迁移为暂停，报告仍采集并展示 YouTube 更新。"""
        database = Database(self.paths.database_path)
        self.addCleanup(database.close)
        database.initialize()
        database.authorize_creator_owner("test:owner")
        cursor = NOW.isoformat()
        legacy = database.connection.execute(
            """
            INSERT INTO creator_accounts(
                platform, account_key, display_name, profile_url, owner_key,
                status, monitor_videos, monitor_dynamics, created_at, updated_at
            ) VALUES ('bilibili', '123', '旧账号', 'https://space.bilibili.com/123',
                      'test:owner', 'active', 1, 1, ?, ?)
            """,
            (cursor, cursor),
        )
        legacy_id = legacy.lastrowid
        database.connection.commit()
        database.initialize()
        self.assertEqual(database.get_creator_account("bilibili", "123")["status"], "paused")

        manager = CreatorAccountService(database)
        youtube = manager.add_account(
            "https://www.youtube.com/channel/UCabcdefghijklmnopqrstuv",
            "test:owner",
            created_at=cursor,
        )
        opener = SequenceOpener([FakeResponse(b'<feed xmlns="http://www.w3.org/2005/Atom"/>')])
        with patch(
            "daily_intelligence.collectors.creators.YouTubeClient",
            return_value=YouTubeClient(opener=opener),
        ):
            result = self.report("--run-start", START)

        self.assertEqual(len(opener.requests), 1)
        self.assertEqual(
            database.get_creator_checkpoint(youtube["id"], "video")["last_success_end"],
            NOW.isoformat(),
        )
        self.assertIsNone(database.get_creator_checkpoint(legacy_id, "video"))
        markdown = Path(result["report_path"]).read_text(encoding="utf-8")
        self.assertIn("YouTube", markdown)
        self.assertNotIn("B 站", markdown)
        self.assertNotIn("bilibili", markdown.lower())

    def test_legacy_luna_delivery_rows_migrate_without_losing_state_or_payload(self):
        """旧 Luna 投递数据迁移到共享状态表时保留键、状态和正文 payload。"""
        database = Database(self.paths.database_path)
        self.addCleanup(database.close)
        database.initialize()
        payload = json.dumps({"report_path": "D:/reports/report.zh-CN.md"})
        database.connection.execute(
            "CREATE TABLE luna_reports (report_date TEXT, target TEXT, state TEXT, payload TEXT, "
            "PRIMARY KEY(report_date, target))"
        )
        database.connection.execute(
            "INSERT INTO luna_reports VALUES (?, ?, ?, ?)",
            (REPORT_DATE, "hermes:qq:owner", "failed", payload),
        )
        database.connection.commit()

        database.initialize()

        row = database.connection.execute(
            "SELECT report_date, target, state, payload FROM report_deliveries"
        ).fetchone()
        self.assertIsNotNone(row)
        self.assertEqual(tuple(row), (REPORT_DATE, "hermes:qq:owner", "failed", payload))
        self.assertIsNone(
            database.connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'luna_reports'"
            ).fetchone()
        )

    def test_youtube_outage_keeps_checkpoint_and_a_later_run_recovers(self):
        """YouTube 采集失败不阻止日报，成功重试后才推进检查点。"""
        database = Database(self.paths.database_path)
        self.addCleanup(database.close)
        database.initialize()
        database.authorize_creator_owner("test:owner")
        account = CreatorAccountService(database).add_account(
            "https://www.youtube.com/channel/UCabcdefghijklmnopqrstuv",
            "test:owner",
            created_at=NOW.replace(hour=0).isoformat(),
        )
        checkpoint_id = account["id"]
        url = "https://www.youtube.com/feeds/videos.xml?channel_id=UCabcdefghijklmnopqrstuv"
        failure = SequenceOpener([HTTPError(url, 503, "unavailable", {}, None)])
        with (
            patch(
                "daily_intelligence.collectors.creators.YouTubeClient",
                return_value=YouTubeClient(opener=failure, retries=0),
            ),
            patch("daily_intelligence.cli.creator_now", return_value=NOW),
        ):
            failed = self.report("--run-start", START)
        self.assertEqual(failed["creator_status"]["status"], "failed")
        self.assertIsNone(database.get_creator_checkpoint(checkpoint_id, "video")["last_success_end"])
        self.assertTrue(Path(failed["report_path"]).is_file())

        recovered_at = NOW.replace(hour=5)
        success = SequenceOpener([FakeResponse(b'<feed xmlns="http://www.w3.org/2005/Atom"/>')])
        with (
            patch("daily_intelligence.collectors.creators.YouTubeClient", return_value=YouTubeClient(opener=success)),
            patch("daily_intelligence.cli.creator_now", return_value=recovered_at),
        ):
            recovered = self.report("--run-start", START, target="chat:recovered")
        self.assertEqual(recovered["creator_status"]["status"], "success")
        self.assertEqual(
            database.get_creator_checkpoint(checkpoint_id, "video")["last_success_end"],
            recovered_at.isoformat(),
        )
        self.assertTrue(Path(recovered["report_path"]).is_file())

    def test_hermes_and_gpt_dots_use_the_same_edition_selector(self):
        """Hermes 通用 handoff 和 GPT Dots 单次 handoff 均走同一选稿器。"""
        from daily_intelligence.edition import select_edition

        path = self.handoff("2026-12-10T11:00:00+08:00")
        self.assertEqual(self.call_cli("import-handoff", "--file", str(path))[0], 0)
        with patch("daily_intelligence.cli.select_edition", wraps=select_edition) as selector:
            hermes_code, hermes_output, hermes_error = self.call_cli(
                "report", "--json", "--target", "hermes:qq:owner",
            )
            self.assertEqual(hermes_code, 0, (hermes_output, hermes_error))

            self.assertEqual(
                self.call_cli("import-handoff", "--file", str(path), "--run-start", START)[0],
                0,
            )
            dots_code, dots_output, dots_error = self.call_cli(
                "report", "--json", "--run-start", START, "--target", "gpt-dots:chat",
            )
            self.assertEqual(dots_code, 0, (dots_output, dots_error))

        self.assertEqual(selector.call_count, 2)
        hermes = json.loads(hermes_output)
        dots = json.loads(dots_output)
        for result in (hermes, dots):
            self.assertTrue(Path(result["raw_path"]).is_file())
            self.assertTrue(Path(result["report_path"]).is_file())
            self.assertTrue(Path(result["qq_report_path"]).is_file())
            body = Path(result["report_path"]).read_text(encoding="utf-8")
            self.assertIn("# GPT DOTS 日报", body)
            self.assertIn("## AI 与 Agent 新闻", body)
            self.assertIn("## GitHub 项目", body)
        self.assertEqual(
            Path(hermes["report_path"]).read_text(encoding="utf-8").splitlines()[0],
            Path(dots["report_path"]).read_text(encoding="utf-8").splitlines()[0],
        )
