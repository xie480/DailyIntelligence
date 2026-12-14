"""Luna 的送达后通知。仅供云端在聊天回执和账本提交后调用。"""

from collections.abc import Mapping
from contextlib import closing
from datetime import date
from email.errors import MessageError
from email.headerregistry import Address
from enum import Enum
from http.client import HTTPException, HTTPSConnection
from http import HTTPStatus
import json
import logging
from pathlib import Path
import sqlite3
import ssl
from urllib.parse import urlsplit

from .config import DotEnvError, load_project_settings


BREVO_HOST = "api.brevo.com"
BREVO_PATH = "/v3/smtp/email"
HTTP_TIMEOUT_SECONDS = 15
NOTICE = "日报已发布到 Luna"
REJECTED = {
    HTTPStatus.BAD_REQUEST, HTTPStatus.UNAUTHORIZED, HTTPStatus.FORBIDDEN,
    HTTPStatus.NOT_FOUND, HTTPStatus.METHOD_NOT_ALLOWED, HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
    HTTPStatus.UNSUPPORTED_MEDIA_TYPE, HTTPStatus.UNPROCESSABLE_ENTITY, HTTPStatus.TOO_MANY_REQUESTS,
}


class Status(str, Enum):
    """区分邮件持久状态、跳过原因和通知存储故障。"""

    DISABLED = "disabled"
    UNCONFIRMED = "unconfirmed"
    PENDING = "pending"
    UNKNOWN = "unknown"
    SENT = "sent"
    STORAGE_ERROR = "storage_error"


def _address(raw: str) -> str:
    """解析单个邮箱地址，缺少用户名或域名时拒绝提交。"""
    if not raw.strip():
        raise ValueError("邮箱为空")
    address = Address(addr_spec=raw.strip())
    if not address.username or not address.domain:
        raise ValueError("邮箱不完整")
    return address.addr_spec


def _message(day: str, settings: Mapping[str, str]) -> bytes:
    """从北京日报日期和配置构造纯文本 JSON，拒绝无效的会话链接。"""
    link = settings.get("DI_EMAIL_CHAT_URL", "").strip()
    if link:
        parsed = urlsplit(link)
        if parsed.scheme != "https" or not parsed.hostname or any(c.isspace() for c in link):
            raise ValueError("DI_EMAIL_CHAT_URL")
    message = {
        "sender": {"email": _address(settings["DI_EMAIL_FROM"])},
        "to": [{"email": _address(settings["DI_EMAIL_TO"])}],
        "subject": f"{day} {NOTICE}",
        "textContent": f"{day}（北京时间）{NOTICE}" + (f"\n{link}" if link else ""),
    }
    return json.dumps(message, ensure_ascii=False).encode("utf-8")


def _post(body: bytes, api_key: str) -> Status:
    """向固定 Brevo 主机提交一次通知，只有明确拒绝才允许恢复重试。"""
    headers = {"api-key": api_key, "Content-Type": "application/json", "Accept": "application/json"}
    # 使用直连客户端，避免重定向时把密钥交给其他主机。
    try:
        with closing(HTTPSConnection(
            BREVO_HOST, timeout=HTTP_TIMEOUT_SECONDS, context=ssl.create_default_context(),
        )) as client:
            client.request("POST", BREVO_PATH, body=body, headers=headers)
            with client.getresponse() as response:
                if response.status != HTTPStatus.CREATED:
                    logging.warning("Luna Brevo HTTP %d", response.status)
                    return Status.PENDING if response.status in REJECTED else Status.UNKNOWN
                payload = json.loads(response.read())
    except (HTTPException, OSError, ValueError) as exc:
        logging.warning("Luna Brevo 请求结果待核实 (%s)", type(exc).__name__)
        return Status.UNKNOWN
    message_id = payload.get("messageId") if isinstance(payload, dict) else None
    if isinstance(message_id, str) and message_id.strip():
        return Status.SENT
    return Status.UNKNOWN


def _submit(db: sqlite3.Connection, key: tuple[str, str], settings: Mapping[str, str]) -> Status:
    """为指定日期和目标领取一次发送资格，保存结果并返回通知状态。"""
    body = _message(key[0], settings)
    api_key = settings["DI_EMAIL_BREVO_API_KEY"].strip()
    if not api_key or not api_key.isascii() or any(c.isspace() for c in api_key):
        return Status.PENDING

    # 网络请求前先提交 unknown。并发调用或进程中断都不能再次提交同一封邮件。
    with db:
        claim = db.execute(
            "UPDATE luna_email SET state = ? WHERE report_date = ? AND target = ? AND state = ?",
            (Status.UNKNOWN.value, *key, Status.PENDING.value),
        )
    if not claim.rowcount:
        return _status(db, key)
    result = _post(body, api_key)
    if result != Status.UNKNOWN:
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
    try:
        settings = load_project_settings().variables
    except DotEnvError:
        logging.warning("Luna 邮件配置文件无法解析或读取")
        return Status.PENDING
    if settings.get("DI_EMAIL_ENABLED", "").strip().lower() not in {"true", "1"}:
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
                return _submit(db, key, settings)
            except (KeyError, ValueError, MessageError) as exc:
                logging.warning("Luna 邮件配置异常 (%s)", type(exc).__name__)
                return _status(db, key)
    except (sqlite3.Error, OSError):
        return Status.STORAGE_ERROR
