# Luna 日报送达后的 Brevo 邮件通知

只在云端运行日报的进程配置。通知默认关闭，163 只负责收件。沿用原有聊天目标、持久库和 09:00 排程，不需要本机或 Codex 常驻。

## 切换前准备

1. 在 Brevo 确认使用 [Free 方案](https://help.brevo.com/hc/en-us/articles/208580669-FAQs-What-are-the-limits-of-the-Free-plan)，无需开通付费功能。免费版每日限额 300 封，可能排队，并带有 Brevo 品牌标识。不要因为暂未收到就再次提交。
2. 进入 Settings → Senders, Domains, IPs → Senders → Add a sender，填写显示名和发件邮箱。按提示在发件邮箱接收并输入验证码，确认显示已验证。已认证域名下的地址可能自动验证。详见 [Sender 设置](https://help.brevo.com/hc/en-us/articles/208836149-Create-a-new-sender-From-name-and-From-email)。
3. 在 Settings → SMTP & API → API Keys & MCP 生成项目专用的 [API Key](https://help.brevo.com/hc/en-us/articles/209467485-Create-and-manage-your-API-keys)，如可选权限，只授予发送事务邮件所需权限。直接保存到云端密钥管理。不要使用 SMTP Key 或网易授权码，不要在命令、日志或聊天里粘贴密钥。
4. 先关闭邮件开关，部署新版 daily_intelligence/luna_email.py，保留原 hook 和持久化数据库。确认旧进程已退出，避免两种发信方式同时运行。删除旧 DI_SMTP_* 注入。代码不会回退到 SMTP。

项目根目录的私有 .env 由 load_project_settings 解析，同名进程变量优先。云端只需同步下列 DI_EMAIL_ 配置，注意清除会覆盖 .env 的旧值。不要上传本机整份 .env。

| 变量 | 云端值 |
| --- | --- |
| DI_EMAIL_ENABLED | 先设 false，检查完成后设 true 或 1 |
| DI_EMAIL_TO | 私有 .env 中的单个 163 收件地址 |
| DI_EMAIL_FROM | 与 Brevo 已验证 Sender 完全一致的邮箱地址 |
| DI_EMAIL_BREVO_API_KEY | 由密钥管理注入的 API Key |
| DI_EMAIL_CHAT_URL | 可选，当前会话的 HTTPS 链接，不带访问凭证 |

## 单独检查 HTTPS，不发邮件

在运行日报的云端容器内执行，不带密钥，不打印响应体。该命令使用与模块相同的 Python TLS 信任配置。

```bash
python - <<'PY'
from contextlib import closing
from http.client import HTTPSConnection
import ssl

with closing(HTTPSConnection("api.brevo.com", timeout=15, context=ssl.create_default_context())) as client:
    client.request("GET", "/v3/account")
    with client.getresponse() as response:
        print("HTTP", response.status)
PY
```

未认证请求通常返回 401，说明 HTTPS 已连通。出现 403 时还需检查出口或访问限制。DNS、连接超时或证书错误应先排查云端 443 出口和证书链。不要关闭证书校验。此检查不能验证密钥、Sender 或收件效果。

## run.py 接线位置

report 只生成成稿。ReportDeliveryStore.transition 在事务内更新 report_deliveries，返回后才可从独立连接看到 sent。若云端还维护截稿或投递账本，等最后一笔提交成功再调用。不要挂到通用 delivery、report、采集或定时启动入口。

生产 run.py 不在仓库内。已有下列调用时无需重复添加。若尚未接入，把调用放到 Luna 的送达成功分支和已送达恢复分支，置于日报重试范围之外。三个布尔值必须来自同一日期和目标的真实回执与提交结果。恢复时从持久记录还原，缺失时先核对聊天。不要把附件生成、上传请求发出或任务正常退出当作回执。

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

## 验证 163 实际收件

确认云端加载新配置后开启邮件，按平台方式刷新运行进程。保持原排程，等待下一期正常送达。只检查该期 hook 返回值和同键的 luna_email 记录。然后在 Brevo 的事务邮件日志按收件地址、时间和主题查看处理结果，最后进入 163 网页邮箱检查收件箱及垃圾邮件。核对日期、短通知和可选链接，确认无日报正文和附件。

如果需要提前单独验收，在获得真实发信授权后，可用 Brevo 后台的模板测试发送功能，选择同一已验证 Sender 和 163 地址，发送一封明确标注为测试的纯文本邮件。此项只验证收件链路，不验证项目密钥或 hook。不要伪造生产回执、重播历史日报或修改截稿时间。

## 恢复和排查

程序按 [Brevo 事务邮件协议](https://developers.brevo.com/reference/send-transac-email) 向固定主机提交一次 POST /v3/smtp/email，使用 api-key 和 JSON，网络超时 15 秒。日志只记录状态、异常类型或 HTTP 状态码。保留现有表结构，messageId 只用于判定受理，不另存原始响应。

| 状态 | 含义与操作 |
| --- | --- |
| disabled / unconfirmed | 未启用或回执不全，不发信 |
| pending | 配置缺失或明确被拒，例如 401、403、429。修正凭证、权限或等待限流解除后，仅对当前任务重新调用 hook |
| unknown | 正在提交，或超时、断连、5xx、响应损坏、缺少有效 messageId。停止重试，先核对服务端日志 |
| sent | 新版仅在 HTTP 201 且 messageId 为非空字符串时记录。表示 Brevo 已受理，163 实收需另查 |
| storage_error / notification_error | 核对持久库路径、权限和原状态。保留日报成功结果 |

请求前先把 pending 原子更新为 unknown，避免并发或中断后重复提交。确认发送进程已结束、服务端确实未受理后，才可将该日期和目标的 unknown 改回 pending。若已受理则核实后记为 sent，证据不足保持原状。旧 SMTP 的 sent 和 unknown 记录继续生效。切换时不扫描或补发历史记录，不重跑日报、不重发聊天。

## 本地验证

基线 8773c36。12 项 Luna 通知测试使用模拟 HTTPS 和临时 SQLite，覆盖配置读取、送达回执、请求内容、重复调用、限流、超时、断连、响应异常和失败隔离。全量 python -B -m unittest discover -s tests 共 150 项通过。本地没有调用真实发信接口，云端连通性和 163 收件仍待部署后验证。
