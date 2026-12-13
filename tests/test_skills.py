"""本地 Hermes Skill 目录和元数据检查。"""

from __future__ import annotations

import unittest
from pathlib import Path

from daily_intelligence.cli import build_parser


class SkillLayoutTestCase(unittest.TestCase):
    """验证本地 Skill 名称不会与 Hermes Hub 同名。"""

    def test_local_skill_uses_explicit_directory_and_metadata_name(self) -> None:
        """本地调度 Skill 应固定使用 daily-intelligence-local 名称。"""
        root = Path(__file__).resolve().parents[1]
        local_dir = root / "skills" / "daily-intelligence-local"
        old_dir = root / "skills" / "daily-intelligence"
        skill_path = local_dir / "SKILL.md"

        self.assertTrue(
            skill_path.is_file(),
        )
        self.assertFalse(
            old_dir.exists(),
        )
        text = skill_path.read_text(
            encoding="utf-8",
        )
        self.assertIn(
            "name: daily-intelligence-local",
            text,
        )
        self.assertIn("共用同一套 Python 日报后端", text)

    def test_all_project_skills_remain_present(self) -> None:
        """重命名调度 Skill 时其他三个 Skill 应保持可用。"""
        root = Path(__file__).resolve().parents[1]
        for name in (
            "daily-intelligence-gpt-dots",
            "daily-intelligence-local",
            "dailyintelligence-creators",
            "github-radar",
            "tech-news-radar",
            "interest-profile",
        ):
            with self.subTest(name=name):
                self.assertTrue(
                    (
                        root
                        / "skills"
                        / name
                        / "SKILL.md"
                    ).is_file()
                )

    def test_gpt_dots_and_hermes_skills_share_the_same_report_engine(self) -> None:
        """GPT DOTS 与 Hermes Skills 应声明共用一套日报底层流程。"""
        root = Path(__file__).resolve().parents[1]
        dots = (root / "skills" / "daily-intelligence-gpt-dots" / "SKILL.md").read_text(
            encoding="utf-8",
        )
        hermes = (root / "skills" / "daily-intelligence-local" / "SKILL.md").read_text(
            encoding="utf-8",
        )
        self.assertIn("共用同一套 Python 日报后端", dots)
        self.assertIn("共用同一套 Python 日报后端", hermes)
        self.assertIn("report.zh-CN.md", dots)
        self.assertIn("report.zh-CN.md", hermes)
        self.assertNotIn("space.bilibili.com", hermes)
        self.assertNotIn("space.bilibili.com", dots)

    def test_workflow_documents_native_search_and_json_handoff(self) -> None:
        """Skill 文档应写明真实 Web 工具、交接命令和失败状态。"""
        root = Path(__file__).resolve().parents[1]
        local_text = (
            root
            / "skills"
            / "daily-intelligence-local"
            / "SKILL.md"
        ).read_text(encoding="utf-8")
        news_text = (
            root
            / "skills"
            / "tech-news-radar"
            / "SKILL.md"
        ).read_text(encoding="utf-8")
        github_text = (
            root
            / "skills"
            / "github-radar"
            / "SKILL.md"
        ).read_text(encoding="utf-8")
        profile_text = (
            root
            / "skills"
            / "interest-profile"
            / "SKILL.md"
        ).read_text(encoding="utf-8")

        for phrase in (
            "web_search",
            "web_extract",
            "import-handoff",
            "search_status",
            "qq_report_path",
            "read-report",
            "report.raw.json",
            "report.zh-CN.md",
            "10 个不同 GitHub 项目",
            "AI/Agent 合计 10 条新闻",
            "24 至 72 小时",
            "当前 Hermes 对话",
            "未运行",
            "采集失败",
        ):
            with self.subTest(phrase=phrase):
                self.assertIn(
                    phrase,
                    local_text,
                )

        polishing_path = (
            root
            / "skills"
            / "daily-intelligence-local"
            / "references"
            / "report-polishing.md"
        )
        self.assertTrue(
            polishing_path.is_file(),
        )
        polishing_text = polishing_path.read_text(
            encoding="utf-8",
        )
        for phrase in (
            "edit_id",
            "原始发布日期",
            "Star 增量",
            "不得添加新数字",
            "原文链接",
        ):
            with self.subTest(polishing_phrase=phrase):
                self.assertIn(
                    phrase,
                    polishing_text,
                )
        for phrase in (
            "至少两组",
            "published_at",
            "source_verified",
            "time_unverified",
        ):
            with self.subTest(phrase=phrase):
                self.assertIn(
                    phrase,
                    news_text,
                )
        for phrase in (
            "README",
            "project_analysis",
            "recommendation_reason",
            "evidence_urls",
        ):
            with self.subTest(phrase=phrase):
                self.assertIn(
                    phrase,
                    github_text,
                )
        for phrase in (
            "query",
            "不感兴趣",
            "想深入了解",
        ):
            with self.subTest(phrase=phrase):
                self.assertIn(
                    phrase,
                    profile_text,
                )

    def test_creator_skill_has_hermes_metadata_and_management_boundaries(self) -> None:
        """创作者 Skill 应包含 Hermes 元数据、权限规则和明确职责边界。"""
        root = Path(__file__).resolve().parents[1]
        skill_dir = root / "skills" / "dailyintelligence-creators"
        skill_path = skill_dir / "SKILL.md"
        reference_path = skill_dir / "references" / "commands.md"

        self.assertTrue(skill_path.is_file())
        self.assertTrue(reference_path.is_file())
        skill_text = skill_path.read_text(encoding="utf-8")
        reference_text = reference_path.read_text(encoding="utf-8")

        for phrase in (
            "name: dailyintelligence-creators",
            "description:",
            "metadata:",
            "hermes:",
            "terminal",
            "youtube.com/@",
            "/channel/UC",
            "CREATOR_ALREADY_EXISTS",
            "CREATOR_UNAUTHORIZED",
            "删除前必须确认",
            "只管理 YouTube 频道订阅",
            "不创建后台监控、Cron 或即时通知",
            "不把用户正文拼接成 Shell 命令",
            "不读取或写入 Hermes Memory",
            "不得反馈成功",
            "sender ID",
            "owner-key",
        ):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, skill_text)

        for phrase in (
            "creator --json add",
            "creator --json list",
            "creator --json remove",
            "creator --json pause",
            "creator --json resume",
            "creator --json configure",
            "--data-dir",
            "--owner-key",
            "CREATOR_BACKEND_ERROR",
        ):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, reference_text)

        self.assertNotIn("E:\\HermesData", skill_text)
        self.assertNotIn("intelligence.db", skill_text)
        self.assertNotIn("SELECT ", skill_text.upper())

    def test_creator_skill_command_examples_match_cli_parser(self) -> None:
        """Skill 文档中的管理命令应被现有 CLI 参数解析器接受。"""
        parser = build_parser()
        data_dir = str(Path.cwd())
        command_cases = (
            [
                "--data-dir",
                data_dir,
                "creator",
                "--json",
                "add",
                "--owner-key",
                "qq:sender",
                "https://www.youtube.com/channel/UCabcdefghijklmnopqrstuv",
            ],
            [
                "--data-dir",
                data_dir,
                "creator",
                "--json",
                "list",
                "--owner-key",
                "qq:sender",
            ],
            [
                "--data-dir",
                data_dir,
                "creator",
                "--json",
                "remove",
                "youtube",
                "UCabcdefghijklmnopqrstuv",
                "--owner-key",
                "qq:sender",
            ],
            [
                "--data-dir",
                data_dir,
                "creator",
                "--json",
                "pause",
                "youtube",
                "UC_example",
                "--owner-key",
                "qq:sender",
            ],
            [
                "--data-dir",
                data_dir,
                "creator",
                "--json",
                "resume",
                "youtube",
                "UC_example",
                "--owner-key",
                "qq:sender",
            ],
            [
                "--data-dir",
                data_dir,
                "creator",
                "--json",
                "configure",
                "youtube",
                "UCabcdefghijklmnopqrstuv",
                "--no-videos",
                "--owner-key",
                "qq:sender",
            ],
        )

        for command in command_cases:
            with self.subTest(command=command):
                args = parser.parse_args(command)
                self.assertEqual(args.command, "creator")
                self.assertTrue(args.creator_json)


if __name__ == "__main__":
    unittest.main()
