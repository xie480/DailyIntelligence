# Luna 日报送达后的邮件通知

本地基线为 3f28ee2。只有 Luna 云端运行进程需要配置邮件。默认关闭，无需本机常开、ChatGPT 完成邮件或额外 Python 包。仓库未包含云端 run.py，以下调用示例需要映射到真实回执字段。

## 部署前先验证网络

在实际跑日报的云端容器或主机内执行。此命令只建立 TCP 和 TLS 连接，校验证书与主机名，不读取邮箱配置、不登录、不发信。

```bash
python - <<'PY'
import socket
import ssl

host = "smtp.163.com"
with socket.create_connection((host, 465), timeout=15) as sock:
    with ssl.create_default_context().wrap_socket(sock, server_hostname=host) as tls:
        print("TLS OK", tls.version())
PY
```

连接失败时保留错误类别，检查出口策略和证书链。不要关闭验证或切换服务。握手通过只说明网络和证书可用，无法证明授权码有效或网易会接收邮件。

## 配置云端进程

在发件账号启用 SMTP，生成客户端授权码。通过运行平台的环境变量和密钥管理注入配置。模块只读取进程环境，不加载 .env。发件账号和收件邮箱分别填写。

| 变量 | 163 示例或用途 |
| --- | --- |
| DI_EMAIL_ENABLED | 默认关闭。接线验证后设为 true 或 1 |
| DI_EMAIL_TO | 接收提醒的单个邮箱 |
| DI_EMAIL_FROM | 发件邮箱 |
| DI_SMTP_HOST | smtp.163.com |
| DI_SMTP_PORT | 465 |
| DI_SMTP_SECURITY | ssl，仅支持连接时直接建立 TLS |
| DI_SMTP_USERNAME | 发件邮箱完整地址 |
| DI_SMTP_PASSWORD | 发件账号客户端授权码，禁止使用网页登录密码 |
| DI_EMAIL_CHAT_URL | 可选，当前会话的 HTTPS 链接，不含凭证 |

## run.py 接线位置

report 只生成成稿。ReportDeliveryStore.transition 在事务内更新 report_deliveries，返回后才可从独立连接看到 sent。若云端还维护截稿或投递账本，等最后一笔提交成功再调用。不要挂到通用 delivery、report、采集或定时启动入口。

把下面的代码放到 Luna 的送达成功分支和已送达恢复分支，置于日报重试范围之外。三个布尔值必须来自同一日期和目标的真实回执与提交结果。恢复时从持久记录还原，缺失时先核对聊天。不要把附件生成、上传请求发出或任务正常退出当作回执。

```python
from deployment.luna_email_hook import after_luna_delivery

email_state = after_luna_delivery(
    paths.database_path,
    report_date,
    target,
    body_confirmed=body_confirmed,
    attachment_confirmed=attachment_confirmed,
    ledger_committed=ledger_committed,
)
```

传入持久化的 database/intelligence.db 路径（Path）、北京时间日报日期（date，跨日补发沿用原日期）和稳定的聊天目标字符串。连接必须能读取该库中同键的 report_deliveries 记录（state 为 sent）并写入独立的 luna_email 表。若云端只用外部账本，需先按实际结构适配送达查询，不能伪造 sent。调用结果只用于通知监控，保留原日报成功返回值。

## 恢复和排查

用同一持久库、日期和目标重新调用上述函数即可单独恢复邮件。即使在账本提交后、创建邮件记录前中断，也可从已确认分支进入。不要重跑日报、重发聊天消息或更新截稿时间。不要扫描所有历史 sent 记录补发。

| 结果 | 处理 |
| --- | --- |
| disabled / unconfirmed | 未启用或回执不全，不发信 |
| pending | 配置缺失、连接或认证失败、明确拒收。修正后仅重试通知 |
| unknown | 已领取发送资格，可能仍在发送或最终响应丢失。禁止自动重发 |
| sent | SMTP 已接受，不能据此断言已进收件箱。重复调用跳过 |
| storage_error / notification_error | 检查库路径、表结构、权限与日志，核实原状态后再恢复 |

提交邮件前先把 pending 原子改成 unknown，网络操作不持有写事务。进程中断时宁可保留待核实，也不猜测是否送达。确认没有发送进程后，依据服务端记录核实。仅在确认未接受时将该日期和目标的 unknown 改回 pending，确认接受则改为 sent，证据不足保持原状。收件箱暂时看不到邮件不足以判定拒收。

邮件只包含日期、日报已发到 Luna 和可选链接。日志只记录状态、异常类型或 SMTP 响应码。不要输出邮件会话调试内容。

## 本地验证

Python 3.13.7 下运行 python -B -m unittest discover -s tests，145 项通过。7 项通知测试使用临时 SQLite 与假 SMTP，覆盖关闭、缺配置、未提交、重复调用、拒收重试、超时、回执缺失与异常隔离。未连接云端、登录邮箱或发送真实邮件。
