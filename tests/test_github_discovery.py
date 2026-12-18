"""用合成响应隔离测试 GitHub 三路发现，数字和时间均非项目真实记录。"""

from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
from io import StringIO
import json
from pathlib import Path
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import unquote

from daily_intelligence.cli import main
from daily_intelligence.collectors.github import GitHubClient, GitHubCollector, TRENDING_URL
from daily_intelligence.config import RuntimePaths
from daily_intelligence.database import Database
from daily_intelligence.handoff import HandoffValidationError, load_handoff
from daily_intelligence.report_state import ReportDeliveryStore, ReportRun
from tests.test_collectors import FakeResponse, SequenceOpener, request_header
from tests.test_support import temporary_directory


NOW = datetime(2026, 12, 18, 1, 2, 3, tzinfo=timezone.utc)
FREEFALL = "walidboulanouar/freefall"
CARD = f"""
<article class="Box-row">
  <h2><a href="/{FREEFALL}">walidboulanouar / freefall</a></h2>
  <p>Interactive AI demo</p>
  <a href="/{FREEFALL}/stargazers"><svg></svg>1,002</a>
  <a href="/{FREEFALL}/forks">9</a>
  <span>Built by <a href="/contributor"></a></span>
  <span><svg></svg>42 stars today</span>
</article>
"""


def repository(number, name, created=NOW, **fields):
    """按 ID、仓库名和创建时刻构造 Search 行，推送时间刻意固定。"""
    return dict(id=number, full_name=name, html_url=f"https://github.com/{name}",
                created_at=created.isoformat(), pushed_at=NOW.isoformat(),
                stargazers_count=1002, description="Interactive AI demo", **fields)


def search(*rows):
    """封装指定仓库为可注入的 Search HTTP 响应。"""
    return FakeResponse(json.dumps({"items": rows}).encode())


def fixture_client(*responses):
    """固定网络顺序并关闭实际等待，返回认证客户端。"""
    return GitHubClient(token="fixture-only", opener=SequenceOpener(list(responses)), retries=0)


class DiscoveryTests(unittest.TestCase):
    """对照关键词结果，核验独立入口和故障隔离。"""

    def collect(self, *responses):
        """按关键词、榜单、新仓顺序执行离线采集。"""
        self.client = fixture_client(*responses)
        self.collector = GitHubCollector(self.client)
        return self.collector.collect(run_at=NOW, trending=True, new_repos=True, include_releases=False)

    def test_keyword_miss_and_merged_evidence(self):
        """关键词漏掉的项目可从全站候选进入，榜单不携带认证头。"""
        old = repository(1, "demo/other")
        baseline = GitHubCollector(fixture_client(search(old))).collect(include_releases=False)
        self.assertNotIn(FREEFALL, [item.title for item in baseline])
        rows = self.collect(search(old), FakeResponse(CARD.encode()), search(repository(2, FREEFALL)))
        self.assertEqual(len(rows), 2)
        item = rows[1]
        self.assertEqual((item.title, item.external_id), (FREEFALL, "2"))
        trend, recent = item.metadata["discoveries"]
        self.assertEqual((trend["rank"], trend["window"], trend["stars"], trend["stars_today"]),
                         (1, "daily", 1002, 42))
        self.assertEqual(trend["url"], TRENDING_URL)
        self.assertNotIn("stars_today", recent)
        _, page, api = self.client.opener.requests
        self.assertIsNone(request_header(page, "Authorization"))
        self.assertTrue(request_header(api, "Authorization"))
        self.assertIn("created:2026-12-11T01:02:03Z..2026-12-18T01:02:03Z", unquote(api.full_url))
        self.assertIn("sort=stars&order=desc", api.full_url)
        self.assertNotIn("pushed", api.full_url)

    def test_aliases_and_similar_names(self):
        """同 ID 改名及无 ID 大小写别名保留全部入口，相似标题的不同仓库分开。"""
        rows = self.collect(search(repository(2, "former/name"), repository(3, FREEFALL+"2")),
                            FakeResponse(CARD.encode()), search(repository(2, FREEFALL.upper())))
        self.assertEqual(len(rows), 2)
        self.assertEqual({e["route"] for e in rows[0].metadata["discoveries"]},
                         {"trending", "keyword", "new_repos"})

    def test_created_boundaries_and_bad_page(self):
        """验证精确七天左开右闭、归档与 fork 排除，以及页面变更时的错误记录。"""
        start = NOW - timedelta(days=7)
        tick = timedelta(microseconds=1)
        rows = self.collect(search(), FakeResponse(b"<html>challenge</html>"),
                            search(repository(1, "r/old", start), repository(2, "r/in", start + tick),
                                   repository(3, "r/end"), repository(4, "r/future", NOW + tick),
                                   repository(5, "r/fork", fork=True), repository(6, "r/a", archived=True)))
        self.assertEqual([r.title for r in rows], ["r/in", "r/end"])
        self.assertEqual(self.collector.stats["trending"]["error"], "TrendingFormatError")
        self.assertEqual(self.collector.stats["new_repos"], dict(fetched=6, retained=2, error=None))

    def test_partial_search(self):
        """一页成功后遇到限流仍保留上一页、榜单与关键词，不输出异常正文。"""
        first = search(*(repository(i, f"r/{i}") for i in range(1, 31)))
        for code in (403, 429):
            rows = self.collect(search(repository(90, "k/a")), FakeResponse(CARD.encode()), first,
                                HTTPError("", code, "fixture-only", {}, None))
            self.assertEqual(len(rows), 32)
            self.assertEqual(self.collector.stats["new_repos"]["error"], f"HTTP {code}")
            self.assertNotIn("fixture-only", str(self.collector.stats))

    def test_keyword_failure_and_page_budget(self):
        """关键词失败时仍读全站两路，第二页达到候选上限即停止。"""
        pages = [search(*(repository(i, f"r/{i}") for i in range(n, n + 30))) for n in (1, 31)]
        rows = self.collect(HTTPError("", 403, "blocked", {}, None), FakeResponse(CARD.encode()), *pages)
        self.assertEqual(len(rows), 41)
        self.assertEqual(self.collector.stats["keyword"]["error"], "HTTP 403")
        self.assertEqual(len(self.client.opener.requests), 4)

class DraftTests(unittest.TestCase):
    """在临时 SQLite 验证采集、跨日冷却和 Luna 两次草稿，禁止真实网络和投递。"""

    def setUp(self):
        """隔离运行目录，模拟未显式配置新开关的部署。"""
        temp = temporary_directory(prefix="daily-intelligence-github-")
        self.addCleanup(temp.cleanup)
        self.paths = RuntimePaths.from_data_dir(temp.name).ensure()
        self.db = Database(self.paths.database_path)
        self.db.initialize()
        self.addCleanup(self.db.close)
        self.options = {"queries": [{"query": "topic:agent"}], "include_readme": False}
        self.started = NOW.isoformat()
        self.cutoff = (NOW - timedelta(hours=26)).isoformat()
        clock = patch("daily_intelligence.cli.datetime", wraps=datetime)
        clock.start().now.return_value = NOW + timedelta(minutes=10)
        self.addCleanup(clock.stop)
        report_clock = patch("daily_intelligence.cli.creator_now", return_value=NOW + timedelta(minutes=10))
        report_clock.start()
        self.addCleanup(report_clock.stop)

    def command(self, *args):
        """用指定命令运行实际 CLI，返回标准输出并检查错误流脱敏。"""
        out, err = StringIO(), StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = main(["--data-dir", str(self.paths.data_dir), "--timezone", "Asia/Shanghai", *args,
                         "--run-start", self.started])
        self.assertEqual(code, 0, err.getvalue())
        self.assertNotIn("fixture-only", out.getvalue() + err.getvalue())
        return out.getvalue()

    def collect(self, *responses):
        """向同一轮采集注入网络响应，读取分路计数。"""
        self.paths.sources_path.write_text(json.dumps({"github": self.options}), encoding="utf-8")
        with patch("daily_intelligence.cli.GitHubClient", return_value=fixture_client(*responses)):
            return json.loads(self.command("collect-github", "--no-releases"))

    def draft(self):
        """按云端参数读取 candidates.json，检查没有记录投递或推荐。"""
        result = json.loads(self.command("report", "--target", "fixture", "--dry-run", "--json",
                                         "--cutoff", self.cutoff))
        self.assertEqual(self.db.connection.execute("SELECT COUNT(*) FROM report_deliveries").fetchone()[0], 0)
        self.assertEqual(self.db.list_feedback(action="recommended"), [])
        return json.loads(Path(result["draft_path"]).read_text(encoding="utf-8"))

    def test_draft_to_handoff(self):
        """新方向先出现在待选池，核实具体用法后才能补位，不因上榜自动入选。"""
        card = CARD.replace("Interactive AI demo", "A new way to explore")
        old = NOW - timedelta(days=5)
        project = repository(42, FREEFALL, old)
        project["description"] = "A new way to explore"
        unrelated = repository(3, "other/old", old)
        stats = self.collect(search(), FakeResponse(card.encode()), search(project, unrelated))
        self.assertEqual(stats["merged"], 2)
        first = self.draft()
        self.assertEqual(len(first["GitHub 待选池"]), 2)
        self.assertEqual(first["GitHub 项目"], [])
        sample = json.loads(Path("config/hermes-handoff.example.json").read_text(encoding="utf-8"))
        sample.update(generated_at=self.started, window_hours=26, news=[],
                      collection_stats={"report_run_started_at": self.started},
                      search_status=dict(ai="empty", agent="empty", software="not_run"))
        sample["projects"][0].update(repository=FREEFALL, summary="离线测试中的互动体验。",
                                     evidence_urls=[project["html_url"]])
        path = self.paths.data_dir / "handoff.json"
        path.write_text(json.dumps(sample), encoding="utf-8")
        self.command("import-handoff", "--file", str(path), "--cutoff", self.cutoff)
        final = self.draft()
        self.assertEqual(len(final["GitHub 项目"]), 1)
        picked = final["GitHub 项目"][0]
        self.assertEqual((picked["title"], picked["reason"]), (FREEFALL, "近期走红"))
        self.assertIsNone(picked["snapshot_change"])
        self.assertEqual(len(picked["discoveries"]), 2)

    def test_snapshot_and_reading(self):
        """窗内净增长可走红，跨窗净增长只能补读，创建时间用真实截稿而非执行命令时间。"""
        self.options["trending"] = False
        old = NOW - timedelta(hours=40)
        for name, hours in (("r/rising", 24), ("r/reading", 27)):
            stamp = NOW - timedelta(hours=hours)
            self.db.save_repo_snapshot(name, stamp.date().isoformat(), 800, 2, stamp.isoformat())
        stats = self.collect(search(), search(repository(1, "r/rising", old), repository(2, "r/reading", old),
                                               repository(3, "r/new", NOW - timedelta(hours=25)),
                                               repository(4, "r/future", NOW + timedelta(seconds=1))))
        self.assertNotIn("trending", stats["routes"])
        data = self.draft()
        self.assertEqual([r["title"] for r in data["近期补读"]], ["r/reading"])
        items = {r["title"]: r for r in data["GitHub 项目"]}
        self.assertEqual(set(items), {"r/rising", "r/new"})
        self.assertEqual(items["r/new"]["reason"], "新建仓库")
        self.assertEqual(items["r/rising"]["snapshot_change"]["net"], 202)
        self.assertEqual(items["r/rising"]["basis"], "快照净增长")

    def test_cooldown_survives_rename_and_missing_id(self):
        """改名后仅从榜单再发现，原行号、仓库 ID 和跨日去重仍有效。"""
        previous = NOW - timedelta(days=1)
        collector = GitHubCollector(fixture_client(search(repository(42, "old/name", previous))))
        item = collector.collect(run_at=previous, include_releases=False)[0]
        item.metadata["latest_release"] = {"published_at": previous.isoformat(), "tag": "v1"}
        item_id = self.db.upsert_item(item)
        with patch("daily_intelligence.database.now_iso", return_value=previous.isoformat()):
            self.db.save_feedback(action="recommended", target="old/name", item_id=item_id)
        self.assertEqual(self.db.upsert_item(item.with_updates(repo_full_name=FREEFALL.upper(),
                         url=f"https://github.com/{FREEFALL.upper()}")), item_id)
        self.options["new_repos"] = False
        stats = self.collect(HTTPError("", 429, "fixture-only", {}, None), FakeResponse(CARD.encode()))
        self.assertEqual(stats["status"], "partial")
        self.assertEqual(self.db.get_run(f"github:{NOW.date()}")["status"], "partial")
        self.assertEqual(self.db.count_items(), 1)
        self.assertEqual(self.db.get_item(item_id)["external_id"], "42")
        result = json.loads(self.command("report", "--draft", "--json", "--cutoff", self.cutoff))
        data = json.loads(Path(result["draft_path"]).read_text(encoding="utf-8"))
        self.assertEqual(data["GitHub 项目"], [])
        self.assertEqual(data["GitHub 待选池"], [])

    def test_cursor_is_target_specific(self):
        """同目标仅已送达版本提供起点，失败和其他目标不能推进。"""
        for days, state, target in ((3, "sent", "a"), (2, "failed", "a"), (1, "sent", "b")):
            end = NOW - timedelta(days=days)
            self.db.connection.execute(
                "INSERT INTO report_deliveries(report_date, target, state, payload) VALUES (?, ?, ?, ?)",
                (end.date().isoformat(), target, state, json.dumps({"window_end": end.isoformat()})),
            )
        self.assertEqual(ReportDeliveryStore(self.db, NOW.date(), "a").previous_end(), NOW - timedelta(days=3))

    def test_reused_name_does_not_inherit_old_identity(self):
        """两个已知 ID 即使复用同一个仓库地址也不能互相覆盖。"""
        for number in (101, 102):
            client = fixture_client(search(repository(number, "example/reused")))
            item = GitHubCollector(client).collect(run_at=NOW, include_releases=False)[0]
            self.db.upsert_item(item)
        self.assertEqual({row["external_id"] for row in self.db.list_items()}, {"101", "102"})

    def test_no_reserved_seats(self):
        """标签和总星数不保送，全站发现同样不能抢占更有用途证据的候选。"""
        keywords = [repository(i, f"org{i}/app") for i in range(1, 12)]
        recent = repository(100, "test/infra")
        recent.update(description="AI Agent framework", stargazers_count=900000)
        page = CARD.replace("Interactive AI demo", "Library for data collections")
        self.collect(search(*keywords), FakeResponse(page.encode()), search(recent))
        draft = self.draft()
        self.assertEqual(len(draft["GitHub 待选池"]), 13)
        self.assertEqual(len(draft["GitHub 项目"]), 10)
        self.assertTrue(all(item["title"].endswith("/app") for item in draft["GitHub 项目"]))

    def test_time_boundaries_in_handoff(self):
        """精确窗口允许超过 24 小时的当期新闻，拒绝截稿之后的内容。"""
        sample = json.loads(Path("config/hermes-handoff.example.json").read_text(encoding="utf-8"))
        news = sample["news"][0]
        news.update(published_at=(NOW - timedelta(hours=25)).isoformat(), event_at=None)
        sample.update(generated_at=(NOW + timedelta(minutes=1)).isoformat(), window_hours=26,
                      news=[news], projects=[], collection_stats={"report_run_started_at": self.started},
                      search_status=dict(ai="success", agent="empty", software="not_run"))
        path = self.paths.data_dir / "news.json"
        path.write_text(json.dumps(sample), encoding="utf-8")
        self.command("import-handoff", "--file", str(path), "--cutoff", self.cutoff)
        self.assertEqual(len(self.draft()["AI 与 Agent 新闻"]), 1)
        run = ReportRun(self.started, "Asia/Shanghai", NOW + timedelta(minutes=5), self.cutoff)
        for stamp in (self.cutoff, (NOW + timedelta(seconds=1)).isoformat()):
            payload = load_handoff(path)
            payload["news"][0]["published_at"] = stamp
            with self.assertRaises(HandoffValidationError):
                run.validate(payload)
