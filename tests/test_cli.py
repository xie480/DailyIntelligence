"""Python CLI 参数和核心命令测试。"""

from __future__ import annotations

import io
import json
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import date, datetime, timezone
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from daily_intelligence.cli import (
    DEFAULT_SOURCES,
    _resolve_github_queries,
    _run_date,
    build_parser,
    main,
)
from daily_intelligence.config import RuntimePaths
from daily_intelligence.database import Database
from daily_intelligence.handoff import write_handoff
from daily_intelligence.models import Item
from tests.test_support import temporary_directory


class CLITestCase(unittest.TestCase):
    """验证 CLI 能在指定运行目录下完成基本操作。"""

    def setUp(self) -> None:
        """创建隔离 CLI 运行目录。"""
        self.runtime_tempdir = temporary_directory(
            prefix="daily-intelligence-cli-",
        )
        self.addCleanup(
            self.runtime_tempdir.cleanup,
        )
        self.runtime_dir = Path(
            self.runtime_tempdir.name
        )

    def tearDown(self) -> None:
        """保留清理钩子，目录由 TemporaryDirectory 自动删除。"""

    def _report_path(
        self,
        report_date: str,
        target: str = "hermes:default",
    ) -> Path:
        """按日期和稳定目标计算共享日报的阅读版路径。"""
        target_hash = sha256(target.encode("utf-8")).hexdigest()
        return (
            self.runtime_dir
            / "reports"
            / "gpt-dots"
            / target_hash
            / report_date
            / "report.zh-CN.md"
        )

    def _run_creator_json(
        self,
        owner_key: str,
        command_args: list[str],
    ) -> tuple[int, dict[str, object], str]:
        """执行创作者 JSON 命令并返回退出码、响应和标准错误。"""
        output = io.StringIO()
        error_output = io.StringIO()
        common = [
            "--data-dir",
            str(self.runtime_dir),
            "creator",
        ]
        with redirect_stdout(output), redirect_stderr(error_output):
            exit_code = main(
                common
                + command_args
                + [
                    "--owner-key",
                    owner_key,
                ]
            )
        payload = json.loads(output.getvalue())
        return exit_code, payload, error_output.getvalue()

    def test_parser_accepts_global_data_directory_and_timezone(self) -> None:
        """全局参数应在子命令前指定运行目录和时区。"""
        parser = build_parser()

        args = parser.parse_args(
            [
                "--data-dir",
                str(self.runtime_dir),
                "--timezone",
                "UTC",
                "init-db",
            ]
        )

        self.assertEqual(
            args.data_dir,
            str(self.runtime_dir),
        )
        self.assertEqual(args.timezone, "UTC")
        self.assertEqual(args.command, "init-db")

    def test_parser_accepts_data_directory_after_subcommand(self) -> None:
        """每个顶层命令也应支持在子命令后指定运行目录。"""
        parser = build_parser()

        args = parser.parse_args(
            [
                "init-db",
                "--data-dir",
                str(self.runtime_dir),
            ]
        )

        self.assertEqual(
            args.data_dir,
            str(self.runtime_dir),
        )

    def test_creator_cli_adds_and_lists_authorized_account(self) -> None:
        """CLI 应使用 owner 白名单完成账号添加和查询。"""
        common = [
            "--data-dir",
            str(self.runtime_dir),
        ]
        with patch.dict(
            "os.environ",
            {
                "CREATOR_ADMIN_KEYS": "qq:owner",
            },
            clear=False,
        ):
            self.assertEqual(
                main(
                    common
                    + [
                        "creator",
                        "add",
                        "--owner-key",
                        "qq:owner",
                        "--display-name",
                        "测试 UP 主",
                        "https://www.youtube.com/channel/UCabcdefghijklmnopqrstuv",
                    ]
                ),
                0,
            )
            output = io.StringIO()
            with redirect_stdout(output):
                self.assertEqual(
                    main(
                        common
                        + [
                            "creator",
                            "list",
                            "--owner-key",
                            "qq:owner",
                        ]
                    ),
                    0,
                )
            self.assertIn("UCabcdefghijklmnopqrstuv", output.getvalue())

    def test_creator_cli_bootstraps_first_sender_without_environment_keys(self) -> None:
        """首次私聊 sender 可在没有授权环境变量时直接登记账号。"""
        common = [
            "--data-dir",
            str(self.runtime_dir),
        ]
        with patch.dict(
            "os.environ",
            {
                "CREATOR_ADMIN_KEYS": "",
                "CREATOR_OWNER_KEY": "",
            },
            clear=False,
        ):
            self.assertEqual(
                main(
                    common
                    + [
                        "creator",
                        "add",
                        "--owner-key",
                        "qq:first-sender",
                        "--display-name",
                        "首个私聊用户",
                        "https://www.youtube.com/channel/UCzzzzzzzzzzzzzzzzzzzzzz",
                    ]
                ),
                0,
            )
            database = Database(
                self.runtime_dir
                / "database"
                / "intelligence.db"
            )
            database.initialize()
            self.addCleanup(database.close)
            self.assertTrue(
                database.is_creator_owner_authorized("qq:first-sender")
            )

    def test_creator_json_contract_returns_add_and_list_results(self) -> None:
        """创作者 JSON 接口应返回带 action 和实际账号的结构化结果。"""
        add_code, add_payload, _ = self._run_creator_json(
            "qq:owner",
            [
                "--json",
                "add",
                "--display-name",
                "测试 UP 主",
                "https://www.youtube.com/channel/UCabcdefghijklmnopqrstuv",
            ],
        )

        self.assertEqual(add_code, 0)
        self.assertTrue(add_payload["ok"])
        self.assertEqual(add_payload["action"], "add_creator")
        self.assertEqual(
            add_payload["creator"]["account_key"],
            "UCabcdefghijklmnopqrstuv",
        )
        list_code, list_payload, _ = self._run_creator_json(
            "qq:owner",
            [
                "list",
                "--json",
            ],
        )

        self.assertEqual(list_code, 0)
        self.assertTrue(list_payload["ok"])
        self.assertEqual(list_payload["action"], "list_creators")
        self.assertEqual(
            list_payload["creators"][0]["profile_url"],
            "https://www.youtube.com/channel/UCabcdefghijklmnopqrstuv",
        )

    def test_creator_json_mutations_return_actual_account_state(self) -> None:
        """删除、暂停、恢复和监控配置应返回 Backend 的实际状态。"""
        add_code, _, _ = self._run_creator_json(
            "qq:owner",
            [
                "--json",
                "add",
                "--display-name",
                "测试 UP 主",
                "https://www.youtube.com/channel/UCabcdefghijklmnopqrstuv",
            ],
        )
        self.assertEqual(add_code, 0)

        pause_code, pause_payload, _ = self._run_creator_json(
            "qq:owner",
            [
                "pause",
                "--json",
                "youtube",
                "UCabcdefghijklmnopqrstuv",
            ],
        )
        self.assertEqual(pause_code, 0)
        self.assertEqual(pause_payload["action"], "pause_creator")
        self.assertEqual(
            pause_payload["creator"]["status"],
            "paused",
        )

        resume_code, resume_payload, _ = self._run_creator_json(
            "qq:owner",
            [
                "resume",
                "--json",
                "youtube",
                "UCabcdefghijklmnopqrstuv",
            ],
        )
        self.assertEqual(resume_code, 0)
        self.assertEqual(resume_payload["action"], "resume_creator")
        self.assertEqual(
            resume_payload["creator"]["status"],
            "active",
        )

        configure_code, configure_payload, _ = self._run_creator_json(
            "qq:owner",
            [
                "configure",
                "--json",
                "youtube",
                "UCabcdefghijklmnopqrstuv",
                "--no-videos",
            ],
        )
        self.assertEqual(configure_code, 0)
        self.assertEqual(
            configure_payload["action"],
            "update_creator_monitoring",
        )
        self.assertFalse(configure_payload["creator"]["monitor_videos"])

        remove_code, remove_payload, _ = self._run_creator_json(
            "qq:owner",
            [
                "remove",
                "--json",
                "youtube",
                "UCabcdefghijklmnopqrstuv",
            ],
        )
        self.assertEqual(remove_code, 0)
        self.assertEqual(remove_payload["action"], "remove_creator")
        self.assertEqual(
            remove_payload["removed"]["account_key"],
            "UCabcdefghijklmnopqrstuv",
        )

    def test_creator_json_reports_duplicate_without_success(self) -> None:
        """重复账号应返回非零退出码和稳定错误码。"""
        command = [
            "--json",
            "add",
            "--display-name",
            "测试 UP 主",
            "https://www.youtube.com/channel/UCabcdefghijklmnopqrstuv",
        ]
        first_code, _, _ = self._run_creator_json(
            "qq:owner",
            command,
        )
        self.assertEqual(first_code, 0)

        second_code, second_payload, _ = self._run_creator_json(
            "qq:owner",
            command,
        )
        self.assertEqual(second_code, 1)
        self.assertFalse(second_payload["ok"])
        self.assertEqual(
            second_payload["error_code"],
            "CREATOR_ALREADY_EXISTS",
        )

    def test_creator_json_rejects_unauthorized_owner(self) -> None:
        """未授权 owner 不得通过 JSON 接口修改或读取账号。"""
        add_code, _, _ = self._run_creator_json(
            "qq:owner",
            [
                "--json",
                "add",
                "--display-name",
                "测试 UP 主",
                "https://www.youtube.com/channel/UCabcdefghijklmnopqrstuv",
            ],
        )
        self.assertEqual(add_code, 0)

        list_code, payload, _ = self._run_creator_json(
            "qq:other",
            [
                "list",
                "--json",
            ],
        )
        self.assertEqual(list_code, 1)
        self.assertFalse(payload["ok"])
        self.assertEqual(
            payload["error_code"],
            "CREATOR_UNAUTHORIZED",
        )

    def test_creator_json_does_not_report_backend_failure_as_success(self) -> None:
        """Backend 抛错时 JSON 接口必须返回失败而不能伪报添加成功。"""
        with patch(
            "daily_intelligence.cli.CreatorAccountService.add_account",
            side_effect=RuntimeError("backend unavailable"),
        ):
            exit_code, payload, _ = self._run_creator_json(
                "qq:owner",
                [
                    "--json",
                    "add",
                    "--display-name",
                    "测试 UP 主",
                    "https://www.youtube.com/channel/UCabcdefghijklmnopqrstuv",
                ],
            )

        self.assertEqual(exit_code, 1)
        self.assertFalse(payload["ok"])
        self.assertEqual(
            payload["error_code"],
            "CREATOR_BACKEND_ERROR",
        )

    def test_report_integrates_creator_updates_before_advancing_result(self) -> None:
        """日报入口应把创作者章节写入两份报告并完成最终化。"""
        captured: dict[str, object] = {}

        class FakeCreatorService:
            """替代外部平台采集的日报集成桩。"""

            def __init__(self, database: object, timezone_name: str) -> None:
                """记录日报使用的业务时区。"""
                captured["timezone"] = timezone_name

            def collect(self, window_end: datetime, run_key: str) -> object:
                """返回一个成功且带固定截止时间的结果。"""
                captured["window_end"] = window_end
                captured["run_key"] = run_key
                return SimpleNamespace(
                    status="success",
                    window_end=window_end,
                    failures=[],
                )

            def report_updates(self, result: object) -> list[dict[str, object]]:
                """返回一条可渲染 YouTube 更新。"""
                return [
                    {
                        "platform": "youtube",
                        "content_type": "video",
                        "creator_name": "Example Channel",
                        "title": "Daily Video",
                        "url": "https://www.youtube.com/watch?v=daily",
                        "published_at": "2026-11-22T08:00:00+00:00",
                        "metadata": {},
                    }
                ]

            def finalize(self, result: object, report_saved: bool) -> None:
                """记录报告保存后的最终化动作。"""
                captured["finalized"] = report_saved

        output = io.StringIO()
        with patch(
            "daily_intelligence.cli.CreatorUpdatesService",
            FakeCreatorService,
        ), redirect_stdout(output):
            exit_code = main(
                [
                    "--data-dir",
                    str(self.runtime_dir),
                    "report",
                    "--date",
                    "2026-11-22",
                    "--no-record",
                    "--json",
                ]
            )

        self.assertEqual(exit_code, 0)
        payload = json.loads(output.getvalue())
        report = Path(payload["report_path"]).read_text(encoding="utf-8")
        qq_report = Path(payload["qq_report_path"]).read_text(encoding="utf-8")
        self.assertIn("Example Channel", report)
        self.assertIn("Example Channel", qq_report)
        self.assertEqual(captured["timezone"], "Asia/Shanghai")
        self.assertTrue(captured["finalized"])

    def test_report_json_returns_actual_report_and_qq_report_paths(self) -> None:
        """日报 JSON 结果应返回本次实际生成的两份文件路径。"""
        output = io.StringIO()
        with redirect_stdout(output):
            exit_code = main(
                [
                    "--data-dir",
                    str(self.runtime_dir),
                    "report",
                    "--date",
                    "2026-11-22",
                    "--no-record",
                    "--json",
                ]
            )

        payload = json.loads(output.getvalue())
        self.assertEqual(
            exit_code,
            0,
        )
        self.assertTrue(payload["ok"])
        self.assertEqual(
            payload["report_date"],
            "2026-11-22",
        )
        report_path = Path(payload["report_path"])
        qq_report_path = Path(payload["qq_report_path"])
        self.assertTrue(report_path.is_file())
        self.assertTrue(qq_report_path.is_file())
        self.assertTrue(
            qq_report_path.name.endswith(".qq.md")
        )
        self.assertNotIn(
            "日报已保存",
            output.getvalue(),
        )

    def test_report_path_can_feed_read_command_without_running_generation_again(self) -> None:
        """读取本次返回路径时不得再次创建采集或日报生成服务。"""
        generation_output = io.StringIO()
        with redirect_stdout(generation_output):
            self.assertEqual(
                main(
                    [
                        "--data-dir",
                        str(self.runtime_dir),
                        "report",
                        "--date",
                        "2026-11-22",
                        "--no-record",
                        "--json",
                    ]
                ),
                0,
            )
        generation_payload = json.loads(
            generation_output.getvalue()
        )
        read_output = io.StringIO()
        with patch(
            "daily_intelligence.cli.CreatorUpdatesService",
            side_effect=AssertionError(
                "read-report 不应重新生成日报"
            ),
        ):
            with redirect_stdout(read_output):
                read_exit_code = main(
                    [
                        "read-report",
                        "--path",
                        generation_payload["qq_report_path"],
                        "--json",
                    ]
                )

        read_payload = json.loads(
            read_output.getvalue()
        )
        self.assertEqual(
            read_exit_code,
            0,
        )
        self.assertTrue(read_payload["ok"])
        self.assertEqual(
            read_payload["path"],
            generation_payload["qq_report_path"],
        )

    def test_read_report_json_reads_the_returned_path_without_regeneration(self) -> None:
        """正文读取命令应读取指定 QQ 路径并返回完整消息序列。"""
        report_path = self.runtime_dir / "2026-11-22.qq.md"
        content = (
            "# 每日技术情报 - 2026-11-22\n\n"
            "## YouTube\n\n"
            "保留中文、Markdown、partial 和原始链接。\n"
            "[原文](https://example.com/source)\n"
        )
        report_path.write_text(
            content,
            encoding="utf-8",
        )
        output = io.StringIO()
        with redirect_stdout(output):
            exit_code = main(
                [
                    "read-report",
                    "--path",
                    str(report_path),
                    "--max-chars",
                    "350",
                    "--json",
                ]
            )

        payload = json.loads(output.getvalue())
        self.assertEqual(
            exit_code,
            0,
        )
        self.assertTrue(payload["ok"])
        self.assertEqual(
            payload["content"],
            content,
        )
        self.assertEqual(
            payload["message_count"],
            len(payload["messages"]),
        )
        self.assertIn(
            "https://example.com/source",
            payload["messages"][0],
        )

    def test_read_report_json_reports_missing_or_empty_file(self) -> None:
        """正文读取失败时应返回明确失败结果而不是伪造日报内容。"""
        output = io.StringIO()
        with redirect_stdout(output):
            exit_code = main(
                [
                    "read-report",
                    "--path",
                    str(self.runtime_dir / "missing.qq.md"),
                    "--json",
                ]
            )

        payload = json.loads(output.getvalue())
        self.assertEqual(
            exit_code,
            1,
        )
        self.assertFalse(payload["ok"])
        self.assertEqual(
            payload["error_code"],
            "REPORT_READ_FAILED",
        )
        self.assertIn(
            "missing.qq.md",
            payload["path"],
        )

        empty_path = self.runtime_dir / "empty.qq.md"
        empty_path.write_text(
            "\n",
            encoding="utf-8",
        )
        empty_output = io.StringIO()
        with redirect_stdout(empty_output):
            empty_exit_code = main(
                [
                    "read-report",
                    "--path",
                    str(empty_path),
                    "--json",
                ]
            )

        empty_payload = json.loads(
            empty_output.getvalue()
        )
        self.assertEqual(
            empty_exit_code,
            1,
        )
        self.assertFalse(empty_payload["ok"])
        self.assertIn(
            "日报正文为空",
            empty_payload["message"],
        )

    def test_report_json_generation_failure_does_not_claim_delivery(self) -> None:
        """日报保存失败时应返回失败 JSON，不尝试读取或宣称已发送。"""
        output = io.StringIO()
        with patch(
            "daily_intelligence.cli.save_edition",
            side_effect=OSError("disk full"),
        ):
            with redirect_stdout(output):
                exit_code = main(
                    [
                        "--data-dir",
                        str(self.runtime_dir),
                        "report",
                        "--date",
                        "2026-11-22",
                        "--json",
                    ]
                )

        payload = json.loads(output.getvalue())
        self.assertEqual(
            exit_code,
            1,
        )
        self.assertFalse(payload["ok"])
        self.assertEqual(
            payload["error_code"],
            "REPORT_GENERATION_FAILED",
        )
        self.assertNotIn(
            "qq_report_path",
            payload,
        )
        self.assertNotIn(
            "日报已发送",
            output.getvalue(),
        )

    def test_init_feedback_profile_and_report_commands(self) -> None:
        """初始化、反馈、查看画像和指定日期日报应可连续执行。"""
        common = [
            "--data-dir",
            str(self.runtime_dir),
        ]

        self.assertEqual(
            main(
                common
                + [
                    "init-db",
                ]
            ),
            0,
        )
        self.assertTrue(
            (
                self.runtime_dir
                / "logs"
                / "daily-intelligence.log"
            ).is_file()
        )
        self.assertEqual(
            main(
                common
                + [
                    "feedback",
                    "多关注 MCP",
                ]
            ),
            0,
        )
        output = io.StringIO()
        with redirect_stdout(output):
            result = main(
                common
                + [
                    "profile",
                    "show",
                    "--json",
                ]
            )
        self.assertEqual(result, 0)
        profile = json.loads(output.getvalue())
        self.assertGreaterEqual(
            profile["interests"]["MCP"],
            90,
        )
        self.assertEqual(
            main(
                common
                + [
                    "report",
                    "--date",
                    "2026-11-21",
                    "--no-record",
                ]
            ),
            0,
        )
        self.assertTrue(
            self._report_path("2026-11-21").is_file()
        )

    def test_query_command_records_only_structured_topic_signal(self) -> None:
        """主动查询命令应只记录主题信号，不保存聊天原文。"""
        common = [
            "--data-dir",
            str(self.runtime_dir),
        ]
        self.assertEqual(
            main(
                common
                + [
                    "init-db",
                ]
            ),
            0,
        )
        self.assertEqual(
            main(
                common
                + [
                    "query",
                    "MCP",
                ]
            ),
            0,
        )
        paths = RuntimePaths.from_data_dir(self.runtime_dir)
        database = Database(paths.database_path)
        database.initialize()
        records = database.list_feedback(
            action="query",
            limit=10,
        )
        database.close()
        self.assertEqual(
            len(records),
            1,
        )
        self.assertEqual(
            records[0]["note"],
            "MCP",
        )

    def test_dry_run_does_not_need_network(self) -> None:
        """dry-run 应使用内置样例并输出可读日报。"""
        output = io.StringIO()
        with redirect_stdout(output):
            result = main(
                [
                    "--data-dir",
                    str(self.runtime_dir),
                    "dry-run",
                ]
            )

        self.assertEqual(result, 0)
        self.assertIn(
            "Daily Intelligence 日报",
            output.getvalue(),
        )
        self.assertFalse(
            (
                self.runtime_dir
                / "database"
                / "intelligence.db"
            ).exists()
        )

    def test_default_sources_match_example_config(self) -> None:
        """CLI 默认采集源应与示例配置保持一致。"""
        example_path = (
            Path(__file__).resolve().parents[1]
            / "config"
            / "sources.example.json"
        )
        example = json.loads(
            example_path.read_text(
                encoding="utf-8"
            )
        )

        self.assertEqual(
            DEFAULT_SOURCES,
            example,
        )

    def test_import_handoff_command_persists_status_and_news(self) -> None:
        """import-handoff 应保存结构化搜索状态并写入新闻。"""
        source_path = self.runtime_dir / "source-handoff.json"
        write_handoff(
            source_path,
            {
                "schema_version": "1.0",
                "generated_at": "2026-11-22T09:30:00+08:00",
                "timezone": "Asia/Shanghai",
                "search_status": {
                    "ai": "success",
                    "agent": "empty",
                    "software": "unavailable",
                },
                "search_queries": {
                    "ai": ["model release"],
                    "agent": ["agent framework"],
                    "software": ["developer tools"],
                },
                "news": [
                    {
                        "title": "Search result",
                        "category": "ai",
                        "source_name": "Official",
                        "published_at": "2026-11-22T08:00:00+08:00",
                        "url": "https://example.com/search-result",
                        "summary": "Verified result.",
                        "key_changes": ["A change"],
                        "importance": 80,
                        "why_it_matters": "Useful context.",
                        "source_verified": True,
                        "evidence_urls": [
                            "https://example.com/search-result"
                        ],
                    }
                ],
            },
        )

        result = main(
            [
                "--data-dir",
                str(self.runtime_dir),
                "import-handoff",
                "--file",
                str(source_path),
            ]
        )

        self.assertEqual(result, 0)
        paths = RuntimePaths.from_data_dir(self.runtime_dir)
        self.assertTrue(paths.handoff_path.is_file())
        database = Database(paths.database_path)
        database.initialize()
        self.assertEqual(database.count_items(), 1)
        self.assertEqual(
            database.list_items(item_type="news", limit=5)[0]["metadata"][
                "search_status"
            ],
            "success",
        )
        run = database.connection.execute(
            "SELECT status FROM runs WHERE run_type = 'web_search'"
        ).fetchone()
        self.assertEqual(run["status"], "success")
        database.close()

    def test_run_date_uses_requested_timezone_at_midnight_boundary(self) -> None:
        """CLI 逻辑日期应由同一个显式时区计算。"""
        args = type(
            "Args",
            (),
            {
                "timezone": "Asia/Shanghai",
            },
        )()

        self.assertEqual(
            _run_date(
                args,
                now=datetime(
                    2026,
                    11,
                    22,
                    15,
                    59,
                    tzinfo=timezone.utc,
                ),
            ),
            date(
                2026,
                11,
                22,
            ),
        )
        self.assertEqual(
            _run_date(
                args,
                now=datetime(
                    2026,
                    11,
                    22,
                    16,
                    tzinfo=timezone.utc,
                ),
            ),
            date(
                2026,
                11,
                23,
            ),
        )

    def test_github_queries_use_dynamic_windows(self) -> None:
        """GitHub 查询应按逻辑日期展开 24 小时、7 天和 30 天窗口。"""
        resolved = _resolve_github_queries(
            [
                {
                    "name": "Recent",
                    "query": "stars:>1000",
                    "window": "7d",
                },
                {
                    "name": "Today",
                    "query": "topic:agent pushed:>2020-01-01",
                    "window": "24h",
                },
                {
                    "name": "Month",
                    "query": "topic:mcp",
                    "window_days": 30,
                },
            ],
            date(
                2026,
                11,
                22,
            ),
        )

        self.assertIn(
            "pushed:>2026-11-15",
            resolved[0]["query"],
        )
        self.assertIn(
            "pushed:>2026-11-21",
            resolved[1]["query"],
        )
        self.assertIn(
            "pushed:>2026-10-23",
            resolved[2]["query"],
        )

    def test_report_save_failure_does_not_record_recommendation_history(
        self,
    ) -> None:
        """日报文件保存失败时不得留下已推荐历史。"""
        paths = RuntimePaths.from_data_dir(self.runtime_dir)
        paths.ensure()
        database = Database(paths.database_path)
        database.initialize()
        database.upsert_item(
            Item(
                item_type="github",
                title="acme/report-save-failure",
                url="https://github.com/acme/report-save-failure",
                source="GitHub Search API",
                summary="Report save failure regression case.",
                category="AI Agent",
                repo_full_name="acme/report-save-failure",
                metadata={
                    "section": "github_hot",
                },
            )
        )
        database.close()

        with patch(
            "daily_intelligence.cli.save_edition",
            side_effect=OSError("disk full"),
        ):
            self.assertEqual(
                main(
                    [
                        "--data-dir",
                        str(self.runtime_dir),
                        "report",
                        "--date",
                        "2026-11-22",
                    ]
                ),
                1,
            )

        database = Database(paths.database_path)
        database.initialize()
        self.assertEqual(
            database.list_feedback(
                action="recommended",
                limit=100,
            ),
            [],
        )
        database.close()

    def test_report_reuses_saved_edition_after_recommendation_history_failure(self) -> None:
        """推荐历史写入失败后，重试应复用已落盘的同一版日报。"""
        paths = RuntimePaths.from_data_dir(self.runtime_dir)
        paths.ensure()
        database = Database(paths.database_path)
        database.initialize()
        database.upsert_item(
            Item(
                item_type="github",
                title="acme/report-record-retry",
                url="https://github.com/acme/report-record-retry",
                source="GitHub Search API",
                summary="Report record retry regression case.",
                category="AI Agent",
                repo_full_name="acme/report-record-retry",
                metadata={
                    "section": "github_hot",
                },
            )
        )
        database.close()

        with patch(
            "daily_intelligence.cli.RecommendationEngine.record_recommendations",
            side_effect=RuntimeError("simulated database failure"),
        ):
            self.assertEqual(
                main(
                    [
                        "--data-dir",
                        str(self.runtime_dir),
                        "report",
                        "--date",
                        "2026-11-23",
                    ]
                ),
                1,
            )
        report_path = self._report_path("2026-11-23")
        self.assertTrue(
            report_path.is_file(),
        )
        first_report = report_path.read_bytes()

        output = io.StringIO()
        with patch(
            "daily_intelligence.cli.select_edition",
            side_effect=AssertionError("重试不能重新选稿"),
        ), redirect_stdout(output):
            self.assertEqual(
                main(
                    [
                        "--data-dir",
                        str(self.runtime_dir),
                        "report",
                        "--date",
                        "2026-11-23",
                        "--json",
                    ]
                ),
                0,
            )
        retry_payload = json.loads(output.getvalue())
        self.assertTrue(retry_payload["reused"])
        self.assertEqual(report_path.read_bytes(), first_report)

        database = Database(paths.database_path)
        database.initialize()
        self.assertEqual(
            len(
                database.list_feedback(
                    action="recommended",
                    limit=100,
                )
            ),
            0,
        )
        database.close()

    def test_report_same_date_is_idempotent_for_recommendation_history(
        self,
    ) -> None:
        """同一报告日期重复执行不应追加相同的推荐历史。"""
        paths = RuntimePaths.from_data_dir(self.runtime_dir)
        paths.ensure()
        database = Database(paths.database_path)
        database.initialize()
        database.upsert_item(
            Item(
                item_type="github",
                title="acme/report-runtime",
                url="https://github.com/acme/report-runtime",
                source="GitHub Search API",
                summary="Agent runtime used for report idempotency.",
                category="AI Agent",
                repo_full_name="acme/report-runtime",
                metadata={
                    "section": "github_hot",
                    "latest_release": {
                        "published_at": datetime.now(
                            timezone.utc,
                        ).isoformat(),
                    },
                },
            )
        )
        database.close()

        common = [
            "--data-dir",
            str(self.runtime_dir),
        ]
        report_arguments = [
            "report",
            "--date",
            "2026-11-22",
        ]
        self.assertEqual(
            main(common + report_arguments),
            0,
        )
        report_path = self._report_path("2026-11-22")
        first_report = report_path.read_text(encoding="utf-8")
        database = Database(paths.database_path)
        database.initialize()
        first_feedback_count = len(
            database.list_feedback(
                action="recommended",
                limit=100,
            )
        )
        database.close()

        self.assertEqual(
            first_feedback_count,
            1,
        )
        self.assertEqual(
            main(common + report_arguments),
            0,
        )
        second_report = report_path.read_text(encoding="utf-8")
        database = Database(paths.database_path)
        database.initialize()
        second_feedback_count = len(
            database.list_feedback(
                action="recommended",
                limit=100,
            )
        )
        database.close()

        self.assertEqual(
            second_feedback_count,
            first_feedback_count,
        )
        self.assertEqual(
            second_report,
            first_report,
        )

    def test_report_does_not_record_filtered_rss_supplement(self) -> None:
        """被日报过滤的 RSS 补充项不应写入推荐历史。"""
        paths = RuntimePaths.from_data_dir(self.runtime_dir)
        paths.ensure()
        database = Database(paths.database_path)
        database.initialize()
        database.upsert_item(
            Item(
                item_type="news",
                title="Filtered RSS supplement",
                url="https://example.com/filtered-supplement",
                source="Example RSS",
                summary="A seven day supplement outside the report window.",
                category="ai",
                metadata={
                    "is_primary": False,
                    "is_supplement": True,
                    "is_major_supplement": False,
                },
            )
        )
        database.close()

        self.assertEqual(
            main(
                [
                    "--data-dir",
                    str(self.runtime_dir),
                    "report",
                    "--date",
                    "2026-11-22",
                ]
            ),
            0,
        )
        report_path = self._report_path("2026-11-22")
        report = report_path.read_text(encoding="utf-8")
        database = Database(paths.database_path)
        database.initialize()
        feedback_count = len(
            database.list_feedback(
                action="recommended",
                limit=100,
            )
        )
        database.close()

        self.assertNotIn(
            "Filtered RSS supplement",
            report,
        )
        self.assertEqual(
            feedback_count,
            0,
        )


if __name__ == "__main__":
    unittest.main()

