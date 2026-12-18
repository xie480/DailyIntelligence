# Luna 09:00 定时场次早醒处理

## 背景与范围

2026-12-18 的事故记录显示，Luna 定时任务已在北京时间 08:59 触发。云端包装脚本的 `begin` 分支因执行器尚未到 09:00 返回 `{"skip": true}`，调用方把它视为正常结束，因而没有采集、投递或重试。此段事故过程来自用户提供的云端运行证据，本地仓库没有对应脚本可独立复核。

本地仓库负责 Daily Intelligence Python CLI 和 SQLite 报告状态，不包含云端包装脚本或调度器。修复为 CLI 增加显式计划场次参数，让外部定时调用能安全处理早醒；不创建或修改生产排程。

## 本地调用链与修改

本地入口为 `daily_intelligence/__main__.py`，再进入 `daily_intelligence.cli.main` 和 `_report`。仓库没有 `run.py`；`docs/maintenance/daily-intelligence/2026-12-14-luna-email.md` 也记录了云端 `run.py` 不在仓库中。README 与架构文档说明项目不包含定时任务。

`report` 新增 `--scheduled-for`，要求 ISO 8601 时间包含时区，且换算到显式业务时区后为 09:00：

1. 早于计划时间时循环等待到计划时刻；09:00 准点或迟到时直接继续。
2. 计划时刻决定日报场次日期，等待结束后的实际时钟固定 `window_end`。迟到补跑不会把采集截止点倒退到计划时刻。
3. 不带 `--scheduled-for` 的手动 `report` 不经过定时等待逻辑，原有显式调用行为不变。
4. 如果传入 `--date`，它必须和计划日期一致。计划时间若缺少时区、不是业务时区 09:00，或来自尚未到达的本地日期，命令返回失败，不产生成功型 skip。

命令示例：

```bash
python -m daily_intelligence \
  --data-dir "$DAILY_INTELLIGENCE_DATA" \
  --timezone "Asia/Shanghai" \
  report \
  --scheduled-for "2026-12-18T09:00:00+08:00" \
  --target "$STABLE_TARGET" \
  --json
```

外部包装脚本仍需在定时调用时提供可信的 `scheduled_for`，并在等待完成后记录本轮实际 `RUN_START`。手动路径不能附带定时标记。采集窗口的起点、聊天分段补发和云端送达账本由缺失的包装/投递层管理，本地 CLI 不实现聊天发送，也不能验证附件在目标会话中完整可见。

## 幂等与恢复边界

本地 `ReportDeliveryStore` 仍以 `(report_date, target)` 为唯一键。已保存报告在重试时复用；状态不明的 `sending` 不允许再次领取；`sent` 后不能再次转回 `sending`。这保证报告成品和本地投递状态可恢复，但分段级发送回执与云端账本提交仍需包装脚本根据实际消息回执处理。

对于云端接线，应保留以下次序：按计划时间识别场次；等待后记录实际启动时刻；优先读取待投递成品和已送达状态；仅补缺失段落；确认完整正文和附件在会话中可见后再提交送达账本。账本截止点只在实际确认送达后推进。

## 隔离验证

- `tests.test_scheduling` 使用可控时钟验证 08:59:47 等待 13 秒、09:00:00 不等待、09:05 延迟触发保留计划日期并返回实际启动点，以及无时区、错误时刻和未来日期拒绝。
- `tests.test_shared_report` 的新用例通过 CLI 验证早醒后 `CreatorUpdatesService.collect` 收到 09:00 截止点，09:00 正常启动不等待，迟到触发收到 09:05 截止点；未带计划时间的手动调用不进入等待分支。
- 同一测试组验证已有 `ready` 稿件被复用、`sent` 后不重新生成且不能再次领取发送状态。
- `python -B -m unittest discover -s tests -q`：156 项通过，退出码为 0。
- 所有验证使用临时 SQLite、离线夹具和模拟时钟。未连接 GitHub、SMTP、聊天渠道或生产账本，没有发送真实消息。
- 云端 `run.py` 未在本地仓库，故分段补发、附件可见回执、云端采集起点及账本提交只能在后续接线时验证。
