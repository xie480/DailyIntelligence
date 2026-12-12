"""用固定时钟和临时 SQLite 验收 Luna CLI 的新闻窗口与投递协议。"""

from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
import io
import json
import os
from pathlib import Path
import unittest
from urllib.error import HTTPError
from unittest.mock import patch

from daily_intelligence.cli import main
from daily_intelligence.collectors.bilibili_risk import BilibiliRiskController
from daily_intelligence.collectors.creators import BilibiliClient, BilibiliCollector, YouTubeClient, YouTubeCollector
from daily_intelligence.config import RuntimePaths
from daily_intelligence.creator_service import CreatorAccountService, CreatorUpdatesService
from daily_intelligence.database import Database
from daily_intelligence.handoff import import_handoff
from tests.test_bilibili_risk import FakeResponse, SequenceOpener, bilibili_nav_payload, bilibili_video_payload
from tests.test_support import temporary_directory


NOW = datetime(2026, 12, 10, 4, tzinfo=timezone.utc)
START = "2026-12-10T10:00:00+08:00"
REPORT_DATE = "2026-12-10"


class FixedDateTime(datetime):
    """令导入命令和日报命令使用相同模拟日期。"""

    @classmethod
    def now(cls, tz=None):
        """返回固定时点，并转换为调用方指定的时区。"""
        return NOW.astimezone(tz)


class LunaCLITestCase(unittest.TestCase):
    """以 CLI 公开入口验证交接、报告生成和投递状态。"""

    def setUp(self):
        """创建隔离运行目录，并为两个 CLI 入口固定时钟。"""
        temp = temporary_directory(prefix="daily-intelligence-luna-")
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
        sample["collection_stats"] = {"luna_run_started_at": START}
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
        code, out, err = self.call_cli("report", "--json", "--luna-target", target, *args)
        self.assertEqual(code, 0, (out, err))
        return json.loads(out)

    def delivery(self, *args):
        """访问指定日报日期和聊天的本地投递状态。"""
        code, out, _ = self.call_cli("luna-delivery", "--date", REPORT_DATE, "--luna-target", "chat:test", *args)
        return code, json.loads(out)

    def test_luna_preview_and_reviewed_retry(self):
        """预选不投递，审核后失败重试只读成稿，文件被修改时拒绝复用。"""
        path = self.handoff("2026-12-10T11:00:00+08:00")
        self.assertEqual(self.call_cli("import-handoff", "--file", str(path), "--luna-run-start", START)[0], 0)
        draft = self.report("--luna-run-start", START, "--luna-draft")
        self.assertNotEqual(self.delivery()[0], 0)
        facts = json.loads(Path(draft["draft_path"]).read_text(encoding="utf-8"))
        key = facts["AI 与 Agent 新闻"][0]["edit_id"]
        edits = self.paths.data_dir / "edited.json"
        body = "团队可以拿旧任务做对照，再决定是否切换当前模型。"
        edits.write_text(json.dumps({key: body}), encoding="utf-8")
        result = self.report("--luna-run-start", START, "--luna-edits", str(edits))
        self.assertEqual(result["editorial_status"], "edited")
        self.assertTrue(Path(result["raw_path"]).is_file())
        saved = Path(result["report_path"])
        self.assertIn(body, saved.read_text(encoding="utf-8"))
        self.assertEqual(self.delivery("--state", "sending")[0], 0)
        self.assertEqual(self.delivery("--state", "failed")[0], 0)
        edits.write_text("{}", encoding="utf-8")
        self.assertEqual(self.report("--luna-edits", str(edits))["report_sha256"], result["report_sha256"])
        saved.write_text("被修改", encoding="utf-8")
        self.assertNotEqual(self.delivery()[0], 0)

    def test_luna_rate_limit_and_invalid_edit(self):
        """限流与未运行分开报告，编辑添加无证据数字时保留底稿。"""
        db = Database(self.paths.database_path)
        db.initialize()
        key = f"github:{REPORT_DATE}"
        db.begin_run("github", key)
        db.finish_run(key, "failed", "GitHub API secondary rate limit; private-detail")
        db.close()
        path = self.handoff("2026-12-10T11:00:00+08:00")
        self.assertEqual(self.call_cli("import-handoff", "--file", str(path), "--luna-run-start", START)[0], 0)
        draft = self.report("--luna-run-start", START, "--luna-draft")
        facts = json.loads(Path(draft["draft_path"]).read_text(encoding="utf-8"))
        item = facts["AI 与 Agent 新闻"][0]
        path.write_text(json.dumps({item["edit_id"]: "全新的模型可以让工作效率提升 9999 倍。"}), encoding="utf-8")
        result = self.report("--luna-run-start", START, "--luna-edits", str(path))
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
        self.assertEqual(self.call_cli("import-handoff", "--file", str(path), "--luna-run-start", START)[0], 0)
        result = self.report("--luna-run-start", START)
        text = Path(result["report_path"]).read_text(encoding="utf-8")
        self.assertIn("## 近期补读", text)
        self.assertIn("2026-12-08 09:00 北京时间", text)
        self.assertIn("近 24 小时新闻收录 0 条，还缺 10 条", text)

    def test_stale_or_out_of_window_handoff_cannot_become_current_success(self):
        """旧 Hermes 交接和窗口外原文均不能出现在 Luna 日报。"""
        stale = self.handoff("2026-12-09T10:15:00+08:00")
        database = Database(self.paths.database_path)
        database.initialize()
        import_handoff(database, stale, self.paths.handoff_path)
        database.close()
        code, _, _ = self.call_cli("import-handoff", "--file", str(stale), "--luna-run-start", START)
        self.assertEqual(code, 1)
        expired = self.handoff("2026-12-10T11:00:00+08:00", published="2026-12-08T09:00:00+08:00")
        code, _, _ = self.call_cli("import-handoff", "--file", str(expired), "--luna-run-start", START)
        self.assertEqual(code, 1)
        result = self.report("--luna-run-start", START)
        markdown = Path(result["report_path"]).read_text(encoding="utf-8")
        self.assertEqual(result["search_status"], dict.fromkeys(("ai", "agent", "software"), "not_run"))
        self.assertIn("本次 Luna 搜索没有可用交接", markdown)
        self.assertNotIn("离线 AI 新闻", markdown)

    def test_empty_and_failure_statuses_survive_report(self):
        """有效交接能包含查询为空或网络失败，同次仍可生成主日报。"""
        path = self.handoff("2026-12-10T11:00:00+08:00", status="network_error")
        self.assertEqual(self.call_cli("import-handoff", "--file", str(path), "--luna-run-start", START)[0], 0)
        result = self.report("--luna-run-start", START)
        self.assertEqual(result["search_status"]["ai"], "network_error")
        self.assertEqual(result["search_status"]["agent"], "empty")

    def test_confirmed_failure_reuses_original_file_and_unknown_send_blocks(self):
        """验证原文渲染、同日同目标复用及发送中禁止再次领取。"""
        path = self.handoff("2026-12-10T11:00:00+08:00")
        self.assertEqual(self.call_cli("import-handoff", "--file", str(path), "--luna-run-start", START)[0], 0)
        initial = self.report("--luna-run-start", START)
        self.assertNotIn("qq_report_path", initial)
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
        other = self.report("--luna-run-start", START, target="chat:other")
        self.assertNotEqual(other["report_path"], initial["report_path"])
        self.assertEqual(other["delivery_status"], "ready")


    def test_luna_report_excludes_bilibili_but_still_collects_youtube(self):
        """即使数据库已有 B 站订阅，Luna 也不初始化采集器或展示栏目。"""
        database = Database(self.paths.database_path)
        self.addCleanup(database.close)
        database.initialize()
        manager = CreatorAccountService(database)
        cursor = (NOW - timedelta(hours=4)).isoformat()
        bilibili = manager.add_account("https://space.bilibili.com/123", "test:owner", created_at=cursor)
        youtube = manager.add_account(
            "https://www.youtube.com/channel/UCabcdefghijklmnopqrstuv", "test:owner", created_at=cursor,
        )
        database.ensure_creator_checkpoint(bilibili["id"], "dynamic", cursor)
        database.mark_creator_checkpoint_success(bilibili["id"], "dynamic", cursor)
        opener = SequenceOpener([FakeResponse(b'<feed xmlns="http://www.w3.org/2005/Atom"/>')])
        with (
            patch("daily_intelligence.collectors.creators.BilibiliClient", side_effect=AssertionError("Luna 不采集 B 站")) as bili,
            patch("daily_intelligence.collectors.creators.YouTubeClient", return_value=YouTubeClient(opener=opener)),
        ):
            result = self.report("--luna-run-start", START)
        bili.assert_not_called()
        self.assertEqual(len(opener.requests), 1)
        self.assertEqual(result["creator_status"]["status"], "success")
        self.assertEqual(database.get_creator_checkpoint(youtube["id"], "video")["last_success_end"], NOW.isoformat())
        self.assertEqual(database.get_creator_checkpoint(bilibili["id"], "dynamic")["last_success_end"], cursor)
        markdown = Path(result["report_path"]).read_text(encoding="utf-8")
        self.assertIn("YouTube", markdown)
        self.assertNotIn("B站", markdown)
        self.assertNotIn("bilibili", markdown.lower())

    def test_creator_outages_do_not_block_reports_or_advance_failed_cursors(self):
        """假 HTTP 与时钟覆盖降级、定向暂停、补采和分页断点。"""
        cursor = NOW - timedelta(hours=4)
        database = Database(self.paths.database_path)
        self.addCleanup(database.close)
        database.initialize()
        manager = CreatorAccountService(database)
        account = manager.add_account(
            "https://space.bilibili.com/123", "test:owner", created_at=cursor.isoformat(),
        )
        youtube_id = "UCabcdefghijklmnopqrstuv"
        youtube = manager.add_account(
            f"https://www.youtube.com/channel/{youtube_id}", "test:owner", created_at=cursor.isoformat(),
        )
        database.ensure_creator_checkpoint(account["id"], "dynamic", cursor.isoformat())
        database.mark_creator_checkpoint_success(account["id"], "dynamic", cursor.isoformat())

        def collect_report(end, responses, expected_requests, switches):
            """以真实采集器调用日报 CLI，只替换时钟和 HTTP 响应。"""
            opener = SequenceOpener(responses)
            client = BilibiliClient(
                opener=opener,
                risk_controller=BilibiliRiskController(
                    database=database, clock=end.timestamp, minimum_request_interval_seconds=0,
                ),
            )
            yt_opener = SequenceOpener([FakeResponse(b'<feed xmlns="http://www.w3.org/2005/Atom"/>')])
            service = CreatorUpdatesService(
                database, BilibiliCollector(client), YouTubeCollector(YouTubeClient(opener=yt_opener)),
            )
            with (
                patch("daily_intelligence.cli.CreatorUpdatesService", return_value=service),
                patch("daily_intelligence.cli.creator_now", return_value=end),
                patch.dict(os.environ, switches),
            ):
                code, out, err = self.call_cli("report", "--json")
            self.assertEqual(code, 0, (out, err))
            self.assertEqual(len(opener.requests), expected_requests)
            self.assertEqual(len(yt_opener.requests), 1)
            self.assertEqual(database.get_creator_checkpoint(youtube["id"], "video")["last_success_end"], end.isoformat())
            result = json.loads(out)
            self.assertTrue(Path(result["qq_report_path"]).is_file())
            return Path(result["report_path"]).read_text(encoding="utf-8")

        original_cursor = cursor.isoformat()
        url = "https://api.bilibili.com/feed?credential=private"
        video_ok = [FakeResponse(bilibili_nav_payload()), FakeResponse(bilibili_video_payload())]
        first_end = NOW
        first = collect_report(
            first_end, [*video_ok, HTTPError(url, 412, "private", {"Retry-After": "7200"}, None)],
            3, {"BILIBILI_PAUSE_VIDEO": "0", "BILIBILI_PAUSE_DYNAMIC": "0"},
        )
        self.assertIn("dynamic 请求失败（HTTP 412", first)
        self.assertIn("暂未核实", first)
        self.assertIn(f"上次成功时间 {original_cursor}", first)
        self.assertNotIn("credential=private", first)
        self.assertEqual(database.get_creator_checkpoint(account["id"], "dynamic")["last_success_end"], original_cursor)
        self.assertEqual(database.get_creator_checkpoint(account["id"], "video")["last_success_end"], first_end.isoformat())

        skipped = collect_report(
            NOW + timedelta(hours=1), [], 0,
            {"BILIBILI_PAUSE_VIDEO": "1", "BILIBILI_PAUSE_DYNAMIC": "0"},
        )
        self.assertIn("dynamic 冷却跳过（未发请求）", skipped)
        self.assertIn("BILIBILI_PAUSE_VIDEO", skipped)
        self.assertEqual(database.get_creator_checkpoint(account["id"], "dynamic")["last_success_end"], original_cursor)
        self.assertEqual(database.get_creator_checkpoint(account["id"], "video")["last_success_end"], first_end.isoformat())

        event = {
            "id_str": "backfill", "modules": {
                "module_author": {"pub_ts": int((cursor + timedelta(minutes=10)).timestamp())},
                "module_dynamic": {"desc": {"text": "动态补采结果"}},
            },
        }
        recovered_at = NOW + timedelta(hours=2)
        recovered = collect_report(
            recovered_at,
            [FakeResponse(json.dumps({"code": 0, "data": {"items": [event], "has_more": False}}).encode())],
            1, {"BILIBILI_PAUSE_VIDEO": "1", "BILIBILI_PAUSE_DYNAMIC": "0"},
        )
        self.assertIn("动态补采结果", recovered)
        self.assertEqual(database.get_creator_checkpoint(account["id"], "dynamic")["last_success_end"], recovered_at.isoformat())

        event["id_str"] = "limited"
        point = recovered_at + timedelta(minutes=30)
        event["modules"]["module_author"]["pub_ts"] = int(point.timestamp())
        gap = collect_report(
            NOW + timedelta(hours=3),
            [*video_ok, FakeResponse(json.dumps({"code": 0, "data": {"items": [event], "has_more": True}}).encode())],
            3, {"BILIBILI_PAUSE_VIDEO": "0", "BILIBILI_PAUSE_DYNAMIC": "0"},
        )
        self.assertIn(f"未覆盖区间 ({recovered_at.isoformat()}, {point.isoformat()}]", gap)
        self.assertEqual(database.get_creator_checkpoint(account["id"], "dynamic")["last_success_end"], recovered_at.isoformat())
        self.assertNotIn("private", gap)

        pause_dynamic = collect_report(
            NOW + timedelta(hours=4), video_ok, 2,
            {"BILIBILI_PAUSE_VIDEO": "0", "BILIBILI_PAUSE_DYNAMIC": "1"},
        )
        self.assertIn("BILIBILI_PAUSE_DYNAMIC", pause_dynamic)
        self.assertEqual(database.get_creator_checkpoint(account["id"], "dynamic")["last_success_end"], recovered_at.isoformat())
