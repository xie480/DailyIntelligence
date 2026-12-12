"""Luna 分池配额及编辑边界回归。"""

from datetime import datetime, timedelta, timezone
import json
import unittest

from daily_intelligence.config import RuntimePaths
from daily_intelligence.database import Database
from daily_intelligence.luna import LunaRun
from daily_intelligence.luna_edition import select_edition, render_edition, write_facts
from daily_intelligence.models import Item
from daily_intelligence.profile import InterestProfileStore
from daily_intelligence.recommendations import RecommendationEngine
from tests.test_support import temporary_directory


NOW = datetime(2026, 12, 12, 12, tzinfo=timezone.utc)


class EditionTests(unittest.TestCase):
    """使用真实 SQLite 和画像打分检查 Luna 选稿。"""

    def setUp(self):
        """初始化独立数据库和本次交接。"""
        temp = temporary_directory(prefix="luna-edition-")
        self.addCleanup(temp.cleanup)
        self.paths = RuntimePaths.from_data_dir(temp.name).ensure()
        self.db = Database(self.paths.database_path)
        self.db.initialize()
        self.addCleanup(self.db.close)
        self.engine = RecommendationEngine(self.db, InterestProfileStore(self.paths, self.db))
        self.run_info = LunaRun(NOW.isoformat(), "Asia/Shanghai", NOW)
        self.status = {"news": [], "collection_stats": {}}

    def add_news(self, name, hour=2, **fields):
        """将给定标题和发布时间写入库与已核实交接，返回原文。"""
        url = f"https://example.org/{name}"
        stamp = (NOW - timedelta(hours=hour)).isoformat()
        self.db.upsert_item(Item("news", name, url, "官方", published_at=stamp))
        news = dict(title=name, category="ai", url=url, published_at=stamp, event_at=None,
                    source_name="官方", evidence_urls=[url], summary="已核实的原文", **fields)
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
