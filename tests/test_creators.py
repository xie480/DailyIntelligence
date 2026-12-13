"""创作者 URL、时间窗口和账号管理的行为测试。"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
import unittest

from daily_intelligence.creator_service import (
    CreatorAccountService,
    CreatorUpdatesService,
    CreatorWindow,
    calculate_creator_window,
)
from daily_intelligence.creator_urls import (
    CreatorUrlError,
    parse_creator_url,
    parse_youtube_channel_url,
)
from daily_intelligence.database import Database
from daily_intelligence.collectors.creators import (
    YouTubeCollector,
    parse_youtube_feed,
)
from daily_intelligence.models import CreatorAccount, CreatorUpdate, Item
from tests.test_support import temporary_directory


UTC = timezone.utc


class CreatorFoundationTestCase(unittest.TestCase):
    """验证创作者功能的纯逻辑和 SQLite 基础行为。"""

    def setUp(self) -> None:
        """创建隔离数据库。"""
        self.runtime_tempdir = temporary_directory(
            prefix="daily-intelligence-creators-",
        )
        self.addCleanup(
            self.runtime_tempdir.cleanup,
        )
        self.database = Database(
            Path(self.runtime_tempdir.name)
            / "database"
            / "intelligence.db"
        )
        self.database.initialize()

    def tearDown(self) -> None:
        """关闭数据库连接。"""
        self.database.close()

    def test_youtube_urls_are_parsed_to_stable_keys(self) -> None:
        """YouTube 频道 ID 和 handle 应被解析为稳定账号键。"""
        channel = parse_youtube_channel_url(
            "https://www.youtube.com/channel/UC_example"
        )
        handle = parse_creator_url(
            "https://www.youtube.com/@ExampleChannel"
        )

        self.assertEqual(channel.account_key, "UC_example")
        self.assertEqual(handle.account_key, "@ExampleChannel")
        self.assertTrue(handle.requires_resolution)

    def test_invalid_creator_url_is_rejected_without_guessing_account(self) -> None:
        """无法确认平台或账号 ID 的链接不得被错误添加。"""
        with self.assertRaises(CreatorUrlError):
            parse_creator_url("https://www.youtube.com/watch?v=video")
        with self.assertRaises(CreatorUrlError):
            parse_creator_url("https://space.bilibili.com/123456")

    def test_first_creator_window_is_limited_to_24_hours(self) -> None:
        """首次模块运行最多回溯 24 小时并使用带时区时间。"""
        end = datetime(
            2026,
            11,
            22,
            21,
            tzinfo=timezone(timedelta(hours=8)),
        )
        window = calculate_creator_window(
            window_end=end,
            global_last_success_end=None,
            account_created_at=None,
        )

        self.assertEqual(window.window_end, end.astimezone(UTC))
        self.assertEqual(
            window.window_start,
            (end - timedelta(hours=24)).astimezone(UTC),
        )

    def test_creator_window_uses_previous_success_and_account_creation(self) -> None:
        """普通运行从成功检查点开始，新账号从添加时间开始。"""
        end = datetime(
            2026,
            11,
            22,
            13,
            tzinfo=UTC,
        )
        previous = datetime(
            2026,
            11,
            21,
            13,
            tzinfo=UTC,
        )
        created = datetime(
            2026,
            11,
            22,
            8,
            tzinfo=UTC,
        )
        normal = calculate_creator_window(
            window_end=end,
            global_last_success_end=previous,
            account_created_at=created,
        )
        new_account = calculate_creator_window(
            window_end=end,
            global_last_success_end=previous,
            account_created_at=created,
            account_has_success=False,
        )

        self.assertEqual(normal.window_start, previous)
        self.assertEqual(new_account.window_start, created)
        self.assertFalse(
            CreatorWindow(
                window_start=previous,
                window_end=end,
            ).contains(previous)
        )
        self.assertTrue(
            CreatorWindow(
                window_start=previous,
                window_end=end,
            ).contains(end)
        )

    def test_creator_account_management_requires_authorization_and_is_idempotent(self) -> None:
        """账号管理只允许授权 owner，且同平台账号不能重复添加。"""
        self.database.authorize_creator_owner("qq:owner")
        service = CreatorAccountService(self.database)
        account = service.add_account(
            "https://www.youtube.com/channel/UCabcdefghijklmnopqrstuv",
            owner_key="qq:owner",
            display_name="测试 UP 主",
        )

        self.assertEqual(account["account_key"], "UCabcdefghijklmnopqrstuv")
        self.assertEqual(
            service.list_accounts("qq:owner")[0]["display_name"],
            "测试 UP 主",
        )
        with self.assertRaises(ValueError):
            service.add_account(
                "https://www.youtube.com/channel/UCabcdefghijklmnopqrstuv",
                owner_key="qq:owner",
            )
        with self.assertRaises(PermissionError):
            service.list_accounts("qq:other")

        service.pause_account(
            "youtube",
            "UCabcdefghijklmnopqrstuv",
            owner_key="qq:owner",
        )
        self.assertEqual(
            service.list_accounts("qq:owner")[0]["status"],
            "paused",
        )
        service.resume_account(
            "youtube",
            "UCabcdefghijklmnopqrstuv",
            owner_key="qq:owner",
        )
        service.configure_account(
            "youtube",
            "UCabcdefghijklmnopqrstuv",
            owner_key="qq:owner",
            monitor_videos=False,
        )
        self.assertFalse(service.list_accounts("qq:owner")[0]["monitor_videos"])

    def test_first_private_sender_is_bootstrapped_as_creator_owner(self) -> None:
        """没有预置白名单时，首个私聊 sender 应自动登记为唯一 owner。"""
        service = CreatorAccountService(self.database)

        account = service.add_account(
            "https://www.youtube.com/channel/UCabcdefghijklmnopqrstuv",
            owner_key="qq:first-sender",
        )

        self.assertEqual(account["owner_key"], "qq:first-sender")
        self.assertTrue(
            self.database.is_creator_owner_authorized("qq:first-sender")
        )
        with self.assertRaises(PermissionError):
            service.list_accounts("qq:second-sender")

    def test_bootstrap_creator_owner_is_atomic_when_owner_already_exists(self) -> None:
        """首个 owner 登记成功后，其他 sender 不能抢占授权。"""
        self.assertTrue(
            self.database.bootstrap_creator_owner("qq:first-sender")
        )
        self.assertFalse(
            self.database.bootstrap_creator_owner("qq:second-sender")
        )
        self.assertTrue(
            self.database.is_creator_owner_authorized("qq:first-sender")
        )
        self.assertFalse(
            self.database.is_creator_owner_authorized("qq:second-sender")
        )

    def test_bilibili_url_is_not_supported(self) -> None:
        """B 站链接不再进入创作者账号解析流程。"""
        with self.assertRaises(ValueError):
            parse_creator_url("https://space.bilibili.com/123456")

    def test_v1_database_migrates_to_creator_schema_without_losing_items(self) -> None:
        """旧 v1 数据库升级后应保留项目并创建创作者表。"""
        migration_tempdir = temporary_directory(
            prefix="daily-intelligence-creator-migration-",
        )
        self.addCleanup(
            migration_tempdir.cleanup,
        )
        database_path = (
            Path(migration_tempdir.name)
            / "database"
            / "intelligence.db"
        )
        legacy = Database(database_path)
        legacy.connection.execute(
            "CREATE TABLE schema_version (version INTEGER PRIMARY KEY, applied_at TEXT NOT NULL)"
        )
        legacy._apply_v1()
        legacy.connection.execute(
            "INSERT INTO schema_version(version, applied_at) VALUES (1, '2026-11-21T00:00:00+00:00')"
        )
        legacy.upsert_item(
            Item(
                item_type="news",
                title="Legacy item",
                url="https://example.com/legacy",
                source="legacy",
                summary="Must survive v2 migration.",
            )
        )
        legacy.close()

        upgraded = Database(database_path)
        upgraded.initialize()
        self.addCleanup(
            upgraded.close,
        )
        self.assertIsNotNone(
            upgraded.get_item(1)
        )
        tables = {
            row["name"]
            for row in upgraded.connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }
        self.assertIn("creator_accounts", tables)
        self.assertEqual(
            upgraded.connection.execute(
                "SELECT MAX(version) FROM schema_version"
            ).fetchone()[0],
            5,
        )


class CreatorCollectorTestCase(unittest.TestCase):
    """验证 YouTube Feed 响应解析、窗口过滤和去重。"""

    def setUp(self) -> None:
        """准备覆盖测试数据的时间窗口和账号。"""
        self.window = CreatorWindow(
            window_start=datetime(
                2026,
                11,
                21,
                0,
                tzinfo=UTC,
            ),
            window_end=datetime(
                2026,
                11,
                23,
                0,
                tzinfo=UTC,
            ),
        )
        self.account = CreatorAccount(
            platform="youtube",
            account_key="UCabcdefghijklmnopqrstuv",
            display_name="测试频道",
            profile_url="https://www.youtube.com/channel/UCabcdefghijklmnopqrstuv",
            owner_key="qq:owner",
        )

    def test_youtube_atom_feed_filters_window_and_deduplicates_video_id(self) -> None:
        """YouTube Feed 应按 Video ID 去重并过滤窗口外条目。"""
        feed = """
        <feed xmlns="http://www.w3.org/2005/Atom"
              xmlns:yt="http://www.youtube.com/xml/schemas/2015"
              xmlns:media="http://search.yahoo.com/mrss/">
          <title>Example Channel</title>
          <entry>
            <yt:videoId>video-1</yt:videoId>
            <title>New Video</title>
            <published>2026-11-21T08:00:00+00:00</published>
            <link rel="alternate" href="https://www.youtube.com/watch?v=video-1" />
            <author><name>Example Channel</name></author>
            <media:group><media:thumbnail url="https://img.example/video.jpg" /></media:group>
          </entry>
          <entry>
            <yt:videoId>video-1</yt:videoId>
            <title>Duplicate</title>
            <published>2026-11-21T08:01:00+00:00</published>
            <link rel="alternate" href="https://www.youtube.com/watch?v=video-1" />
          </entry>
          <entry>
            <yt:videoId>old-video</yt:videoId>
            <title>Old Video</title>
            <published>2026-11-20T08:00:00+00:00</published>
            <link rel="alternate" href="https://www.youtube.com/watch?v=old-video" />
          </entry>
        </feed>
        """
        updates = parse_youtube_feed(
            feed.encode("utf-8"),
            self.window,
        )

        self.assertEqual(
            [item.external_id for item in updates],
            ["video-1"],
        )
        self.assertEqual(
            updates[0].metadata["thumbnail"],
            "https://img.example/video.jpg",
        )

class FakeCreatorCollector:
    """为 YouTube 检查点测试提供可切换的账号级故障。"""

    def __init__(self) -> None:
        """初始化失败账号集合。"""
        self.failed_account_keys: set[str] = set()
        self.fail_all = False

    def collect_videos(
        self,
        account: dict[str, object],
        window: CreatorWindow,
    ) -> list[CreatorUpdate]:
        """按账号模拟成功或失败的视频 Feed 请求。"""
        account_key = str(account["account_key"])
        if self.fail_all or account_key in self.failed_account_keys:
            raise RuntimeError("YouTube feed unavailable")
        return [
            CreatorUpdate(
                platform="youtube",
                content_type="video",
                external_id=account_key,
                creator_name=str(account["display_name"]),
                title="测试频道更新",
                url=f"https://www.youtube.com/watch?v={account_key}",
                published_at=(window.window_end - timedelta(minutes=5)).isoformat(),
            )
        ]


class CreatorCollectionTestCase(unittest.TestCase):
    """验证单来源失败隔离和报告保存后的检查点推进。"""

    def setUp(self) -> None:
        """创建账号和可控采集器。"""
        self.runtime_tempdir = temporary_directory(
            prefix="daily-intelligence-creator-collection-",
        )
        self.addCleanup(
            self.runtime_tempdir.cleanup,
        )
        self.database = Database(
            Path(self.runtime_tempdir.name)
            / "database"
            / "intelligence.db"
        )
        self.database.initialize()
        self.database.authorize_creator_owner("qq:owner")
        self.manager = CreatorAccountService(
            self.database
        )
        self.manager.add_account(
            "https://www.youtube.com/channel/UCabcdefghijklmnopqrstuv",
            owner_key="qq:owner",
            display_name="测试频道 A",
            created_at="2026-11-22T00:00:00+00:00",
        )
        self.manager.add_account(
            "https://www.youtube.com/channel/UCzzzzzzzzzzzzzzzzzzzzzz",
            owner_key="qq:owner",
            display_name="测试频道 B",
            created_at="2026-11-22T00:00:00+00:00",
        )
        self.collector = FakeCreatorCollector()
        self.collector.failed_account_keys.add("UCabcdefghijklmnopqrstuv")
        self.service = CreatorUpdatesService(
            self.database,
            youtube_collector=self.collector,
        )

    def tearDown(self) -> None:
        """关闭数据库连接。"""
        self.database.close()

    def test_source_failure_does_not_advance_checkpoint_and_other_account_survives(self) -> None:
        """单个频道 Feed 失败不影响其他频道，失败频道游标保持原位。"""
        end = datetime(2026, 11, 23, 0, tzinfo=UTC)
        result = self.service.collect(window_end=end, run_key="creator:test-1")
        failed = self.database.get_creator_account("youtube", "UCabcdefghijklmnopqrstuv")
        succeeded = self.database.get_creator_account("youtube", "UCzzzzzzzzzzzzzzzzzzzzzz")
        assert failed is not None and succeeded is not None
        failed_checkpoint = self.database.get_creator_checkpoint(int(failed["id"]), "video")
        success_checkpoint = self.database.get_creator_checkpoint(int(succeeded["id"]), "video")

        self.assertEqual(result.status, "partial")
        self.assertEqual(len(result.successful), 1)
        self.assertEqual(len(result.failures), 1)
        self.assertEqual(failed_checkpoint["last_status"], "failed")
        self.assertIsNone(failed_checkpoint["last_success_end"])
        self.assertIsNone(success_checkpoint["last_success_end"])
        self.assertEqual(len(self.service.report_updates(result)), 1)

        self.service.finalize(result, report_saved=True)
        self.assertIsNone(
            self.database.get_creator_checkpoint(int(failed["id"]), "video")["last_success_end"]
        )
        self.assertEqual(
            self.database.get_creator_checkpoint(int(succeeded["id"]), "video")["last_success_end"],
            end.isoformat(),
        )
        self.assertEqual(self.database.get_creator_global_last_success_end(), end.isoformat())

    def test_report_failure_keeps_checkpoint_and_retry_is_idempotent(self) -> None:
        """报告未落盘时不推进游标，重试按视频 ID 去重。"""
        end = datetime(2026, 11, 23, 0, tzinfo=UTC)
        self.collector.fail_all = True
        first = self.service.collect(window_end=end, run_key="creator:test-2")
        self.service.finalize(first, report_saved=False)
        for account_key in ("UCabcdefghijklmnopqrstuv", "UCzzzzzzzzzzzzzzzzzzzzzz"):
            account = self.database.get_creator_account("youtube", account_key)
            assert account is not None
            checkpoint = self.database.get_creator_checkpoint(int(account["id"]), "video")
            self.assertIsNone(checkpoint["last_success_end"])

        self.collector.fail_all = False
        self.collector.failed_account_keys.clear()
        second = self.service.collect(window_end=end, run_key="creator:test-3")
        self.assertEqual(second.status, "success")
        self.assertEqual(
            self.database.connection.execute("SELECT COUNT(*) FROM creator_events").fetchone()[0],
            2,
        )
        self.service.finalize(second, report_saved=True)
        self.assertEqual(self.database.get_creator_global_last_success_end(), end.isoformat())
