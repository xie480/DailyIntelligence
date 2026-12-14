"""用真实 SQLite 和假 SMTP 检查 Luna 通知的提交边界。"""

from datetime import date
from pathlib import Path
import smtplib
import ssl
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from daily_intelligence.database import Database
from daily_intelligence.luna_email import Status, notify_luna
from daily_intelligence.report_state import ReportDeliveryStore
from tests.test_support import temporary_directory


DAY = date(2026, 12, 14)
TARGET = "luna:test"


class LunaEmailTest(unittest.TestCase):
    """验证通知不改变日报状态，且同日同目标只提交一次。"""

    def setUp(self):
        """准备临时账本、虚构配置和替代网络的 SMTP 客户端。"""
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
            "DI_SMTP_HOST": "smtp.example.invalid",
            "DI_SMTP_PORT": "465",
            "DI_SMTP_SECURITY": "ssl",
            "DI_SMTP_USERNAME": "login@example.invalid",
            "DI_SMTP_PASSWORD": "fake",
        }
        env = patch("daily_intelligence.luna_email.os", SimpleNamespace(
            environ=self.env, getenv=self.env.get,
        ))
        env.start()
        self.addCleanup(env.stop)
        smtp = patch("daily_intelligence.luna_email.smtplib.SMTP_SSL")
        self.smtp = smtp.start()
        self.addCleanup(smtp.stop)
        self.client = self.smtp.return_value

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
        self.env["DI_SMTP_SECURITY"] = "plain"
        self.assertEqual(self.notify(), Status.PENDING)
        self.smtp.assert_not_called()
        self.env["DI_SMTP_SECURITY"] = "ssl"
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
        self.smtp.assert_not_called()

    def test_once_and_minimal_content(self):
        """检查证书、收发地址、精简内容和恢复后的去重。"""
        self.confirm()
        self.env["DI_EMAIL_CHAT_URL"] = "https://example.invalid/chat"
        self.assertEqual(self.notify(), Status.SENT)
        self.assertEqual(self.notify(), Status.SENT)
        self.smtp.assert_called_once()
        self.assertEqual(self.smtp.call_args.args, ("smtp.example.invalid", 465))
        context = self.smtp.call_args.kwargs["context"]
        self.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)
        self.assertTrue(context.check_hostname)
        self.client.login.assert_called_once_with("login@example.invalid", "fake")
        self.client.send_message.assert_called_once()
        message = self.client.send_message.call_args.args[0]
        self.assertEqual(message["From"], self.env["DI_EMAIL_FROM"])
        self.assertEqual(message["To"], self.env["DI_EMAIL_TO"])
        self.assertFalse(message.is_multipart())
        self.assertEqual(message.get_content(), "2026-12-14（北京时间）日报已发到 Luna\nhttps://example.invalid/chat\n")

    def test_retry_only_email(self):
        """认证前断线和明确拒收后只重试邮件，原送达账本保持不变。"""
        self.confirm()
        before = self.store.result()
        self.smtp.side_effect = TimeoutError()
        self.assertEqual(self.notify(), Status.PENDING)
        self.smtp.side_effect = None
        self.client.send_message.side_effect = [smtplib.SMTPDataError(554, b"rejected"), {}]
        self.assertEqual(self.notify(), Status.PENDING)
        self.assertEqual(self.notify(), Status.SENT)
        self.assertEqual(self.store.result(), before)
        self.assertEqual(self.client.send_message.call_count, 2)

    def test_uncertain_submission(self):
        """提交时超时后保持待核实，不重新登录或提交。"""
        self.confirm()
        self.client.send_message.side_effect = TimeoutError()
        self.assertEqual(self.notify(), Status.UNKNOWN)
        self.assertEqual(self.notify(), Status.UNKNOWN)
        self.smtp.assert_called_once()
        self.client.send_message.assert_called_once()
        self.assertEqual(self.store.result()["delivery_status"], "sent")

    def test_cloud_receipts_and_recovery(self):
        """即使本地已标记送达，也必须等云端确认全部回执，恢复时沿用相同键。"""
        from deployment.luna_email_hook import after_luna_delivery

        self.confirm()
        flags = dict(body_confirmed=True, attachment_confirmed=True, ledger_committed=True)
        for name in flags:
            incomplete = {**flags, name: False}
            self.assertEqual(after_luna_delivery(self.path, DAY, TARGET, **incomplete), "unconfirmed")
        self.smtp.assert_not_called()
        for _ in range(2):
            self.assertEqual(after_luna_delivery(self.path, DAY, TARGET, **flags), "sent")
        self.client.send_message.assert_called_once()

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
