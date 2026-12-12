"""Luna 独立选稿，编辑只提交与事实摘要绑定的中文段落。"""

from __future__ import annotations

from datetime import timedelta
from hashlib import sha256
import json
from pathlib import Path
import re
from zoneinfo import ZoneInfo

from .deduplication import normalize_url
from .luna import LunaRun, NEWS_WINDOW_HOURS, READING_HOURS, _aware_time
from .recommendations import RecommendationEngine
from .report import _save_markdown


QUOTA = 10
ACTIVE_DAYS = 7
LOW_STARS = 100
BEIJING = ZoneInfo("Asia/Shanghai")
SECTIONS = ("GitHub 项目", "AI 与 Agent 新闻", "近期补读", "YouTube 更新")
NUMBER = re.compile(r"\d+(?:[.,]\d+)*%?")
RELEASE = re.compile(r"github\.com/([^/]+/[^/]+)/releases/tag/([^?#]+)", re.I)
BLOCKED = re.compile(r"bilibili|b23\.tv|B\s*站", re.I)


def _project(item: dict, run: LunaRun) -> dict | None:
    """按发布、推送或低星证据给仓库标注入选原因，无依据时排除。"""
    meta = item["metadata"]
    release = meta.get("latest_release") or {}
    name = item.get("repo_full_name") or item["title"]
    facts = dict(title=name, url=item["url"], source="GitHub", summary=item["summary"],
                 stars=item["stars"], evidence_urls=[item["url"]])
    for reason, value in (("近期发布", release.get("published_at")),
                          ("近期推送", meta.get("pushed_at") or item["published_at"])):
        stamp = _aware_time(value)
        if stamp and run.now - timedelta(days=ACTIVE_DAYS) < stamp <= run.now:
            if reason == "近期发布":
                facts["version"] = release.get("tag")
                if release.get("url"):
                    facts["evidence_urls"].append(release["url"])
            return dict(facts, reason=reason, published_at=value)
    if item["stars"] is not None and 0 <= item["stars"] < LOW_STARS and item["summary"]:
        return dict(facts, reason="低星探索", published_at=None)
    return None


def _event_keys(news: dict, events: dict) -> set[str]:
    """合并同一发布的别名、证据链接及产品版本，保留不同版本。"""
    keys = {normalize_url(url) for url in [news["url"], *news["evidence_urls"]]}
    if events.get(news["url"]):
        keys.add("event:" + str(events[news["url"]]).casefold())
    for url in tuple(keys):
        match = RELEASE.search(url)
        if match:
            product = match[1].split("/")[-1].casefold()
            keys.add(product + ":" + match[2].casefold().removeprefix("v"))
    match = re.search(r"([\w.-]+)\s+v?(\d+(?:\.\d+)+)", news["title"], re.I)
    if match:
        keys.add(match[1].casefold() + ":" + match[2])
    return keys


def select_edition(engine: RecommendationEngine, run: LunaRun, status: dict) -> tuple[list, list]:
    """分别评分后按仓库和事件去重，返回四栏事实及应写入推荐历史的行。"""
    sections = [[] for _ in SECTIONS]
    selected = []
    stats = status.get("collection_stats", {})
    verified = {normalize_url(n["url"]): n for n in status.get("news", [])
                if n["category"] in {"ai", "agent"}}
    seen = set()
    candidates = []
    for kind in ("github", "news"):
        for row in engine.recommend(item_type=kind, limit=None, now=run.now, record=False):
            if BLOCKED.search(row["title"] + row["url"]):
                continue
            if kind == "github":
                facts = _project(row, run)
                if facts:
                    candidates.append((0, row, facts, {facts["title"].casefold()}))
                continue
            news = verified.get(row["normalized_url"])
            if not news:
                continue
            # 编辑期间跨过窗口的稿件也不能冒充当天新闻。
            earliest = min(_aware_time(news[key] or news["published_at"])
                           for key in ("published_at", "event_at"))
            age = run.now - earliest
            if age > timedelta(hours=READING_HOURS):
                continue
            section = 1
            if age >= timedelta(hours=NEWS_WINDOW_HOURS):
                if news["url"] not in stats.get("reading_urls", []):
                    continue
                section = 2
            candidates.append((section, row, news, _event_keys(news, stats.get("events", {}))))

    # 同分池内先保留各来源的首条，再用其余稿件补足。
    sources = set()
    ranked = []
    for index, row, facts, keys in candidates:
        origin = (index, facts.get("source_name") or facts["title"].split("/")[0])
        ranked.append((index, origin in sources, row, facts, keys))
        sources.add(origin)
    for index, _, row, facts, keys in sorted(ranked, key=lambda entry: entry[:2]):
        if len(sections[index]) >= QUOTA or keys & seen:
            continue
        seen.update(keys)
        sections[index].append(facts)
        selected.append(row)
    return sections, selected
