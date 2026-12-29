"""GPT Dots 与 Hermes 共用的日报选稿，编辑只提交与事实摘要绑定的中文段落。"""

from __future__ import annotations

from datetime import datetime, timedelta
from hashlib import sha256
import json
from pathlib import Path
import re
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from .deduplication import normalize_url
from .handoff import NEWS_KIND_PRIORITY, NEWS_POLICY_EVENT_FIRST
from .report_state import ReportRun, NEWS_WINDOW_HOURS, READING_HOURS, _aware_time, _date_only
from .recommendations import RecommendationEngine
from .report import _save_markdown


QUOTA = 10
ACTIVE_DAYS = 7
LOW_STARS = 100
MIN_CHINESE_CHARS = 12
BEIJING = ZoneInfo("Asia/Shanghai")
SECTIONS = ("GitHub 项目", "AI 与 Agent 新闻", "近期补读", "YouTube 更新")
NUMBER = re.compile(r"\d+(?:[.,]\d+)*%?")
RELEASE = re.compile(r"github\.com/([^/]+/[^/]+)/releases/tag/([^?#]+)", re.I)
BLOCKED = re.compile(r"bilibili|b23\.tv|B\s*站", re.I)


def _project(item: dict, run: ReportRun) -> dict | None:
    """区分当期事件、补读和仅待核实的发现记录，保留各入口原始证据。"""
    meta = item["metadata"]
    release = meta.get("latest_release") or {}
    name = item.get("repo_full_name") or item["title"]
    facts = dict(title=name, url=item["url"], source="GitHub", summary=item["summary"],
                 stars=item["stars"], evidence_urls=[item["url"]])
    discoveries = meta.get("discoveries") or []
    if discoveries:
        facts.update(repo_id=item.get("external_id"), discoveries=discoveries,
                     created_at=meta.get("created_at"), snapshot_change=meta.get("snapshot_change"),
                     homepage=meta.get("homepage"), project_analysis=meta.get("project_analysis"))
        for entry in discoveries:
            if entry["url"] not in facts["evidence_urls"]:
                facts["evidence_urls"].append(entry["url"])

    start, end = run.project_cutoff, run.started_at
    released = _aware_time(release.get("published_at"))
    if released and start < released <= end:
        if release.get("url"):
            facts["evidence_urls"].append(release["url"])
        return dict(facts, reason="近期发布", version=release.get("tag"), published_at=release["published_at"])
    created = _aware_time(meta.get("created_at"))
    if created and start < created <= end:
        return dict(facts, reason="新建仓库", published_at=meta["created_at"])
    for entry in discoveries:
        observed = _aware_time(entry["discovered_at"])
        if entry["route"] == "trending" and observed and start < observed <= end:
            return dict(facts, reason="近期走红", basis="日榜观测", published_at=entry["discovered_at"])
    change = meta.get("snapshot_change")
    if change and change["net"] > 0:
        baseline, observed = _aware_time(change["start"]), _aware_time(change["end"])
        # 跨过上期截点的净变化无法证明本期内增长。
        if baseline and observed and start <= baseline < observed <= end:
            return dict(facts, reason="近期走红", basis="快照净增长", published_at=change["end"])

    if discoveries:
        # 七天搜索的近期推送不能把旧项目升级成本期首发。
        if all(entry["route"] == "keyword" for entry in discoveries):
            pushed = _aware_time(meta.get("pushed_at"))
            if pushed and start < pushed <= end:
                return dict(facts, reason="近期推送", published_at=meta["pushed_at"])
        for stamp, reason in ((released, "此前发布"), (created, "此前创建")):
            if stamp and end - timedelta(hours=READING_HOURS) < stamp <= start:
                return dict(facts, reason=reason, published_at=stamp.isoformat(), is_supplement=True)
        return dict(facts, reason="仅供核实", published_at=None, pool_only=True)

    # 兼容升级前没有分路证据的旧记录。
    pushed = _aware_time(meta.get("pushed_at") or item["published_at"])
    if pushed and end - timedelta(days=ACTIVE_DAYS) < pushed <= end:
        return dict(facts, reason="近期推送", published_at=pushed.isoformat())
    if item["stars"] is not None and 0 <= item["stars"] < LOW_STARS and item["summary"]:
        return dict(facts, reason="低星探索", published_at=None)
    return None


def _event_keys(news: dict, events: dict) -> set[str]:
    """合并同一发布的别名、证据链接及产品版本，保留不同版本。"""
    keys = {normalize_url(url) for url in [news["url"], *news["evidence_urls"]]}
    event = events.get(news["url"])
    if event:
        keys.add("event:" + event.casefold())
    for url in tuple(keys):
        match = RELEASE.search(url)
        if match:
            product = match[1].split("/")[-1].casefold()
            version = match[2].casefold().removeprefix("v")
            keys.add(product + ":" + version)
            # 同一小版本的碎补丁默认合并，实质不同的变更由核实者显式分组。
            patch = re.fullmatch(r"(\d+\.\d+)\.\d+", version)
            if patch and not event:
                keys.add("patch:" + match[1].casefold() + ":" + patch[1])
    match = re.search(r"([\w.-]+)\s+v?(\d+(?:\.\d+)+)", news["title"], re.I)
    if match:
        keys.add(match[1].casefold() + ":" + match[2])
    return keys


def _verified_news_source(news: dict) -> bool:
    """只保留已核实且原文和证据链接均为安全网页地址的新闻。"""
    if news.get("source_verified") is not True or not news.get("evidence_urls"):
        return False
    for url in [news.get("url"), *news["evidence_urls"]]:
        if not isinstance(url, str) or any(char.isspace() for char in url):
            return False
        parsed = urlsplit(url)
        if (
            parsed.scheme.casefold() not in {"http", "https"}
            or not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
        ):
            return False
    return True


def _within_reading_window(
    value: str | None,
    stamp: datetime | None,
    run: ReportRun,
) -> bool:
    """校验精确时间或仅有日期的补读证据是否仍在 72 小时内。"""
    end = run.started_at if run.cutoff else run.now
    if stamp is not None:
        return end - timedelta(hours=READING_HOURS) < stamp <= end
    original_day = _date_only(value)
    today = end.astimezone(run.zone).date()
    return original_day is not None and today - timedelta(days=2) <= original_day <= today


def select_edition(engine: RecommendationEngine, run: ReportRun, status: dict,
                   project_pool: list | None = None) -> tuple[list, list]:
    """分别评分后按仓库和事件去重，返回四栏事实及应写入推荐历史的行。"""
    sections = [[] for _ in SECTIONS]
    selected = []
    stats = status.get("collection_stats", {})
    event_first = stats.get("news_policy") == NEWS_POLICY_EVENT_FIRST
    verified = {
        normalize_url(n["url"]): n for n in status.get("news", [])
        if n["category"] in {"ai", "agent"}
        and _verified_news_source(n)
        and n.get("news_kind", "unspecified") in NEWS_KIND_PRIORITY
        and not (event_first and n.get("news_kind", "unspecified") == "unspecified")
    }
    repositories = set()
    events = set()
    candidates = []
    projects = {}
    observed_ids = set()

    def eligible(row: dict) -> bool:
        """在画像打分和快照查询前跳过旧交接与无依据仓库。"""
        if row["item_type"] == "news":
            return row["normalized_url"] in verified
        facts = _project(row, run)
        if facts is None:
            return False
        if project_pool is not None and any(
            run.project_cutoff < _aware_time(entry["discovered_at"]) <= run.started_at
            for entry in facts.get("discoveries", [])
        ):
            observed_ids.add(row["id"])
        elif facts.get("pool_only"):
            return False
        projects[row["id"]] = facts
        return True

    for kind in ("github", "news"):
        for row in engine.recommend(item_type=kind, limit=None, now=run.now,
                                    record=False, candidate_filter=eligible):
            if BLOCKED.search(row["title"] + row["url"] + row["summary"] + row["source"]):
                continue
            if kind == "github":
                facts = projects[row["id"]]
                if project_pool is not None and row["id"] in observed_ids:
                    project_pool.append(facts)
                if facts.get("pool_only") or not row.get("project_relevant", True):
                    continue
                if facts.get("discoveries") and not facts["summary"]:
                    continue
                section = 2 if facts.get("is_supplement") else 0
                key = facts.get("repo_id") or facts["title"].casefold()
                candidates.append((section, row, facts, {key}))
                continue
            news = verified[row["normalized_url"]]
            # 编辑期间跨过窗口的稿件也不能冒充当天新闻。
            source_values = [news.get("published_at"), news.get("event_at") or news.get("published_at")]
            source_times = [_aware_time(value) for value in source_values]
            if any(stamp is None for stamp in source_times):
                if news["url"] not in stats.get("reading_urls", []):
                    continue
                if not all(
                    _within_reading_window(value, stamp, run)
                    for value, stamp in zip(source_values, source_times)
                ):
                    continue
                section = 2
            else:
                earliest = min(source_times)
                end = run.started_at if run.cutoff else run.now
                if max(source_times) > end:
                    continue
                since = run.cutoff or end - timedelta(hours=NEWS_WINDOW_HOURS)
                section = 1
                if earliest <= since:
                    if (news["url"] not in stats.get("reading_urls", [])
                            or earliest <= end - timedelta(hours=READING_HOURS)):
                        continue
                    section = 2
            release = RELEASE.search(news["url"])
            facts = dict(news, version=release[2] if release else None)
            candidates.append((section, row, facts, _event_keys(news, stats.get("events", {}))))

    # 各栏目内先保留各来源的首条，再用其余稿件补足。
    sources = set()
    ranked = []
    for index, row, facts, keys in candidates:
        # 只在正式新闻池实行事件优先；项目与补读原有顺序、配额不变。
        priority = NEWS_KIND_PRIORITY[facts.get("news_kind", "unspecified")] if index == 1 else 0
        origin = (index, priority, facts.get("source_name") or facts["title"].split("/")[0])
        ranked.append((index, priority, origin in sources, row, facts, keys))
        sources.add(origin)
    for index, _, _, row, facts, keys in sorted(ranked, key=lambda entry: entry[:3]):
        used = repositories if row["item_type"] == "github" else events
        if keys & used:
            used.update(keys)
            continue
        if len(sections[index]) >= QUOTA:
            continue
        used.update(keys)
        sections[index].append(facts)
        selected.append(row)
    return sections, selected


STATUS = {
    "success": "已完成", "not_run": "未运行", "empty": "查无合格条目",
    "partial": "部分完成", "failed": "采集失败", "rate_limited": "采集失败（GitHub 限流）",
    "not_configured": "未配置订阅", "network_error": "网络失败", "unavailable": "服务不可用",
    "time_unverified": "时间未核实", "page_unavailable": "原文不可用",
    "low_confidence": "证据不足", "running": "进行中",
}


def collection_state(run: ReportRun, paths, database) -> dict:
    """汇总当日采集结果，只向读者暴露失败类型。"""
    state = run.report_status(paths, database)
    state["custom_window"] = run.cutoff is not None
    day = run.now.astimezone(run.zone).date()
    for source in ("github", "rss"):
        record = database.get_run(f"{source}:{day}")
        value = record["status"] if record else "not_run"
        if record and source == "github" and value == "failed":
            if re.search(r"rate limit|限流|429", record["error"] or "", re.I):
                value = "rate_limited"
        state[source + "_status"] = value
    return state


def discovery(database, run: ReportRun) -> list:
    """从 SQLite 提取窗口内的 RSS 与 Release 线索，供 GPT Dots 打开核实。"""
    leads = {}
    for row in database.list_items(limit=-1):
        meta = row["metadata"]
        release = meta.get("latest_release")
        if release:
            title, url, when = release.get("name"), release.get("url"), release.get("published_at")
        elif meta.get("has_publication_date"):
            title, url, when = row["title"], row["url"], row["published_at"]
        else:
            continue
        stamp = _aware_time(when)
        if not url or not stamp or BLOCKED.search(str(title) + url):
            continue
        end = run.started_at if run.cutoff else run.now
        if end - timedelta(hours=READING_HOURS) < stamp <= end:
            leads[normalize_url(url)] = dict(title=title, url=url, published_at=when)
    return sorted(leads.values(), key=lambda lead: _aware_time(lead["published_at"]), reverse=True)


def _digest(facts: dict) -> str:
    """对程序生成的事实计算编辑键，原文变动后旧稿无法套用。"""
    return sha256(json.dumps(facts, sort_keys=True).encode()).hexdigest()


def write_facts(directory: Path, sections: list, leads: list | None = None,
                project_pool: list | None = None) -> Path:
    """原子保存预选或最终事实，预选文件不占用投递资格。"""
    data = {name: [dict(facts, edit_id=_digest(facts)) for facts in group]
            for name, group in zip(SECTIONS, sections)}
    target = "report.raw.json"
    if leads is not None:
        target = "candidates.json"
        data["待核实"] = leads
        if project_pool is not None:
            data["GitHub 待选池"] = project_pool
    return _save_markdown(directory, directory / target, json.dumps(data, ensure_ascii=False, indent=2))


def _read_edits(path: str | None) -> dict:
    """读取 中文编辑字段，文件不可用时由正文标明编辑失败。"""
    if not path:
        return {}
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _paragraph(facts: dict, edits: dict) -> str | None:
    """仅接受绑定原稿的中文纯文本，拒绝外链、新数字和机器标签。"""
    text = edits.get(_digest(facts))
    if not isinstance(text, str) or len(re.findall("[一-龥]", text)) < MIN_CHINESE_CHARS:
        return None
    if BLOCKED.search(text) or re.search(r"[\r\n<>\[\]]|https?://|匹配兴趣|Star 增量", text, re.I):
        return None
    evidence = " ".join(str(facts.get(key) or "") for key in
                        ("title", "summary", "version", "key_changes", "why_it_matters"))
    if re.search(r"(?i)stars?|星标|涨星|今日热度", text):
        return None
    if set(NUMBER.findall(text)) - set(NUMBER.findall(evidence)):
        return None
    return text.strip()


def _link(facts: dict) -> str:
    """把单行标题和原始链接组合为 Markdown，避免标题插入额外链接。"""
    title = re.sub(r"[\r\n\[\]<>]", " ", facts["title"])
    url = facts["url"].replace(")", "%29").replace(" ", "%20")
    return f"[{title}]({url})"


def render_edition(day, sections: list, status: dict, creator: dict, path: str | None) -> tuple[str, str]:
    """按栏目生成阅读版和编辑状态，缺稿时保留有明确提示的原文。"""
    edits = _read_edits(path)
    paragraphs = {}
    failed = False
    for group in sections[:3]:
        for facts in group:
            body = _paragraph(facts, edits)
            if body is None or body in paragraphs.values():
                failed = True
                original = re.sub(r"[\r\n<>\[\]]", " ", facts["summary"])
                body = "【中文编辑未通过，保留原稿】" + (original or "请查看原文。")
            paragraphs[_digest(facts)] = body
    lines = [f"# GPT DOTS 日报 · {day}", "", "## 今天先看", ""]
    projects, news, reading, videos = sections
    focus = news[:1] + projects[:1] + news[1:] + projects[1:] + reading
    for facts in focus[:3]:
        lead = re.split(r"[。！？]", paragraphs[_digest(facts)])[0]
        lines.append(f"- {_link(facts)} · {lead}。")
    if not focus:
        lines.append("今天没有足够证据推荐项目或新闻。")
    for index, group in enumerate(sections):
        if index == 2 and not group:
            continue
        lines.extend(["", "## " + SECTIONS[index], ""])
        if not group:
            lines.append("本期没有可展示的条目，采集情况见文末。")
        for facts in group:
            stamp = _aware_time(facts.get("published_at"))
            label = facts.get("source_name") or facts.get("reason") or facts.get("creator_name")
            info = [label]
            if index == 0:
                info.extend([facts.get("version"), facts.get("basis")])
            if stamp:
                info.append(stamp.astimezone(BEIJING).strftime("%Y-%m-%d %H:%M 北京时间"))
            elif (original_day := _date_only(facts.get("published_at"))) is not None:
                info.append(f"原始发布日期 {original_day.isoformat()}（来源未提供时分）")
            if facts.get("historical_backfill"):
                info.append("历史补采")
            lines.extend(["### " + _link(facts), "", " · ".join(filter(None, info)), ""])
            if index != 3:
                lines.extend([paragraphs[_digest(facts)], ""])
    lines.extend(["## 本期收录与采集情况", ""])
    news_label = "本期新闻" if status.get("custom_window") else "近 24 小时新闻"
    for label, group in (("项目", projects), (news_label, news)):
        gap = QUOTA - len(group)
        lines.append(f"- {label}收录 {len(group)} 条" + (f"，还缺 {gap} 条。" if gap else "。"))
    if reading:
        lines.append(f"- 近期补读 {len(reading)} 条，单独列出。")
    sources = {"GitHub": status["github_status"], "RSS": status["rss_status"],
               "YouTube": creator["status"]}
    for key, name in (("ai", "AI 搜索"), ("agent", "Agent 搜索")):
        sources[name] = status["search_status"][key]
    lines.append("- " + "，".join(name + " " + STATUS.get(value, "未完成")
                                 for name, value in sources.items()) + "。")
    if creator["status"] == "success" and not videos:
        lines.append("- YouTube 订阅窗口内没有新视频。")
    if status.get("handoff_error"):
        lines.append("- " + status["handoff_error"])
    state = "failed" if failed else "edited"
    return "\n".join(lines) + "\n", state if focus else "empty"


def save_edition(directory: Path, day, sections, updates, status, creator, edits) -> tuple[Path, dict]:
    """只保存 YouTube 订阅字段，返回成稿路径和可复核的产物摘要。"""
    for video in updates:
        if video["platform"] == "youtube" and not BLOCKED.search(video["title"] + video["url"]):
            sections[3].append({key: video.get(key) for key in
                                ("creator_name", "title", "url", "published_at", "historical_backfill")})
    raw = write_facts(directory, sections)
    markdown, state = render_edition(day, sections, status, creator, edits)
    report = _save_markdown(directory, directory / "report.zh-CN.md", markdown)
    qq_report = _save_markdown(directory, directory / "report.qq.md", markdown)
    return report, dict(raw_path=str(raw.resolve()), editorial_status=state,
                        report_sha256=sha256(report.read_bytes()).hexdigest(),
                        qq_report_path=str(qq_report.resolve()))
