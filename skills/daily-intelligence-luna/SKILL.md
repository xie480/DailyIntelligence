---
name: daily-intelligence-luna
description: 为当前 ChatGPT 私聊生成、发送或重试 DailyIntelligence Luna 日报。用联网搜索核实新闻原文和日期，调用项目 Python CLI 生成报告，并通过当前对话交付。
---

# DailyIntelligence Luna

使用已部署的 DailyIntelligence 仓库、独立数据目录、IANA 时区和当前私聊的稳定标识。每条 CLI 命令显式传入 `--data-dir` 和 `--timezone`。同一聊天和日期始终使用相同的 `--luna-target`。目标来自当前聊天或部署时绑定的唯一别名。缺少 CLI、存储或明确的聊天目标时，说明缺失的运行条件。

创作者更新仅跟踪 YouTube。不搜索或采集 B 站视频和动态，也不在润色或投递时补入 B 站创作者栏目。

## 首次生成日报

1. 用配置时区确定日报日期。调用 `luna-delivery --date DATE --luna-target TARGET` 查询有无现成报告。已有报告时直接进入投递步骤。仅当返回 `LUNA_REPORT_NOT_FOUND` 才进入首次生成。其他异常或显示生成中时，检查本地状态。
2. 从运行宿主的时钟取得带 UTC 偏移的 ISO 8601 时间 `START`，保留原字符串。运行 `collect-github` 和 `collect-rss`。单个采集失败时继续，并在日报中保留其状态。
3. 用 Luna 的搜索工具分别查 AI、Agent、软件开发。打开原文，核对标题、来源、首发时间与可确认的事件时间。窗口从 `START - 24 小时` 到本次核实完成时。只有日期、且无法确定在窗口内的条目，标为时间待核实。保留证据链接和推荐理由，按实际可核实的数量交付。
4. 参考仓库的 [handoff 示例](../../config/hermes-handoff.example.json) 写本次独立 UTF-8 JSON。保留 schema 1.0 和三个领域，将实际核实完成时间填写到 `generated_at`，将原始 `START` 填到 `collection_stats.luna_run_started_at`，并使用配置的 `timezone` 和 `window_hours: 24`。成功且有原文的领域填 `success`，仅部分覆盖填 `partial`，执行成功但无结果填 `empty`。按实际失败原因用 `unavailable`、`network_error`、`page_unavailable`、`time_unverified` 或 `low_confidence`，未执行填 `not_run`。失败和空结果可写没有新闻的当次交接。示例数据、昨天的交接和未核实内容不得填入。
5. 执行 `import-handoff --file PATH --luna-run-start START`，检查退出码。然后执行 `report --json --luna-run-start START --luna-target TARGET`。交接校验失败时仍可生成报告，并说明本次搜索缺口。确认报告命令退出码为零且 JSON 的 `ok` 为真，再从本次 JSON 返回的 `report_path` 读取 UTF-8 正文。报告路径以返回值为准。

## 投递与重试

- `ready` 或确认失败的 `failed` 可以投递。从查询或本次 `report --json` 的 `report_path` 读取已保存正文，然后执行 `luna-delivery --date DATE --luna-target TARGET --state sending`。仅在命令成功后，通过当前 ChatGPT 私聊回复报告正文。保留来源、日期、推荐理由、采集缺口和历史补采标记。
- 实际投递有可靠成功回执时写入 `--state sent`，可靠确认未送达时写入 `--state failed`。普通聊天回复如果没有可读取的送达回执，保持 `sending`。报告落盘和消息送达分别确认。
- 遇到 `sending`，先查同一聊天中对应日期的投递记录。确认已送达就记录 `sent`，确认未送达才记录 `failed` 并重新领取发送资格。无法确认时保持原状态。遇到 `sent` 直接结束。本地状态表示记录到的投递结果。
- 同日同目标重试可执行 `report --json --date DATE --luna-target TARGET` 取回已有正文路径。已保存的日报在重试时复用。交付目标限当前私聊，定时调度由部署者单独决定。

独立数据目录、备份和切换步骤见 [Luna 部署说明](../../deployment/LUNA_INSTALL.md)。
