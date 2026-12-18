"""用合成响应隔离测试 GitHub 三路发现，数字和时间均非项目真实记录。"""

from datetime import datetime, timedelta, timezone
import json
import unittest
from urllib.error import HTTPError
from urllib.parse import unquote

from daily_intelligence.collectors.github import GitHubClient, GitHubCollector, TRENDING_URL
from tests.test_collectors import FakeResponse, SequenceOpener, request_header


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
