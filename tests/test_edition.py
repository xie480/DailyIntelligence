"""共享日报分池配额及编辑边界回归。"""

from datetime import datetime, timedelta, timezone
import json
from urllib.parse import quote
import unittest

from daily_intelligence.config import RuntimePaths
from daily_intelligence.database import Database
from daily_intelligence.report_state import ReportRun
from daily_intelligence.edition import select_edition, render_edition, write_facts
from daily_intelligence.models import Item
from daily_intelligence.profile import InterestProfileStore
from daily_intelligence.recommendations import RecommendationEngine
from tests.test_support import temporary_directory


NOW = datetime(2026, 12, 12, 12, tzinfo=timezone.utc)


class EditionTests(unittest.TestCase):
    """使用真实 SQLite 和画像打分检查共享日报选稿。"""

    def setUp(self):
        """初始化独立数据库和本次交接。"""
        temp = temporary_directory(prefix="shared-edition-")
        self.addCleanup(temp.cleanup)
        self.paths = RuntimePaths.from_data_dir(temp.name).ensure()
        self.db = Database(self.paths.database_path)
        self.db.initialize()
        self.addCleanup(self.db.close)
        self.engine = RecommendationEngine(self.db, InterestProfileStore(self.paths, self.db))
        self.run_info = ReportRun(NOW.isoformat(), "Asia/Shanghai", NOW)
        self.status = {"news": [], "collection_stats": {}}

    def add_news(self, name, hour=2, **fields):
        """将给定标题和发布时间写入库与已核实交接，返回原文。"""
        url = f"https://example.org/{quote(name)}"
        stamp = (NOW - timedelta(hours=hour)).isoformat()
        self.db.upsert_item(Item("news", name, url, "官方", published_at=stamp))
        news = dict(title=name, category="ai", url=url, published_at=stamp, event_at=None,
                    source_name="官方", source_verified=True, evidence_urls=[url],
                    summary="已核实的原文")
        news.update(fields)
        self.status["news"].append(news)
        return news

    def test_independent_pools(self):
        """超过旧上限的高分仓库也不能挤掉同一分类的十条新闻。"""
        for index in range(10):
            self.add_news(f"模型{index}")
        for index in range(510):
            name = f"org/Codex-{index}"
            self.db.upsert_item(Item("github", name, f"https://github.com/{name}", "GitHub",
                                     repo_full_name=name, published_at=NOW.isoformat()))
        sections, rows = select_edition(self.engine, self.run_info, self.status)
        self.assertEqual(list(map(len, sections)), [10, 10, 0, 0])
        self.assertEqual(len({row["id"] for row in rows}), 20)
        raw = write_facts(self.paths.data_dir, sections)
        data = json.loads(raw.read_text(encoding="utf-8"))
        edits = {item["edit_id"]: f"可以在本地试用这个工具，先拿现有任务核对效果。{item['title']}"
                 for group in data.values() for item in group}
        file = self.paths.data_dir / "edits.json"
        file.write_text(json.dumps(edits), encoding="utf-8")
        status = dict(github_status="success", rss_status="success", search_status={"ai":"success","agent":"empty"})
        text, state = render_edition(NOW.date(), sections, status, {"status": "success"}, str(file))
        self.assertEqual(state, "edited")
        self.assertEqual(text.count("### ["), 20)
        self.assertNotIn("还缺", text)
        self.assertNotIn("匹配兴趣", text)

    def test_evidence_and_time(self):
        """同一 Release 的三条线索只占一个名额，旧稿单列，过期稿剔除。"""
        self.add_news("Tool v1.2")
        release = self.add_news("工具发布")
        release["evidence_urls"] = ["https://github.com/org/tool/releases/tag/v1.2"]
        self.add_news("RSS")["evidence_urls"] = release["evidence_urls"]
        self.add_news("Tool v2.0")
        self.add_news("软件")["category"] = "software"
        old = self.add_news("补读", 45)
        expired = self.add_news("过期", 73)
        self.status["collection_stats"]["reading_urls"] = [old["url"], expired["url"]]
        sections, _ = select_edition(self.engine, self.run_info, self.status)
        self.assertEqual(list(map(len, sections)), [0, 2, 1, 0])

    def test_insufficient_candidates_are_reported_without_fabrication(self):
        """候选不足时如实显示数量缺口，中文编辑失败保留并标记原稿。"""
        self.add_news("已核实消息一")
        self.add_news("已核实消息二")
        sections, _ = select_edition(self.engine, self.run_info, self.status)
        status = {
            "github_status": "not_run",
            "rss_status": "empty",
            "search_status": {"ai": "success", "agent": "empty"},
        }

        markdown, editorial_status = render_edition(
            NOW.date(),
            sections,
            status,
            {"status": "not_configured"},
            None,
        )

        self.assertEqual(list(map(len, sections)), [0, 2, 0, 0])
        self.assertEqual(editorial_status, "failed")
        self.assertIn("项目收录 0 条，还缺 10 条", markdown)
        self.assertIn("近 24 小时新闻收录 2 条，还缺 8 条", markdown)
        self.assertGreaterEqual(markdown.count("【中文编辑未通过，保留原稿】"), 2)
        self.assertNotIn("已核实消息三", markdown)

    def test_date_only_news_is_reading_only_and_keeps_original_date(self):
        """只有原始发布日期的新闻须单列补读，不能推算成当天新闻。"""
        url = "https://example.org/date-only"
        published = "2026-12-11"
        self.db.upsert_item(
            Item("news", "只提供日期的官方更新", url, "官方", published_at=published,
                 summary="官方页面说明了这次更新的用途。", category="ai")
        )
        self.status["news"].append(
            dict(title="只提供日期的官方更新", category="ai", url=url,
                 published_at=published, event_at=None, source_name="官方",
                 source_verified=True, evidence_urls=[url], summary="官方页面说明了这次更新的用途。")
        )
        self.status["collection_stats"]["reading_urls"] = [url]

        sections, _ = select_edition(self.engine, self.run_info, self.status)
        self.assertEqual(list(map(len, sections)), [0, 0, 1, 0])
        status = {
            "github_status": "not_run",
            "rss_status": "success",
            "search_status": {"ai": "success", "agent": "empty"},
        }
        markdown, _ = render_edition(NOW.date(), sections, status, {"status": "not_configured"}, None)
        self.assertIn("原始发布日期 2026-12-11（来源未提供时分）", markdown)
        self.assertIn("近 24 小时新闻收录 0 条，还缺 10 条", markdown)

    def test_unverified_news_and_future_event_are_excluded(self):
        """缺少原文核实的新闻及未来发布时间不能进入日报。"""
        self.add_news("未核实内容", source_verified=False)
        self.add_news("未来内容", hour=-1)

        sections, _ = select_edition(self.engine, self.run_info, self.status)

        self.assertEqual(list(map(len, sections)), [0, 0, 0, 0])

    def test_event_first_policy_rejects_routine_and_preserves_real_incidents(self):
        """热点、隐私披露优先，例行更新、未分类与未核实事件不占名额。"""
        self.status["collection_stats"]["news_policy"] = "event_first_v1"
        for i in range(15):
            self.add_news(f"Routine release {i}", news_kind="routine_update")
        self.add_news("Unclassified old candidate")
        for i in range(10):
            self.add_news(f"Major capability {i}", news_kind="major_release")
        disclosure = self.add_news("Desktop device privacy disclosure",
                                   news_kind="security_incident",
                                   source_name="Independent researcher")
        duplicate = self.add_news("Independent coverage of the same disclosure",
                                  news_kind="security_incident",
                                  source_name="Technology press")
        self.status["collection_stats"]["events"] = {
            disclosure["url"]: "desktop-privacy-disclosure",
            duplicate["url"]: "desktop-privacy-disclosure",
        }
        trend = self.add_news("Community breakout", news_kind="community_trend")
        self.add_news("Unverified breach", news_kind="security_incident", source_verified=False)
        sections, _ = select_edition(self.engine, self.run_info, self.status)
        titles = {item["title"] for item in sections[1]}
        self.assertEqual(len(sections[1]), 10)
        self.assertEqual(len({disclosure["title"], duplicate["title"]} & titles), 1)
        self.assertIn(trend["title"], titles)
        self.assertTrue(all(item["news_kind"] in {"security_incident", "community_trend"}
                            for item in sections[1][:2]))
        self.assertNotIn("Unclassified old candidate", titles)
        self.assertNotIn("Unverified breach", titles)
        self.assertFalse(any(title.startswith("Routine release") for title in titles))

    def test_event_first_does_not_fill_missing_news_or_change_project_pool(self):
        """证据不足保留缺口，过期例行更新也不得进入补读。"""
        self.status["collection_stats"]["news_policy"] = "event_first_v1"
        self.add_news("Routine today", news_kind="routine_update")
        old = self.add_news("Routine old", 45, news_kind="routine_update")
        self.status["collection_stats"]["reading_urls"] = [old["url"]]
        self.add_news("Important research", news_kind="research_breakthrough")
        self.db.upsert_item(Item("github", "org/interesting", "https://github.com/org/interesting",
                                 "GitHub", repo_full_name="org/interesting",
                                 published_at=NOW.isoformat()))
        sections, _ = select_edition(self.engine, self.run_info, self.status)
        self.assertEqual(list(map(len, sections)), [1, 1, 0, 0])
        self.assertEqual(sections[1][0]["title"], "Important research")

    def test_release_patch_grouping(self):
        """相邻碎补丁合并，人工核实不同事件后可单列。"""
        urls = []
        for version in ("1.1.1", "1.1.2"):
            item = self.add_news(f"工具更新 {version}")
            release = f"https://github.com/team/tool/releases/tag/v{version}"
            item["evidence_urls"] = [release]
            urls.append(item["url"])
        sections, _ = select_edition(self.engine, self.run_info, self.status)
        self.assertEqual(len(sections[1]), 1)
        self.status["collection_stats"]["events"] = dict(zip(urls, ("安装方式", "模型支持")))
        sections, _ = select_edition(self.engine, self.run_info, self.status)
        self.assertEqual(len(sections[1]), 2)
