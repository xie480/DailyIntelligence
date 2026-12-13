# GPT DOTS 与 Hermes 共用日报改造记录

## 目标

统一 GPT DOTS 与 Hermes 的日报实现，移除 Hermes 侧的 B 站采集和账号管理，保留既有采集、SQLite、推荐画像和投递状态能力。两种入口共用候选选择、分池配额、证据绑定、中文编辑、成品文件和幂等状态，只由各自工具负责搜索和消息展示。

## 现状问题

复现路径以 `2458012`（其父链含 `ab2b37c` 的无 B 站日报基线）为准。`cli._report` 仅在传入 Luna 专用目标时走 `select_edition`；普通 Hermes 报告走 `RecommendationEngine.recommend(limit=args.limit)`，默认 `--limit=15`，随后才调用 `DailyReportRenderer.select_rendered_items`。推荐引擎把候选先限制到最多 500 条再按统一分数排序，日报入口没有按项目/新闻分别预筛；Renderer 的 `select_rendered_items` 又受同一个总限额限制，并对 GitHub 热点/有趣项目分别封顶 6/4、AI/Agent 新闻分别封顶 5/5。结果是新闻在项目已经用掉全局 15 个候选名额时就被截掉；栏目上限只能删减已选条目，无法把新闻补回来。此前导入了 4 条已核实新闻仍输出 9 个项目、新闻为空，故根因在“全局候选截断后再分栏”，并非新闻栏目自己的名额太小。新日报调用 `recommend(item_type=..., limit=None)` 分开取得候选，再分别去重、排序和分配 10 个项目/10 条新闻名额。

## 改造

- 所有 `report` 命令现在共用 `edition.select_edition`、`save_edition` 和 `ReportDeliveryStore`，不再按 Hermes/GPT DOTS 选不同渲染器。
- GitHub 项目和 news 分别取完整候选、去重、排序和分配 10 个名额；YouTube 独立成栏。候选不足时输出真实数量和缺口。
- 新增通用参数 `--run-start`、`--draft`、`--edits`、`--target` 和 `delivery`，旧 `--luna-*` CLI 名称只保留兼容别名。
- 事实底稿、中文阅读版和 QQ 版分别保存为 `report.raw.json`、`report.zh-CN.md`、`report.qq.md`。验证失败时保留原稿并标记编辑失败。Hermes Skill 也调用同一编辑流程，最终展示完整中文内容并附中文文件。
- 去掉 B 站 URL 解析、采集器、动态订阅、Cookie、CLI 平台选项和风控模块。SQLite 初始化迁移暂停旧 B 站账号并保留历史；YouTube 账号与检查点继续工作。
- 旧 `luna_reports` 通过迁移并入通用 `report_deliveries`。同一日期与目标重试读取原版本。
- 来源只标日期而未给时分的新闻不能证明属于最近 24 小时；只允许在可确认的 72 小时日历边界内作为近期补读，并保留原始日期。

## 影响范围与风险

采集、SQLite、去重、画像和状态机继续复用。旧 Hermes 手工调用的报告路径和创作者管理 Skill 需要更新到新的通用参数与 YouTube-only 描述。未连接生产 SQLite，也未读取、复制或打印任何 Token；未改 Hermes/QQ 配置，未启用定时任务。

## 验证

在 D 盘隔离目录执行 `python -m unittest discover -s tests -v`，138 项全部通过。测试覆盖 510 个项目与新闻独立分配、跨源去重、时间窗口、限流、编辑失败、重试、旧数据迁移和 Hermes 共用入口。离线验收样刊位于 `D:\Codex\daily-intelligence-acceptance\2026-12-12\reports\gpt-dots\acceptance\2026-12-12`。项目 10 个，24 小时新闻 9 条，缺 1 条。另列补读 8 条，未配置 YouTube 订阅。Fake HTTP 与离线 SQLite 不代表真实网络、GPT DOTS/Hermes Skill 加载或聊天投递已通过。
