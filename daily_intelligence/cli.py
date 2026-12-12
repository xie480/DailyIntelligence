"""Daily Intelligence 命令行入口和运行编排。"""

from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import asdict
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Iterable

from . import __version__
from .collectors.github import GitHubClient, GitHubCollector
from .collectors.rss import RSSCollector
from .collectors.bilibili_risk import BilibiliRiskController
from .collectors.creators import BilibiliClient, YouTubeClient
from .config import (
    DEFAULT_DATA_DIR,
    DEFAULT_TIMEZONE,
    RuntimePaths,
    close_runtime_logging,
    configure_logging,
    date_in_timezone,
    load_project_settings,
    timezone_or_default,
)
from .creator_service import (
    CreatorAccountService,
    CreatorUpdatesService,
    creator_now,
)
from .creator_urls import CreatorUrlError, parse_creator_url
from .database import Database
from .handoff import import_handoff, load_handoff
from .luna_edition import collection_state, discovery, save_edition, select_edition, write_facts
from .luna import DELIVERY_TRANSITIONS, LunaReportStore, LunaRun
from .models import Item
from .profile import InterestProfileStore
from .recommendations import RecommendationEngine
from .report import (
    DailyReportRenderer,
    QQ_DEFAULT_MAX_CHARS,
    read_qq_report,
    save_qq_report,
    save_report,
)


DEFAULT_SOURCES = {
    "github": {
        "per_page": 20,
        "include_releases": True,
        "include_readme": True,
        "readme_limit": 15,
        "queries": [
            {
                "name": "AI Agent",
                "query": "topic:agent",
                "section": "github_hot",
            },
            {
                "name": "MCP Skills",
                "query": "topic:mcp",
                "section": "github_hot",
            },
            {
                "name": "Interesting Projects",
                "query": "stars:>1000",
                "window": "30d",
                "section": "github_interesting",
            },
        ],
    },
    "rss": {
        "window_hours": 24,
        "supplement_days": 7,
        "feeds": [
            {
                "name": "OpenAI News",
                "url": "https://openai.com/news/rss.xml",
                "category": "ai",
            },
            {
                "name": "Hugging Face Blog",
                "url": "https://huggingface.co/blog/feed.xml",
                "category": "ai",
            },
            {
                "name": "GitHub Blog",
                "url": "https://github.blog/feed/",
                "category": "software",
            },
        ],
    },
}


def _add_runtime_overrides(
    parser: argparse.ArgumentParser,
) -> None:
    """让子命令也能在命令名后覆盖运行目录、源配置和时区。"""
    parser.add_argument(
        "--data-dir",
        default=argparse.SUPPRESS,
        help="覆盖运行数据目录",
    )
    parser.add_argument(
        "--source-config",
        default=argparse.SUPPRESS,
        help="覆盖采集源 JSON 配置路径",
    )
    parser.add_argument(
        "--timezone",
        default=argparse.SUPPRESS,
        help="覆盖 IANA 时区",
    )


def _add_creator_json_option(
    parser: argparse.ArgumentParser,
    default: object = argparse.SUPPRESS,
) -> None:
    """为创作者子命令增加结构化 JSON 输出开关。"""
    parser.add_argument(
        "--json",
        dest="creator_json",
        action="store_true",
        default=default,
        help="输出机器可读的 JSON 结果",
    )


def build_parser() -> argparse.ArgumentParser:
    """构造包含所有 v1 命令的参数解析器。"""
    parser = argparse.ArgumentParser(
        prog="daily_intelligence",
        description="Daily Intelligence 轻量技术情报系统",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {__version__}",
    )
    parser.add_argument(
        "--data-dir",
        default=None,
        help="运行数据目录，默认使用 E:\\\\HermesData\\\\daily-intelligence",
    )
    parser.add_argument(
        "--source-config",
        default=None,
        help="采集源 JSON 配置路径，默认读取运行目录中的 sources.json",
    )
    parser.add_argument(
        "--timezone",
        default=None,
        help="日报和运行锁使用的 IANA 时区",
    )
    subparsers = parser.add_subparsers(
        dest="command",
        required=True,
    )

    init_parser = subparsers.add_parser(
        "init-db",
        help="初始化数据库、画像和默认采集配置",
    )
    _add_runtime_overrides(init_parser)

    github_parser = subparsers.add_parser(
        "collect-github",
        help="采集 GitHub 仓库和最新 Release",
    )
    _add_runtime_overrides(github_parser)
    github_parser.add_argument(
        "--no-releases",
        action="store_true",
        help="不请求仓库最新 Release",
    )

    rss_parser = subparsers.add_parser(
        "collect-rss",
        help="采集 RSS/Atom 新闻",
    )
    _add_runtime_overrides(rss_parser)

    handoff_parser = subparsers.add_parser(
        "import-handoff",
        help="导入 Hermes Web Search 和项目分析 JSON",
    )
    _add_runtime_overrides(handoff_parser)
    handoff_parser.add_argument(
        "--file",
        required=True,
        help="Hermes 生成的结构化交接 JSON",
    )

    handoff_parser.add_argument("--luna-run-start", help="Luna 本次运行开始时间（含时区）")

    recommend_parser = subparsers.add_parser(
        "recommend",
        help="获取待推荐内容",
    )
    _add_runtime_overrides(recommend_parser)
    recommend_parser.add_argument(
        "--limit",
        type=int,
        default=15,
    )
    recommend_parser.add_argument(
        "--type",
        choices=[
            "github",
            "news",
        ],
        default=None,
    )
    recommend_parser.add_argument(
        "--no-record",
        action="store_true",
        help="不写入推荐历史",
    )
    recommend_parser.add_argument(
        "--json",
        action="store_true",
        help="以 JSON 输出",
    )

    feedback_parser = subparsers.add_parser(
        "feedback",
        help="更新用户兴趣反馈",
    )
    _add_runtime_overrides(feedback_parser)
    feedback_parser.add_argument(
        "feedback_text",
    )
    feedback_parser.add_argument(
        "--target",
        default=None,
        help="反馈所指向的项目或仓库",
    )

    query_parser = subparsers.add_parser(
        "query",
        help="记录一次用户主动查询的主题",
    )
    _add_runtime_overrides(query_parser)
    query_parser.add_argument(
        "query_topic",
        help="查询主题，例如 MCP、Agent 或软件供应链安全",
    )

    profile_parser = subparsers.add_parser(
        "profile",
        help="查看、关闭、开启或重置兴趣画像",
    )
    _add_runtime_overrides(profile_parser)
    profile_subparsers = profile_parser.add_subparsers(
        dest="profile_command",
        required=True,
    )
    show_parser = profile_subparsers.add_parser(
        "show",
    )
    _add_runtime_overrides(show_parser)
    show_parser.add_argument(
        "--json",
        action="store_true",
    )
    reset_parser = profile_subparsers.add_parser(
        "reset",
    )
    _add_runtime_overrides(reset_parser)
    enable_parser = profile_subparsers.add_parser(
        "enable",
    )
    _add_runtime_overrides(enable_parser)
    disable_parser = profile_subparsers.add_parser(
        "disable",
    )
    _add_runtime_overrides(disable_parser)

    report_parser = subparsers.add_parser(
        "report",
        help="生成并保存指定日期日报",
    )
    _add_runtime_overrides(report_parser)
    report_parser.add_argument(
        "--date",
        dest="report_date",
        default=None,
        help="YYYY-MM-DD，缺省使用当前日期",
    )
    report_parser.add_argument(
        "--limit",
        type=int,
        default=15,
    )
    report_parser.add_argument(
        "--no-record",
        action="store_true",
        help="不写入推荐历史",
    )
    report_parser.add_argument(
        "--json",
        action="store_true",
        help="输出本次生成的结构化路径结果",
    )

    report_parser.add_argument("--luna-run-start", help="Luna 本次运行开始时间（含时区）")
    report_parser.add_argument("--luna-draft", action="store_true", help="预选并导出待核实线索，不投递")
    report_parser.add_argument("--luna-edits", help="按事实摘要提交中文段落的 JSON 文件")
    report_parser.add_argument("--luna-target", help="当前 ChatGPT 私聊的稳定标识")
    delivery_parser = subparsers.add_parser("luna-delivery", help="查询或更新本地 Luna 日报投递状态")
    _add_runtime_overrides(delivery_parser)
    delivery_parser.add_argument("--date", dest="report_date", type=date.fromisoformat, required=True)
    delivery_parser.add_argument("--luna-target", required=True)
    delivery_parser.add_argument("--state", choices=DELIVERY_TRANSITIONS, help="省略时只查询")

    read_report_parser = subparsers.add_parser(
        "read-report",
        aliases=[
            "read-qq-report",
        ],
        help="读取已生成的 QQ Markdown 日报正文，不重新生成",
    )
    read_report_parser.add_argument(
        "--path",
        required=True,
        help="本次 report 命令返回的 .qq.md 路径",
    )
    read_report_parser.add_argument(
        "--max-chars",
        type=int,
        default=QQ_DEFAULT_MAX_CHARS,
        help="单条 QQ 消息最大字符数",
    )
    read_report_parser.add_argument(
        "--json",
        action="store_true",
        help="输出完整正文和消息分段 JSON",
    )

    creator_parser = subparsers.add_parser(
        "creator",
        help="管理 Bilibili UP 主和 YouTube 频道",
    )
    _add_runtime_overrides(creator_parser)
    _add_creator_json_option(
        creator_parser,
        default=False,
    )
    creator_subparsers = creator_parser.add_subparsers(
        dest="creator_command",
        required=True,
    )
    creator_add_parser = creator_subparsers.add_parser(
        "add",
        help="添加一个或多个创作者主页链接",
    )
    _add_runtime_overrides(creator_add_parser)
    _add_creator_json_option(creator_add_parser)
    creator_add_parser.add_argument(
        "urls",
        nargs="+",
    )
    creator_add_parser.add_argument(
        "--owner-key",
        default=None,
        help="Hermes 传入的真实私聊 sender ID",
    )
    creator_add_parser.add_argument(
        "--display-name",
        default=None,
    )
    creator_add_parser.add_argument(
        "--no-videos",
        action="store_true",
    )
    creator_add_parser.add_argument(
        "--no-dynamics",
        action="store_true",
    )

    creator_list_parser = creator_subparsers.add_parser(
        "list",
        help="查看当前 owner 的监控账号",
    )
    _add_runtime_overrides(creator_list_parser)
    _add_creator_json_option(creator_list_parser)
    creator_list_parser.add_argument(
        "--owner-key",
        default=None,
    )

    for command, help_text in (
        (
            "remove",
            "删除监控账号",
        ),
        (
            "pause",
            "暂停监控账号",
        ),
        (
            "resume",
            "恢复监控账号",
        ),
    ):
        command_parser = creator_subparsers.add_parser(
            command,
            help=help_text,
        )
        _add_runtime_overrides(command_parser)
        _add_creator_json_option(command_parser)
        command_parser.add_argument(
            "platform",
            choices=[
                "bilibili",
                "youtube",
            ],
        )
        command_parser.add_argument(
            "account_key",
        )
        command_parser.add_argument(
            "--owner-key",
            default=None,
        )

    creator_configure_parser = creator_subparsers.add_parser(
        "configure",
        help="修改创作者视频/动态监控类型",
    )
    _add_runtime_overrides(creator_configure_parser)
    _add_creator_json_option(creator_configure_parser)
    creator_configure_parser.add_argument(
        "platform",
        choices=[
            "bilibili",
            "youtube",
        ],
    )
    creator_configure_parser.add_argument(
        "account_key",
    )
    creator_configure_parser.add_argument(
        "--owner-key",
        default=None,
    )
    creator_configure_parser.add_argument(
        "--no-videos",
        action="store_true",
    )
    creator_configure_parser.add_argument(
        "--no-dynamics",
        action="store_true",
    )

    dry_run_parser = subparsers.add_parser(
        "dry-run",
        help="使用内置样例生成日报，不访问网络或写入运行数据",
    )
    _add_runtime_overrides(dry_run_parser)
    return parser


def main(
    argv: list[str] | None = None,
) -> int:
    """解析参数并执行一个 CLI 子命令。"""
    parser = build_parser()
    args = parser.parse_args(argv)
    luna_target = getattr(args, "luna_target", None)
    luna_start = getattr(args, "luna_run_start", None)
    if (getattr(args, "luna_draft", False) or getattr(args, "luna_edits", None)) and not luna_target:
        parser.error("Luna 编辑需要 --luna-target")
    if args.command == "luna-delivery" or luna_target is not None or luna_start is not None:
        if not args.data_dir or not args.timezone:
            parser.error("Luna 需要显式指定 --data-dir 和 --timezone")
        if args.command in {"report", "luna-delivery"} and not (luna_target or "").strip():
            parser.error("Luna 日报需要 --luna-target")
    args.data_dir = args.data_dir or str(DEFAULT_DATA_DIR)
    args.timezone = args.timezone or DEFAULT_TIMEZONE
    try:
        return _dispatch(args)
    except KeyboardInterrupt:
        print(
            "操作已取消",
            file=sys.stderr,
        )
        return 130
    except Exception as error:
        print(
            f"执行失败：{error}",
            file=sys.stderr,
        )
        return 1
    finally:
        close_runtime_logging(RuntimePaths.from_data_dir(args.data_dir))


def _dispatch(
    args: argparse.Namespace,
) -> int:
    """把解析后的命令分派到对应处理函数。"""
    handlers = {
        "init-db": _init_database,
        "collect-github": _collect_github,
        "collect-rss": _collect_rss,
        "import-handoff": _import_handoff,
        "recommend": _recommend,
        "feedback": _feedback,
        "query": _query,
        "profile": _profile,
        "report": _report,
        "luna-delivery": _luna_delivery,
        "read-report": _read_report,
        "read-qq-report": _read_report,
        "creator": _creator,
        "dry-run": _dry_run,
    }
    return handlers[args.command](args)


def _runtime(
    args: argparse.Namespace,
) -> tuple[RuntimePaths, Database, InterestProfileStore]:
    """创建已初始化的运行路径、数据库和画像存储。"""
    paths = RuntimePaths.from_data_dir(args.data_dir)
    paths.ensure()
    configure_logging(paths)
    database = Database(paths.database_path)
    database.initialize()
    for owner_key in load_project_settings().creator_admin_keys:
        database.authorize_creator_owner(owner_key)
    profile = InterestProfileStore(
        paths,
        database,
    )
    profile.load()
    return paths, database, profile


def _load_sources(
    args: argparse.Namespace,
    paths: RuntimePaths,
) -> dict[str, Any]:
    """读取运行目录或命令行指定的采集源配置。"""
    source_path = Path(
        args.source_config
        or paths.sources_path
    )
    if not source_path.is_file():
        return json.loads(
            json.dumps(
                DEFAULT_SOURCES,
                ensure_ascii=False,
            )
        )
    return json.loads(
        source_path.read_text(
            encoding="utf-8"
        )
    )


GITHUB_WINDOW_DAYS = {
    "24h": 1,
    "7d": 7,
    "30d": 30,
}


def _resolve_github_queries(
    queries: list[dict[str, Any]] | None,
    logical_date: date,
) -> list[dict[str, Any]]:
    """按逻辑日期展开 GitHub 查询的动态 pushed 时间窗口。"""
    resolved: list[dict[str, Any]] = []
    for query_config in queries or []:
        current = dict(query_config)
        window_days = current.get("window_days")
        if window_days is None:
            window = str(
                current.get("window")
                or ""
            ).casefold()
            window_days = GITHUB_WINDOW_DAYS.get(
                window,
            )
        try:
            window_days = int(window_days)
        except (
            TypeError,
            ValueError,
        ):
            window_days = 0
        query = str(
            current.get("query")
            or current.get("name")
            or "github"
        )
        if window_days > 0:
            cutoff = (
                logical_date
                - timedelta(days=window_days)
            ).isoformat()
            qualifier = f"pushed:>{cutoff}"
            query = re.sub(
                r"\bpushed:>\S+",
                qualifier,
                query,
            )
            if qualifier not in query:
                query = f"{query} {qualifier}"
            current["query"] = query
        resolved.append(current)
    return resolved


def _rss_failure_summary(
    failures: Iterable[Any],
) -> str:
    """拼接 Feed 失败来源和脱敏原因，避免写入响应正文。"""
    return "；".join(
        f"{failure.source} ({failure.reason})"
        for failure in failures
    )


def _init_database(
    args: argparse.Namespace,
) -> int:
    """初始化数据库、画像和运行配置。"""
    paths, database, profile = _runtime(args)
    try:
        if not paths.sources_path.is_file():
            paths.sources_path.write_text(
                json.dumps(
                    DEFAULT_SOURCES,
                    ensure_ascii=False,
                    indent=2,
                )
                + "\n",
                encoding="utf-8",
            )
        profile.load()
        print(f"数据库已初始化：{paths.database_path}")
        return 0
    finally:
        database.close()


def _collect_github(
    args: argparse.Namespace,
) -> int:
    """执行一次 GitHub 采集并保存 Star 快照。"""
    paths, database, _ = _runtime(args)
    current = datetime.now(
        timezone_or_default(args.timezone),
    )
    logical_date = _run_date(
        args,
        now=current,
    )
    run_key = f"github:{logical_date.isoformat()}"
    if not database.begin_run(
        "github",
        run_key,
    ):
        database.close()
        print("今日 GitHub 采集已完成或正在运行")
        return 0
    try:
        config = _load_sources(
            args,
            paths,
        ).get("github") or {}
        client = GitHubClient()
        if client.token is None:
            print(
                "未找到 GITHUB_TOKEN，使用匿名 GitHub API，配额较低。",
                file=sys.stderr,
            )
        items = GitHubCollector(client).collect(
            queries=_resolve_github_queries(
                config.get("queries"),
                logical_date,
            ),
            per_page=int(config.get("per_page") or 20),
            include_releases=not args.no_releases
            and bool(config.get("include_releases", True)),
            enrich_readme=bool(config.get("include_readme", True)),
            readme_limit=int(config.get("readme_limit") or 15),
        )
        snapshot_date = GitHubCollector.snapshot_date(
            args.timezone,
            now=current,
        )
        for item in items:
            database.upsert_item(item)
            if item.repo_full_name:
                database.save_repo_snapshot(
                    item.repo_full_name,
                    snapshot_date,
                    int(item.stars or 0),
                    int(item.forks or 0),
                )
        database.finish_run(
            run_key,
            "success",
        )
        print(f"GitHub 采集完成：{len(items)} 条")
        return 0
    except Exception as error:
        database.finish_run(
            run_key,
            "failed",
            str(error),
        )
        print(
            f"GitHub 采集失败：{error}",
            file=sys.stderr,
        )
        return 1
    finally:
        database.close()


def _collect_rss(
    args: argparse.Namespace,
) -> int:
    """执行一次 RSS/Atom 采集并保存项目。"""
    paths, database, _ = _runtime(args)
    current = datetime.now(
        timezone_or_default(args.timezone),
    )
    logical_date = _run_date(
        args,
        now=current,
    )
    run_key = f"rss:{logical_date.isoformat()}"
    if not database.begin_run(
        "rss",
        run_key,
    ):
        database.close()
        print("今日 RSS 采集已完成或正在运行")
        return 0
    try:
        config = _load_sources(
            args,
            paths,
        ).get("rss") or {}
        collection = RSSCollector().collect_with_report(
            feeds=config.get("feeds") or [],
            now=current,
            window_hours=int(config.get("window_hours") or 24),
            supplement_days=int(config.get("supplement_days") or 7),
        )
        items = collection.items
        for item in items:
            database.upsert_item(item)
        if collection.failures and not collection.successful_feeds:
            error = _rss_failure_summary(
                collection.failures,
            )
            database.finish_run(
                run_key,
                "failed",
                error,
            )
            print(
                f"RSS 采集失败：{error}",
                file=sys.stderr,
            )
            return 1
        if collection.failures:
            error = _rss_failure_summary(
                collection.failures,
            )
            database.finish_run(
                run_key,
                "partial",
                error,
            )
            print(
                "RSS 采集完成："
                f"{len(items)} 条，成功 {collection.success_count} 个 Feed，"
                f"失败 {collection.failure_count} 个 Feed",
            )
            print(
                f"RSS 失败来源：{error}",
                file=sys.stderr,
            )
            return 0
        database.finish_run(
            run_key,
            "success",
        )
        print(
            f"RSS 采集完成：{len(items)} 条，"
            f"成功 {collection.success_count} 个 Feed，失败 0 个 Feed"
        )
        return 0
    except Exception as error:
        database.finish_run(
            run_key,
            "failed",
            str(error),
        )
        print(
            f"RSS 采集失败：{error}",
            file=sys.stderr,
        )
        return 1
    finally:
        database.close()


def _import_handoff(
    args: argparse.Namespace,
) -> int:
    """导入 Hermes 搜索结果并记录独立的 Web Search 运行状态。"""
    paths, database, _ = _runtime(args)
    current = datetime.now(
        timezone_or_default(args.timezone),
    )
    logical_date = _run_date(
        args,
        now=current,
    )
    run_key = f"web-search:{logical_date.isoformat()}"
    started = False
    try:
        luna = LunaRun(args.luna_run_start, args.timezone, current) if args.luna_run_start is not None else None
        if luna is not None:
            run_key = luna.key
            luna.validate(load_handoff(args.file))
        started = database.begin_run("web_search", run_key)
        if not started:
            if luna is not None and database.get_run(run_key)["status"] != "success":
                raise ValueError("本次 Luna 交接仍在导入")
            print("Web Search 交接已完成或正在运行")
            return 0
        result = import_handoff(
            database, args.file, luna.handoff_path(paths) if luna else paths.handoff_path,
            validate_run=luna.validate if luna else None,
        )
        # 这里记录交接是否导入。各领域的搜索结果仍以 search_status 为准。
        database.finish_run(run_key, "success")
        print(
            "Web Search 交接完成："
            f"导入 {result['news_imported']} 条新闻，"
            f"更新 {result['projects_updated']} 个项目"
        )
        return 0
    except Exception as error:
        if started:
            database.finish_run(run_key, "failed", str(error))
        print(
            f"Web Search 交接失败：{error}",
            file=sys.stderr,
        )
        return 1
    finally:
        database.close()


def _recommend(
    args: argparse.Namespace,
) -> int:
    """输出推荐结果。"""
    paths, database, profile = _runtime(args)
    try:
        results = RecommendationEngine(
            database,
            profile,
        ).recommend(
            limit=args.limit,
            item_type=args.type,
            record=not args.no_record,
        )
        if args.json:
            print(
                json.dumps(
                    results,
                    ensure_ascii=False,
                    indent=2,
                )
            )
        else:
            for index, item in enumerate(
                results,
                1,
            ):
                print(
                    f"{index}. {item['title']} "
                    f"({item['recommendation_score']:.2f})"
                )
                print(
                    f"   {item['match_reason']} | {item['url']}"
                )
        return 0
    finally:
        database.close()


def _feedback(
    args: argparse.Namespace,
) -> int:
    """保存一条自然语言兴趣反馈。"""
    paths, database, profile = _runtime(args)
    try:
        result = profile.apply_feedback(
            args.feedback_text,
            target=args.target,
        )
        print(result.message)
        return 0
    finally:
        database.close()


def _query(
    args: argparse.Namespace,
) -> int:
    """记录一次主动查询主题并更新长期画像信号。"""
    _, database, profile = _runtime(args)
    try:
        result = profile.record_query(
            args.query_topic,
        )
        print(result.message)
        return 0
    finally:
        database.close()


def _profile(
    args: argparse.Namespace,
) -> int:
    """处理画像查看、开启、关闭和重置命令。"""
    _, database, profile = _runtime(args)
    try:
        if args.profile_command == "show":
            value = profile.load()
            print(
                json.dumps(
                    value,
                    ensure_ascii=False,
                    indent=2,
                )
            )
            return 0
        if args.profile_command == "reset":
            profile.reset()
            print("兴趣画像已重置")
            return 0
        enabled = args.profile_command == "enable"
        profile.set_enabled(enabled)
        print(
            "兴趣画像已开启"
            if enabled
            else "兴趣画像已关闭"
        )
        return 0
    finally:
        database.close()


def _report(
    args: argparse.Namespace,
) -> int:
    """生成日报，并按需返回本次实际生成文件的结构化路径。"""
    database: Database | None = None
    report_path: Path | None = None
    qq_report_path: Path | None = None
    luna_store: LunaReportStore | None = None
    luna_claimed = False
    json_output = bool(
        getattr(
            args,
            "json",
            False,
        )
    )
    try:
        paths, database, profile = _runtime(args)
        window_end = creator_now(
            args.timezone,
        )
        report_date = (
            date.fromisoformat(args.report_date)
            if args.report_date
            else _run_date(
                args,
                now=window_end,
            )
        )
        luna = None
        luna_target = getattr(args, "luna_target", None)
        if luna_target:
            luna_store = LunaReportStore(database, report_date, luna_target)
            existing = luna_store.result()
            if existing is not None:
                _print_report_result(existing, json_output)
                return 0
            if not args.luna_run_start:
                raise ValueError("该日期和聊天目标没有现成日报，首次生成需要 --luna-run-start")
            if report_date != _run_date(args, now=window_end):
                raise ValueError("Luna 只能首次生成当天日报")
            luna = LunaRun(args.luna_run_start, args.timezone, window_end)
            collection_status = collection_state(luna, paths, database)
            engine = RecommendationEngine(database, profile)
            directory = luna_store.report_dir(paths) / report_date.isoformat()
            sections, rendered_results = select_edition(engine, luna, collection_status)
            if args.luna_draft:
                draft = write_facts(directory, sections, discovery(database, luna))
                print(json.dumps({"ok": True, "draft_path": str(draft.resolve())}))
                return 0
            luna_claimed = luna_store.claim_generation()
            if not luna_claimed:
                existing = luna_store.result()
                if existing is None:
                    raise ValueError("日报生成资格已变化，请再次查询")
                _print_report_result(existing, json_output)
                return 0

        # Luna 不跟踪 B 站，但保留共享数据库中的订阅与历史记录。
        include_bilibili = luna_store is None
        creator_service = CreatorUpdatesService(
            database,
            timezone_name=args.timezone,
            include_bilibili=include_bilibili,
        )
        creator_result = creator_service.collect(
            window_end=window_end,
            run_key=f"report-creators:{window_end.isoformat()}",
        )
        creator_updates = creator_service.report_updates(
            creator_result,
        )
        creator_status = _creator_collection_status(
            creator_result,
            event_count=len(creator_updates),
        )
        renderer = DailyReportRenderer()
        if luna_store is not None:
            report_path, edition = save_edition(
                directory, report_date, sections, creator_updates, collection_status, creator_status, args.luna_edits,
            )
        else:
            engine = RecommendationEngine(database, profile)
            collection_status = _load_collection_status(paths)
            results = engine.recommend(limit=args.limit, record=False)
            rendered_results = renderer.select_rendered_items(results, total_limit=args.limit)
            markdown = renderer.render(
                results, report_date=report_date, total_limit=args.limit,
                collection_status=collection_status, creator_updates=creator_updates,
                creator_status=creator_status, include_bilibili=include_bilibili,
            )
            report_path = save_report(paths, markdown, report_date)
            qq_report_path = save_qq_report(
                paths,
                renderer.render_qq(
                    results,
                    report_date=report_date,
                    total_limit=args.limit,
                    collection_status=collection_status,
                    creator_updates=creator_updates,
                    creator_status=creator_status,
                ),
                report_date,
            )
        creator_service.finalize(
            creator_result,
            report_saved=True,
        )
        if not args.no_record:
            engine.record_recommendations(
                rendered_results,
                report_date=report_date,
            )
        payload = {
            "ok": True,
            "command": "report",
            "report_date": report_date.isoformat(),
            "report_path": str(report_path.resolve()),
        }
        if luna_store is not None:
            payload.update(edition)
            payload.update(
                search_status=collection_status.get("search_status", {}),
                handoff_error=collection_status.get("handoff_error"),
                creator_status=creator_status,
                github_status=collection_status["github_status"],
                rss_status=collection_status["rss_status"],
            )
            luna_store.save(payload)
            payload.update(delivery_status="ready", reused=False)
        else:
            payload["qq_report_path"] = str(qq_report_path.resolve())
        _print_report_result(payload, json_output)
        return 0
    except Exception as error:
        if luna_store is not None and luna_claimed and report_path is None:
            luna_store.release_generation()
        if json_output:
            payload: dict[str, Any] = {
                "ok": False,
                "command": "report",
                "error_code": "REPORT_GENERATION_FAILED",
                "message": str(error),
            }
            if report_path is not None:
                payload["report_path"] = str(
                    report_path.resolve()
                )
            if qq_report_path is not None:
                payload["qq_report_path"] = str(
                    qq_report_path.resolve()
                )
            print(
                json.dumps(
                    payload,
                    ensure_ascii=False,
                )
            )
            return 1
        raise
    finally:
        if database is not None:
            database.close()


def _print_report_result(payload: dict[str, Any], json_output: bool) -> None:
    """输出本次报告的实际路径，保留 Hermes 的 QQ 文件字段。"""
    if json_output:
        print(json.dumps(payload, ensure_ascii=False))
    else:
        print(f"日报已保存：{payload['report_path']}")
        if payload.get("qq_report_path"):
            print(f"QQ 阅读版已保存：{payload['qq_report_path']}")


def _luna_delivery(args: argparse.Namespace) -> int:
    """读取或更新本地投递状态，实际消息由 Luna 在私聊中发送。"""
    _, database, _ = _runtime(args)
    try:
        store = LunaReportStore(database, args.report_date, args.luna_target)
        result = store.transition(args.state) if args.state else store.result()
        if result is None:
            print(json.dumps({
                "ok": False, "error_code": "LUNA_REPORT_NOT_FOUND",
                "message": "该日报日期和聊天目标还没有生成记录",
            }, ensure_ascii=False))
            return 1
        print(json.dumps(result, ensure_ascii=False))
        return 0
    except (ValueError, OSError) as error:
        print(json.dumps({"ok": False, "message": str(error)}, ensure_ascii=False))
        return 1
    finally:
        database.close()


def _read_report(
    args: argparse.Namespace,
) -> int:
    """读取指定 QQ 日报正文并返回完整内容与发送分段。"""
    json_output = bool(
        getattr(
            args,
            "json",
            False,
        )
    )
    resolved_path = str(
        Path(
            args.path
        ).expanduser().resolve()
    )
    try:
        result = read_qq_report(
            args.path,
            max_chars=args.max_chars,
        )
    except Exception as error:
        payload = {
            "ok": False,
            "command": "read-report",
            "error_code": "REPORT_READ_FAILED",
            "path": resolved_path,
            "message": str(error),
        }
        if json_output:
            print(
                json.dumps(
                    payload,
                    ensure_ascii=False,
                )
            )
            return 1
        raise
    if json_output:
        payload = {
            "ok": True,
            "command": "read-report",
            **result,
        }
        print(
            json.dumps(
                payload,
                ensure_ascii=False,
            )
        )
        return 0
    print(
        result["content"],
        end="",
    )
    return 0


def _creator_collection_status(
    result: Any,
    event_count: int,
) -> dict[str, Any]:
    """把创作者采集结果转换为日报渲染所需的安全状态字典。"""
    return {
        "status": result.status,
        "event_count": event_count,
        "window_end": result.window_end.isoformat(),
        "failures": [
            {
                "platform": outcome.platform,
                "content_type": outcome.content_type,
                "account_key": outcome.account_key,
                "status": outcome.status,
                "last_success_end": outcome.last_success_end,
                "error": outcome.error or "采集失败",
            }
            for outcome in result.failures
        ],
    }


def _creator(
    args: argparse.Namespace,
) -> int:
    """处理创作者账号的添加、查询、暂停、恢复和删除命令。"""
    _, database, _ = _runtime(args)
    creator_json = bool(
        getattr(
            args,
            "creator_json",
            False,
        )
    )
    command = args.creator_command
    try:
        owner_key = _resolve_creator_owner_key(
            args,
        )
        service = CreatorAccountService(
            database,
        )
        if command == "add":
            results = _add_creator_accounts(
                service,
                args,
                owner_key,
            )
            if creator_json:
                payload: dict[str, Any] = {
                    "ok": True,
                    "action": "add_creator",
                    "creators": results,
                }
                if len(results) == 1:
                    payload["creator"] = results[0]
                print(
                    json.dumps(
                        payload,
                        ensure_ascii=False,
                        indent=2,
                    )
                )
                return 0
            print(
                json.dumps(
                    results,
                    ensure_ascii=False,
                    indent=2,
                )
            )
            return 0
        if command == "list":
            accounts = service.list_accounts(owner_key)
            if creator_json:
                print(
                    json.dumps(
                        {
                            "ok": True,
                            "action": "list_creators",
                            "creators": accounts,
                        },
                        ensure_ascii=False,
                        indent=2,
                    )
                )
                return 0
            print(
                json.dumps(
                    accounts,
                    ensure_ascii=False,
                    indent=2,
                )
            )
            return 0
        if command == "remove":
            service.remove_account(
                args.platform,
                args.account_key,
                owner_key,
            )
            if creator_json:
                print(
                    json.dumps(
                        {
                            "ok": True,
                            "action": "remove_creator",
                            "removed": {
                                "platform": args.platform,
                                "account_key": args.account_key,
                            },
                        },
                        ensure_ascii=False,
                        indent=2,
                    )
                )
                return 0
            print("创作者账号已删除")
            return 0
        if command == "pause":
            service.pause_account(
                args.platform,
                args.account_key,
                owner_key,
            )
            if creator_json:
                print(
                    json.dumps(
                        {
                            "ok": True,
                            "action": "pause_creator",
                            "creator": _read_creator_account_state(
                                database,
                                args.platform,
                                args.account_key,
                            ),
                        },
                        ensure_ascii=False,
                        indent=2,
                    )
                )
                return 0
            print("创作者账号已暂停")
            return 0
        if command == "resume":
            service.resume_account(
                args.platform,
                args.account_key,
                owner_key,
            )
            if creator_json:
                print(
                    json.dumps(
                        {
                            "ok": True,
                            "action": "resume_creator",
                            "creator": _read_creator_account_state(
                                database,
                                args.platform,
                                args.account_key,
                            ),
                        },
                        ensure_ascii=False,
                        indent=2,
                    )
                )
                return 0
            print("创作者账号已恢复")
            return 0
        if command == "configure":
            service.configure_account(
                args.platform,
                args.account_key,
                owner_key,
                monitor_videos=not args.no_videos,
                monitor_dynamics=(
                    False
                    if args.platform == "youtube"
                    else not args.no_dynamics
                ),
            )
            if creator_json:
                print(
                    json.dumps(
                        {
                            "ok": True,
                            "action": "update_creator_monitoring",
                            "creator": _read_creator_account_state(
                                database,
                                args.platform,
                                args.account_key,
                            ),
                        },
                        ensure_ascii=False,
                        indent=2,
                    )
                )
                return 0
            print("创作者监控类型已更新")
            return 0
        raise ValueError(
            f"不支持的创作者命令: {command}"
        )
    except Exception as error:
        if creator_json:
            print(
                json.dumps(
                    _creator_error_payload(
                        command,
                        error,
                    ),
                    ensure_ascii=False,
                    indent=2,
                )
            )
            return 1
        raise
    finally:
        database.close()


def _read_creator_account_state(
    database: Database,
    platform: str,
    account_key: str,
) -> dict[str, Any]:
    """读取状态变更后的账号，确保 CLI 返回真实持久化结果。"""
    account = database.get_creator_account(
        platform,
        account_key,
    )
    if account is None:
        raise RuntimeError("创作者账号更新后无法读取")
    return account


def _creator_action_name(
    command: str,
) -> str:
    """把 CLI 子命令映射为稳定的 Backend action 名称。"""
    return {
        "add": "add_creator",
        "list": "list_creators",
        "remove": "remove_creator",
        "pause": "pause_creator",
        "resume": "resume_creator",
        "configure": "update_creator_monitoring",
    }.get(
        command,
        "creator_management",
    )


def _creator_error_code(
    error: Exception,
) -> str:
    """把服务层异常转换为 Skill 可判断的稳定错误码。"""
    if isinstance(error, PermissionError):
        return "CREATOR_UNAUTHORIZED"
    if isinstance(error, CreatorUrlError):
        return "INVALID_CREATOR_URL"
    message = str(error)
    if "已经存在" in message or "UNIQUE" in message.upper():
        return "CREATOR_ALREADY_EXISTS"
    if "不存在" in message:
        return "CREATOR_NOT_FOUND"
    if "只支持" in message or "监控类型" in message:
        return "CREATOR_UNSUPPORTED_MONITORING"
    if isinstance(error, ValueError):
        return "CREATOR_INVALID_REQUEST"
    return "CREATOR_BACKEND_ERROR"


def _creator_error_payload(
    command: str,
    error: Exception,
) -> dict[str, Any]:
    """构造不宣称成功的创作者管理失败响应。"""
    return {
        "ok": False,
        "action": _creator_action_name(command),
        "error_code": _creator_error_code(error),
        "message": str(error),
    }


def _add_creator_accounts(
    service: CreatorAccountService,
    args: argparse.Namespace,
    owner_key: str,
) -> list[dict[str, Any]]:
    """解析多个主页链接并尽量在添加时补齐平台显示名称。"""
    settings = load_project_settings()
    bilibili_client = BilibiliClient(
        cookie=settings.bilibili_cookie,
        risk_controller=BilibiliRiskController(database=service.database),
    )
    youtube_client = YouTubeClient()
    results: list[dict[str, Any]] = []
    for url in args.urls:
        parsed = parse_creator_url(url)
        resolved_key: str | None = None
        resolved_name: str | None = None
        if parsed.requires_resolution:
            resolved_key, resolved_name = youtube_client.resolve_channel(
                url,
            )
        elif parsed.platform == "youtube" and not args.display_name:
            try:
                resolved_key, resolved_name = youtube_client.resolve_channel(
                    url,
                )
                if resolved_key != parsed.account_key:
                    raise ValueError(
                        "YouTube 频道页解析出的 Channel ID 与链接不一致"
                    )
            except ValueError:
                raise
            except Exception:
                resolved_key = None
                resolved_name = None
        elif parsed.platform == "bilibili" and not args.display_name:
            try:
                resolved_name = bilibili_client.resolve_account_name(
                    parsed.account_key,
                )
            except Exception:
                resolved_name = None
        results.append(
            service.add_account(
                url,
                owner_key=owner_key,
                display_name=args.display_name,
                monitor_videos=not args.no_videos,
                monitor_dynamics=(
                    False
                    if parsed.platform == "youtube"
                    else not args.no_dynamics
                ),
                resolved_account_key=resolved_key,
                resolved_display_name=resolved_name,
            )
        )
    return results


def _resolve_creator_owner_key(
    args: argparse.Namespace,
) -> str:
    """读取命令参数或本地环境中的稳定 owner 标识。"""
    owner_key = str(
        getattr(args, "owner_key", None)
        or load_project_settings().variables.get(
            "CREATOR_OWNER_KEY",
            "",
        )
    ).strip()
    if not owner_key:
        raise ValueError(
            "创作者管理需要 --owner-key，或配置 CREATOR_OWNER_KEY；"
            "首次私聊会把该 sender ID 登记为 owner"
        )
    return owner_key


def _dry_run(
    args: argparse.Namespace,
) -> int:
    """使用固定样例验证日报渲染，不创建运行数据。"""
    renderer = DailyReportRenderer()
    sample_items = [
        asdict(
            Item(
                item_type="github",
                title="example/agent-tool",
                url="https://github.com/example/agent-tool",
                source="Dry Run",
                summary="用于演示的 Agent 工具。",
                category="AI Agent",
                metadata={
                    "section": "github_hot",
                },
            )
        ),
        asdict(
            Item(
                item_type="news",
                title="Example Agent News",
                url="https://example.com/agent-news",
                source="Dry Run",
                summary="用于演示的 Agent 新闻。",
                category="agent",
            )
        ),
    ]
    report = renderer.render(
        sample_items,
        report_date=_run_date(args),
    )
    qq_report = renderer.render_qq(
        sample_items,
        report_date=_run_date(args),
    )
    print(
        report
        + "\n--- QQ Markdown 预览 ---\n"
        + qq_report
    )
    return 0


def _run_date(
    args: argparse.Namespace,
    now: datetime | None = None,
) -> date:
    """根据命令行时区计算采集运行日期。"""
    return date_in_timezone(
        args.timezone,
        now,
    )


def _load_collection_status(
    paths: RuntimePaths,
) -> dict[str, Any]:
    """读取已验证的 Hermes 交接状态，损坏时保留明确错误标记。"""
    if not paths.handoff_path.is_file():
        return {}
    try:
        return load_handoff(
            paths.handoff_path,
        )
    except Exception as error:
        return {
            "handoff_error": type(error).__name__,
        }


if __name__ == "__main__":
    raise SystemExit(main())

