"""用真实 SQLite 和模拟 HTTP 检查 Luna 通知的提交边界。"""

from datetime import date
from pathlib import Path
import json
import ssl
import unittest
from unittest.mock import patch

from daily_intelligence.config import load_project_settings
from daily_intelligence.database import Database
from daily_intelligence.luna_email import Status, notify_luna
from daily_intelligence.report_state import ReportDeliveryStore
from tests.test_support import temporary_directory


DAY = date(2026, 12, 14)
TARGET = "luna:test"


class LunaEmailTest(unittest.TestCase):
    """验证通知不改变日报状态，且同日同目标只提交一次。"""

    def setUp(self):
        """准备临时账本、虚构配置和替代网络的 HTTPS 客户端。"""
        directory = temporary_directory(prefix="daily-intelligence-email-")
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "intelligence.db"
        self.db = Database(self.path)
        self.addCleanup(self.db.close)
        self.db.initialize()
        self.store = ReportDeliveryStore(self.db, DAY, TARGET)
        self.store.claim_generation()
        report = self.path.with_suffix(".md")
        report.write_text("不应出现在邮件中", encoding="utf-8")
        self.store.save({"report_path": str(report)})
        self.env = {
            "DI_EMAIL_ENABLED": "true",
            "DI_EMAIL_FROM": "from@example.invalid",
            "DI_EMAIL_TO": "to@example.invalid",
            "DI_EMAIL_BREVO_API_KEY": "fake-key",
        }
        settings = patch("daily_intelligence.luna_email.load_project_settings", self.settings)
        settings.start()
        self.addCleanup(settings.stop)
        http = patch("daily_intelligence.luna_email.HTTPSConnection")
        self.http = http.start()
        self.addCleanup(http.stop)
        self.client = self.http.return_value
        self.response = self.client.getresponse.return_value.__enter__.return_value
        self.response.status = 201
        self.response.read.return_value = b'{"messageId":"<test@example.invalid>"}'

    def settings(self):
        """只读取测试临时目录和虚构的进程变量，返回合并后的项目配置。"""
        return load_project_settings(self.path.parent, self.env)

    def confirm(self):
        """模拟聊天正文与附件收到回执后的账本提交。"""
        self.store.transition("sending")
        self.store.transition("sent")

    def notify(self):
        """使用相同的持久账本重新进入通知入口，返回通知结果。"""
        return notify_luna(self.path, DAY, TARGET)

    def test_disabled_or_incomplete(self):
        """关闭或配置不全时不连接，补全后可以继续。"""
        self.confirm()
        del self.env["DI_EMAIL_ENABLED"]
        self.assertEqual(self.notify(), Status.DISABLED)
        self.env["DI_EMAIL_ENABLED"] = "1"
        for name in list(self.env):
            if name != "DI_EMAIL_ENABLED":
                value = self.env.pop(name)
                self.assertEqual(self.notify(), Status.PENDING)
                self.env[name] = value
        self.env["DI_EMAIL_CHAT_URL"] = "http://example.invalid"
        self.assertEqual(self.notify(), Status.PENDING)
        self.http.assert_not_called()
        del self.env["DI_EMAIL_CHAT_URL"]
        self.assertEqual(self.notify(), Status.SENT)

    def test_requires_committed_sent(self):
        """成稿、发送中、未提交的 sent 和其他目标都不能触发邮件。"""
        self.assertEqual(self.notify(), Status.UNCONFIRMED)
        self.store.transition("sending")
        self.assertEqual(self.notify(), Status.UNCONFIRMED)
        self.db.connection.execute("UPDATE report_deliveries SET state='sent'")
        self.assertEqual(self.notify(), Status.UNCONFIRMED)
        self.db.connection.commit()
        self.assertEqual(notify_luna(self.path, DAY, "other"), Status.UNCONFIRMED)
        self.http.assert_not_called()

    def test_once_and_minimal_content(self):
        """检查证书、收发地址、精简内容和恢复后的去重。"""
        self.confirm()
        self.env["DI_EMAIL_CHAT_URL"] = "https://example.invalid/chat"
        self.assertEqual(self.notify(), Status.SENT)
        self.assertEqual(self.notify(), Status.SENT)
        self.http.assert_called_once()
        self.assertEqual(self.http.call_args.args, ("api.brevo.com",))
        self.assertEqual(self.http.call_args.kwargs["timeout"], 15)
        context = self.http.call_args.kwargs["context"]
        self.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)
        self.assertTrue(context.check_hostname)
        self.client.request.assert_called_once()
        request = self.client.request.call_args
        self.assertEqual(request.args, ("POST", "/v3/smtp/email"))
        self.assertEqual(request.kwargs["headers"]["api-key"], "fake-key")
        self.assertEqual(request.kwargs["headers"]["Content-Type"], "application/json")
        self.assertEqual(json.loads(request.kwargs["body"]), {
            "sender": {"email": self.env["DI_EMAIL_FROM"]},
            "to": [{"email": self.env["DI_EMAIL_TO"]}],
            "subject": "2026-12-14 日报已发布到 Luna",
            "textContent": "2026-12-14（北京时间）日报已发布到 Luna\nhttps://example.invalid/chat",
        })

    def test_dotenv_recipient(self):
        """收件地址取自临时 .env，进程中的已验证发件地址优先。"""
        self.confirm()
        del self.env["DI_EMAIL_TO"]
        (self.path.parent / ".env").write_text(
            "DI_EMAIL_TO=inbox@example.invalid\nDI_EMAIL_FROM=unused@example.invalid\n",
            encoding="utf-8",
        )
        self.assertEqual(self.notify(), Status.SENT)
        body = json.loads(self.client.request.call_args.kwargs["body"])
        self.assertEqual(body["to"], [{"email": "inbox@example.invalid"}])
        self.assertEqual(body["sender"]["email"], self.env["DI_EMAIL_FROM"])

    def test_retry_only_email(self):
        """明确拒绝后可单独重试，不输出密钥或响应体，不修改日报。"""
        self.confirm()
        before = self.store.result()
        for code in (401, 429):
            self.response.status = code
            with self.assertLogs(level="WARNING") as logs:
                self.assertEqual(self.notify(), Status.PENDING)
            self.assertNotIn("fake-key", str(logs.output))
            self.response.read.assert_not_called()
        self.response.status = 201
        self.assertEqual(self.notify(), Status.SENT)
        self.assertEqual(self.store.result(), before)
        self.assertEqual(self.client.request.call_count, 3)

    def assert_unknown(self):
        """检查结果不明时的持久状态与恢复调用次数。"""
        self.confirm()
        self.assertEqual(self.notify(), Status.UNKNOWN)
        self.assertEqual(self.notify(), Status.UNKNOWN)
        self.http.assert_called_once()
        self.client.request.assert_called_once()
        self.assertEqual(self.store.result()["delivery_status"], "sent")

    def test_uncertain_submission(self):
        """超时可能发生在服务端接受之后。"""
        self.client.request.side_effect = TimeoutError()
        self.assert_unknown()

    def test_disconnect(self):
        """读响应时断开连接不能自动重发。"""
        self.response.read.side_effect = ConnectionResetError()
        self.assert_unknown()

    def test_missing_message_id(self):
        """缺少服务端消息标识不能标记成功。"""
        self.response.read.return_value = b'{}'
        self.assert_unknown()

    def test_invalid_json(self):
        """响应无法解析时不泄露原文。"""
        self.response.read.return_value = b'private'
        with self.assertLogs(level="WARNING") as logs:
            self.assert_unknown()
        self.assertNotIn("private", str(logs.output))

    def test_gateway_error(self):
        """网关错误无法排除上游已经受理。"""
        self.response.status = 502
        self.assert_unknown()

    def test_cloud_receipts_and_recovery(self):
        """即使本地已标记送达，也必须等云端确认全部回执，恢复时沿用相同键。"""
        from deployment.luna_email_hook import after_luna_delivery

        self.confirm()
        flags = dict(body_confirmed=True, attachment_confirmed=True, ledger_committed=True)
        for name in flags:
            incomplete = {**flags, name: False}
            self.assertEqual(after_luna_delivery(self.path, DAY, TARGET, **incomplete), "unconfirmed")
        self.http.assert_not_called()
        for _ in range(2):
            self.assertEqual(after_luna_delivery(self.path, DAY, TARGET, **flags), "sent")
        self.client.request.assert_called_once()

    def test_cloud_isolates_unexpected_failure(self):
        """通知模块异常不得传给日报重试逻辑或泄露异常内容。"""
        from deployment.luna_email_hook import after_luna_delivery

        self.confirm()
        with patch("daily_intelligence.luna_email.notify_luna", side_effect=RuntimeError("private")):
            with self.assertLogs(level="ERROR") as logs:
                result = after_luna_delivery(
                    self.path, DAY, TARGET,
                    body_confirmed=True, attachment_confirmed=True, ledger_committed=True,
                )
        self.assertEqual(result, "notification_error")
        self.assertNotIn("private", str(logs.output))
        self.assertEqual(self.store.result()["delivery_status"], "sent")
