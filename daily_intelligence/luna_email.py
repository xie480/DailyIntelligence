"""Luna 的送达后通知。仅供云端在聊天回执和账本提交后调用。"""

from contextlib import closing
from datetime import date
from email.errors import MessageError
from email.headerregistry import Address
from email.message import EmailMessage
from enum import Enum
import logging
import os
from pathlib import Path
import smtplib
import sqlite3
import ssl
from urllib.parse import urlsplit


SMTP_TIMEOUT_SECONDS = 15
NOTICE = "日报已发到 Luna"


class Status(str, Enum):
    """区分邮件持久状态、跳过原因和通知存储故障。"""

    DISABLED = "disabled"
    UNCONFIRMED = "unconfirmed"
    PENDING = "pending"
    UNKNOWN = "unknown"
    SENT = "sent"
    STORAGE_ERROR = "storage_error"


def _message(day: str) -> EmailMessage:
    """用北京日报日期和环境变量构建单收件人邮件，配置无效时抛出配置错误。"""
    message = EmailMessage()
    for header, variable in (("From", "DI_EMAIL_FROM"), ("To", "DI_EMAIL_TO")):
        raw = os.environ[variable].strip()
        if not raw:
            raise ValueError(variable)
        address = Address(addr_spec=raw)
        if not address.username or not address.domain:
            raise ValueError(variable)
        message[header] = address
    message["Subject"] = f"{day} {NOTICE}"
    link = os.getenv("DI_EMAIL_CHAT_URL", "").strip()
    if link:
        parsed = urlsplit(link)
        if parsed.scheme != "https" or not parsed.hostname or any(c.isspace() for c in link):
            raise ValueError("DI_EMAIL_CHAT_URL")
    message.set_content(f"{day}（北京时间）{NOTICE}" + (f"\n{link}" if link else ""))
    return message


def _submit(db: sqlite3.Connection, key: tuple[str, str]) -> Status:
    """为日期和聊天目标尝试一次 SMTP 提交，返回可恢复状态，不记录服务器原文。"""
    message = _message(key[0])
    host = os.environ["DI_SMTP_HOST"].strip()
    port = int(os.environ["DI_SMTP_PORT"])
    username = os.environ["DI_SMTP_USERNAME"].strip()
    password = os.environ["DI_SMTP_PASSWORD"]
    if not host or not username or not password.strip() or not 1 <= port <= 65535:
        return Status.PENDING
    if os.environ["DI_SMTP_SECURITY"].strip().lower() != "ssl":
        return Status.PENDING

    with closing(smtplib.SMTP_SSL(
        host, port, timeout=SMTP_TIMEOUT_SECONDS, context=ssl.create_default_context(),
    )) as client:
        client.login(username, password)
        # 登录前中断可安全恢复。提交前先持久化待核实，防止并发发送或崩溃后重发。
        with db:
            claim = db.execute(
                "UPDATE luna_email SET state = ? WHERE report_date = ? AND target = ? AND state = ?",
                (Status.UNKNOWN.value, *key, Status.PENDING.value),
            )
        if not claim.rowcount:
            return _status(db, key)
        try:
            client.send_message(message)
        except (smtplib.SMTPSenderRefused, smtplib.SMTPRecipientsRefused) as exc:
            logging.warning("Luna SMTP 信封拒收 (%s)", type(exc).__name__)
            result = Status.PENDING
        except smtplib.SMTPDataError as exc:
            logging.warning("Luna SMTP DATA 响应码 %d", exc.smtp_code)
            result = Status.PENDING if 400 <= exc.smtp_code < 600 else Status.UNKNOWN
        except OSError:
            # DATA 可能已被接收，但最终回执在网络中丢失。
            return Status.UNKNOWN
        else:
            result = Status.SENT
        with db:
            db.execute(
                "UPDATE luna_email SET state = ? WHERE report_date = ? AND target = ?",
                (result.value, *key),
            )
        return result


def _status(db: sqlite3.Connection, key: tuple[str, str]) -> Status:
    """读取给定日期和目标已持久化的通知状态。"""
    row = db.execute(
        "SELECT state FROM luna_email WHERE report_date = ? AND target = ?", key,
    ).fetchone()
    return Status(row[0])


def notify_luna(database_path: Path, report_date: date, target: str) -> Status:
    """从独立连接核对已提交的送达记录，按北京日报日期和目标发送或恢复通知。"""
    if os.getenv("DI_EMAIL_ENABLED", "").strip().lower() not in {"true", "1"}:
        return Status.DISABLED
    key = (report_date.isoformat(), target)
    try:
        uri = database_path.resolve().as_uri() + "?mode=rw"
        with closing(sqlite3.connect(uri, uri=True)) as db:
            sent = db.execute(
                "SELECT 1 FROM report_deliveries WHERE report_date = ? AND target = ? AND state = 'sent'",
                key,
            ).fetchone()
            if not sent:
                return Status.UNCONFIRMED
            with db:
                db.execute(
                    "CREATE TABLE IF NOT EXISTS luna_email (report_date TEXT NOT NULL, "
                    "target TEXT NOT NULL, state TEXT NOT NULL, PRIMARY KEY (report_date, target))"
                )
                db.execute(
                    "INSERT INTO luna_email(report_date, target, state) VALUES (?, ?, ?) "
                    "ON CONFLICT(report_date, target) DO NOTHING",
                    (*key, Status.PENDING.value),
                )
            state = _status(db, key)
            if state != Status.PENDING:
                return state
            try:
                return _submit(db, key)
            except (KeyError, ValueError, OSError, MessageError) as exc:
                logging.warning("Luna 邮件配置或 SMTP 异常 (%s)", type(exc).__name__)
                # 配置、连接或认证失败时保留 pending。若已领取，沿用实际落盘状态。
                return _status(db, key)
    except (sqlite3.Error, OSError):
        return Status.STORAGE_ERROR
