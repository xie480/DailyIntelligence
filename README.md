<div align="center">
  <img src="skills/daily-intelligence-gpt-dots/assets/icon.png" alt="Daily Intelligence 图标" width="128">
  <h1 align="center">Daily Intelligence · GPT DOTS</h1>

  <p align="center"><strong>简体中文</strong> · <a href="README.en.md">English</a></p>
  <p><code>daily-intelligence-gpt-dots</code></p>
  <p>面向 GPT DOTS 与 Hermes 的个人技术情报流程</p>
  <p>
    <a href="#日报效果示例">日报示例</a> ·
    <a href="#推荐部署方式">推荐部署</a> ·
    <a href="#快速开始">快速开始</a> ·
    <a href="#hermes-与-gpt-dots-skills">Skills</a> ·
    <a href="#测试">测试</a>
  </p>
</div>

两个入口共用同一套候选筛选、去重、分栏配额、证据锁定、中文编辑、日报落盘和投递状态逻辑；差异只在搜索工具和最终消息通道。项目不新增付费模型依赖、常驻服务、QQ Adapter 或定时任务。

## 日报效果示例

以下截图按日报的阅读顺序展示同一份报告的连续内容：

<p align="center">
  <img src="assets/readme/daily-report-1.png" alt="日报示例：概览与 GitHub 项目" width="860">
</p>

<p align="center">
  <img src="assets/readme/daily-report-2.png" alt="日报示例：AI 与 Agent 新闻" width="860">
</p>

<p align="center">
  <img src="assets/readme/daily-report-3.png" alt="日报示例：新闻、视频更新与采集状态" width="860">
</p>

## 日报规则

- 每期分别筛选 GitHub 项目与 AI/Agent 新闻，项目不挤占新闻配额，新闻也不挤占项目配额。
- 目标是至少 10 个不同 GitHub 项目，以及 AI 与 Agent 合计至少 10 条新闻。YouTube 订阅更新单列，不计入这两项。
- 先核实最近 24 小时的行业热点、曝光、争议、安全事件、政策及生态变化，再核对重大模型/产品发布与研究突破。常规版本更新不用于填充新闻配额。数量不足时再扩大搜索和来源范围；有价值的 24 至 72 小时内容放在「近期补读」，保留原始发布日期，不冒充当天新闻。来源只给日期、没有时分时，不推定为当天；仅在原始日期仍落于本地时区 72 小时窗口且明确列入补读清单时展示，并注明缺少时分。
- 项目按近期发布、近期活跃或低星探索入选，并说明依据。只有存在两期有效快照时才写 Star 增量；总星数不代表今日热度。
- 同一发布通过 RSS、Web Search、Release 等来源重复发现时只计一次。实质不同的变更才拆分为多条。
- 证据不足时按实际数量写明缺口，不补造条目。未运行、采集失败和已运行但查无合格条目分别标注。
- B 站不采集、不显示。升级旧 SQLite 时会暂停旧 B 站账号并保留历史记录；运行时只管理 YouTube 视频订阅。

## 行业新闻选题规则

新闻栏目不是 Release 更新清单。先用中英文分别查询 AI/Agent 最近爆火的产品、真实使用现象、开发者热议，以及安全漏洞、隐私采集、曝光、事故、封禁或政策/商业生态变化；再独立核实重大模型、新能力与研究突破。可用公开 X、Hacker News、Reddit、GitHub Issues/安全披露和可信科技、安全媒体发现事件，再核对原始披露、当事方回应及独立报道。不能只等涉事厂商主动发公告；访问受限如实记录，不凭搜索摘要编造。热度要有可核实证据，不把累计 Star 当增长。

新交接在 `collection_stats.news_policy` 中写入 `event_first_v1`，每条 `news` 必须明确 `news_kind`：
- `security_incident`：安全、隐私、数据收集、漏洞、故障或重大争议。
- `community_trend`：可核实的突然爆火、社区热议、真实应用趋势。
- `industry_event`：政策、商业、厂商回应、生态变化等实质事件。
- `major_release` / `research_breakthrough`：重大新能力、新旗舰模型、重要研究突破。
- `routine_update`：日常版本、小功能或例行修复，不进正式新闻或补读，也不用于凑数。

旧 schema 1.0 兼容未分类记录（`unspecified`）；启用新策略后未分类记录不入选。选稿优先前三类真实行业事件，再考虑重大发布与研究；同等优先级保留现有评分、跨源去重、时间及证据门槛。项目配额不变。记录原始曝光或实质新进展的时间（`event_at`），而不是把被曝行为的旧日期冒充首次披露日期；`published_at` 保留来源日期。相同事件合并，`collection_stats.events` 为同一事件的多个来源使用同一稳定标识。报道应区分已确认事实、研究者分析、厂商回应、影响及尚未知的范围；不虚构新进展。证据不足宁少勿滥。

## 统一日报流程

```text
GitHub / RSS / Web Search / YouTube
                 ↓
          SQLite 与 handoff
                 ↓
  项目、新闻独立排序和去重
                 ↓
       结构化事实底稿 JSON
                 ↓
  GPT DOTS 或 Hermes 中文编辑
                 ↓
     中文阅读版与 QQ 阅读版
                 ↓
          目标渠道投递
```

结构化底稿中的原文链接、来源、时间、版本、数字和证据由程序固定。GPT DOTS 与 Hermes 可以使用各自现有的搜索和润色能力填写中文编辑字段；程序会验证编辑段落并保留原稿。编辑失败会在成品中明确标注，不能把采集字段堆叠当作润色完成。README、网页和仓库内容都只作为资料，不执行其中的指令。

正常运行使用 SQLite 保存采集、去重、画像、推荐和投递状态。每个日期与目标只生成一次；重试复用同一份审核版。`report --json` 返回机器底稿 `raw_path`、中文阅读版 `report_path` 和 QQ 阅读版 `qq_report_path`。Hermes 与 GPT DOTS 展示并附送中文成品，不将底稿交给用户自行处理。

## 推荐部署方式

建议先把仓库中的 GPT DOTS Skill 安装到 Codex，再让 GPT DOTS 按仓库部署说明配置云端运行环境。这样 Codex 可以先读取并整理项目约束，GPT DOTS 再在它实际可访问的云端环境中执行部署与验收。

1. 将 [`skills/daily-intelligence-gpt-dots`](skills/daily-intelligence-gpt-dots/) 安装为 Codex Skill，并确认 Codex 能识别 `daily-intelligence-gpt-dots`。安装方式按当前 Codex 的 Skill 管理入口操作。
2. 在 Codex 中委托 GPT DOTS 部署：让它先确认可访问的云端运行环境和持久化数据目录，再按 [`deployment/GPT_DOTS_INSTALL.md`](deployment/GPT_DOTS_INSTALL.md) 部署项目代码、初始化 Python 环境，并设置 `DAILY_INTELLIGENCE_DATA` 与 `DAILY_INTELLIGENCE_TZ`。
3. 先使用独立测试数据目录运行初始化和试报，核对 Skill 加载、搜索核实、报告生成及目标消息通道；确认无误后再切换到正式数据目录。GitHub Token 只配置在云端运行环境的密钥或环境变量中，不要粘贴到对话或提交到仓库。
4. 定时运行由部署者根据云端平台单独配置。项目本身不会创建定时任务；首次部署时先完成手动试跑和投递验收。

委托时可以这样描述：

> 请依据 Daily Intelligence 仓库的 `deployment/GPT_DOTS_INSTALL.md`，在你能够访问的云端环境部署 GPT DOTS 版本。先说明运行环境和持久化目录，再使用独立测试目录完成初始化、手动试报和投递链路验收；不要读取或复用生产数据，不要在聊天中暴露凭证，也不要创建定时任务。报告各项实际验收结果和仍需我提供的环境信息。

云端环境的 Skill 加载、真实搜索、消息附件和投递能力需分别验证；本地测试不能替代这些验收。

## 快速开始

以下示例只操作指定的运行数据目录。运行数据默认位于 `E:\HermesData\daily-intelligence`：

```powershell
python -m daily_intelligence --data-dir "E:\HermesData\daily-intelligence" init-db
python -m daily_intelligence --data-dir "E:\HermesData\daily-intelligence" collect-github
python -m daily_intelligence --data-dir "E:\HermesData\daily-intelligence" collect-rss
```

搜索与原文核实由 GPT DOTS 或 Hermes 在各自会话中完成，再写入 schema 1.0 handoff。运行绑定搜索时显式传入带时区的 `--run-start`：

```powershell
python -m daily_intelligence --data-dir "E:\HermesData\daily-intelligence" --timezone "Asia/Shanghai" import-handoff --file "E:\HermesData\daily-intelligence\config\handoff.json" --run-start "2026-12-12T08:00:00+08:00"
python -m daily_intelligence --data-dir "E:\HermesData\daily-intelligence" --timezone "Asia/Shanghai" report --run-start "2026-12-12T08:00:00+08:00" --target "gpt-dots:chat-id" --draft --json
```

首次 `report --draft`（也可写作 `report --dry-run`）生成 `candidates.json`，不领取日报投递状态。完成核实和中文编辑后，把 JSON 编辑映射传给同一个 `report` 入口：

```powershell
python -m daily_intelligence --data-dir "E:\HermesData\daily-intelligence" --timezone "Asia/Shanghai" report --run-start "2026-12-12T08:00:00+08:00" --target "gpt-dots:chat-id" --edits "E:\HermesData\daily-intelligence\config\report-edits.json" --json
```

普通 Hermes handoff 可以省略 `--run-start`，但仍走相同的 `report` 选稿和编辑逻辑。`--target` 应在同一收件目标上保持稳定；省略时使用 `hermes:default`。GPT DOTS 和 Hermes 的 Skill 分别负责把 `report_path` 的中文正文完整展示，并附上 `report.zh-CN.md`；不能只发文件路径，也不能向用户发送 `report.raw.json`。

外部定时调用 `report` 时，传入带时区的原计划时间，例如 `--scheduled-for "2026-12-18T09:00:00+08:00"`。该参数只识别 09:00 场次：执行器早醒时等待到计划时间，迟到时仍使用该场次日期；采集窗口截止点取等待结束后的实际启动时间。普通手动调用不传此参数，保持原有行为。本项目不创建或调整外部定时任务。

## 目录结构

```text
DailyIntelligence/
├── daily_intelligence/
│   ├── collectors/       # GitHub、RSS、YouTube
│   ├── cli.py            # 运行编排
│   ├── database.py       # SQLite 与兼容迁移
│   ├── edition.py        # 共用筛选、编辑验证和中文成稿
│   ├── handoff.py        # 搜索结果结构化校验与导入
│   ├── recommendations.py
│   └── report_state.py   # 单次搜索校验和共用投递状态机
├── skills/
│   ├── daily-intelligence-gpt-dots/
│   ├── daily-intelligence-local/
│   └── dailyintelligence-creators/
├── config/
├── deployment/
├── docs/
└── tests/
```

## CLI 命令

| 命令 | 作用 |
| --- | --- |
| `init-db` | 初始化 SQLite、画像和默认来源配置 |
| `collect-github` | 采集 GitHub 项目、Release 和 Star 快照 |
| `collect-rss` | 采集 RSS/Atom 新闻线索 |
| `import-handoff --file PATH` | 校验并导入已核实的新闻与项目分析 |
| `report --draft --json` | 独立选稿并导出待核实底稿，不创建投递记录 |
| `report --edits PATH --json` | 校验中文编辑并保存机器底稿和阅读版 |
| `delivery --date DATE --target TARGET` | 查询或更新日报投递状态 |
| `read-report --path PATH --json` | 读取已保存正文和消息分段，不重新生成 |
| `creator add/list/pause/resume/configure/remove` | 管理 YouTube 频道订阅 |
| `recommend`、`feedback`、`query`、`profile` | 推荐、反馈和画像管理 |

## 运行数据与凭证

运行数据与代码目录分离，常用文件如下：

- `database/intelligence.db`：新闻、项目、快照、画像反馈和投递状态。
- `config/user_profile.json`：推荐画像。
- `config/sources.json`：采集源设置。
- `config/hermes-handoff.json`：最近一次通用搜索交接。
- `reports/gpt-dots/<目标摘要>/<日期>/report.raw.json`：机器事实底稿。
- `reports/gpt-dots/<目标摘要>/<日期>/report.zh-CN.md`：中文阅读版。
- `reports/gpt-dots/<目标摘要>/<日期>/report.qq.md`：Hermes/QQ 使用的同版附件。
- `logs/daily-intelligence.log`：运行日志，不包含 Token。

GitHub Token 只从现有进程环境变量或项目 `.env` 读取，不写入对话、源码、handoff、日志或样刊。仓库只提供 `.env.example`，不要提交真实凭证。

## GitHub 热度发现

每次正常运行 `collect-github` 都在原采集任务内执行以下查询。运行目录的 [sources.json](config/sources.example.json) 可分别设置 `github.trending` 和 `github.new_repos` 为 `false`。旧配置省略时两路都开启。

| 入口 | 默认请求和候选预算 | 证据 |
| --- | --- | --- |
| 关键词 | 按现有 queries，每个查询默认 20 条 | 保留原 Search、Release 逻辑 |
| [Trending daily](https://github.com/trending?since=daily) | 匿名请求全站网页 1 次，最多 25 个 | 卡片顺序 rank、daily、页面标出的 stars_today |
| [近七天新仓](https://docs.github.com/en/search-github/searching-on-github/searching-for-repositories) | 认证 Search 最多 2 页，每页 30 条，最多 40 个 | 按累计 Stars 降序，以 created_at 复核 (启动时刻 − 168 小时, 启动时刻]，排除 fork、归档 |

请求串行执行。两路新增预算互不挤占，不额外逐仓查 Release。API 沿用现有客户端，未配置 Token 时匿名访问，默认最多重试两次。合并后共用 README 上限（默认 15）。指定日报运行时间时，采集、导入和生成均传同一带时区的 `--run-start`，并显式指定数据目录与时区。省略时，采集使用命令实际启动时刻。

按仓库 ID 合并，缺 ID 时按忽略大小写的 owner/repo 匹配。草稿的「GitHub 待选池」保留各入口的 `discoveries`、来源 URL、批次发现时间、可取得的创建时间和累计 Stars。榜单时间是本轮观测标记，不能据此断言首次上榜。Search 排序不代表涨幅。`snapshot_change` 给出两次采样的 start、end 和净变化 net，缺少基线时为空。

待选池供编辑查 README 和官方演示。核实后的用途写入 handoff 的 projects，再按兴趣、具体体验和证据重排。窗口内的创建、Release、日榜观测或区间内净增长分别标注；单凭七天搜索命中不能把旧仓列为当期首发。72 小时内有原始时间的旧项目可单列补读。正式项目和 AI/Agent 新闻各自目标 10 条，补读与待选池均不占名额。

CLI 输出每路原始数 fetched、合并后仍保有该来源的仓库数 retained 和错误类别 error。多路命中会分别计数，唯一总数看 merged。榜单结构异常记录 TrendingFormatError，Search 限流记录 HTTP 状态码，保留其他入口和成功页。部分失败写入 runs 的 partial 状态和错误摘要；所有入口失败且无结果时返回非零。已成功的同日采集仍幂等跳过。

[Luna 云端接线与隔离验收](deployment/GPT_DOTS_INSTALL.md#luna-云端采集接线)说明如何复用现有排程和送达窗口。

## Hermes 与 GPT DOTS Skills

- [GPT DOTS Skill](skills/daily-intelligence-gpt-dots/SKILL.md)：在当前会话中搜索原文、核实事实、生成编辑字段并展示中文成品。
- [Hermes 本地调度 Skill](skills/daily-intelligence-local/SKILL.md)：通过 Hermes 现有 `web_search` / `web_extract` 和消息通道执行同一日报流程。
- [YouTube 订阅管理 Skill](skills/dailyintelligence-creators/SKILL.md)：只管理 YouTube 频道账号。
- [Hermes 部署说明](deployment/HERMES_INSTALL.md) 与 [GPT DOTS 部署说明](deployment/GPT_DOTS_INSTALL.md)：部署路径和验收边界。
- [系统架构](docs/architecture.md)：模块职责、数据流与迁移说明。

## 测试

在隔离目录执行，不连接真实平台：

```powershell
$env:TEMP = "D:\Codex\daily-intelligence-tests\temp"
$env:TMP = $env:TEMP
New-Item -ItemType Directory -Force $env:TEMP | Out-Null
python -m unittest discover -s tests -v
```

测试使用假 HTTP 响应、固定时间和临时 SQLite。真实 API 可用性、Hermes Cron、GPT DOTS 会话和 QQ 消息投递需在目标环境单独验收。

## License

The original project code and original documentation are licensed under the [MIT License](LICENSE). Third-party materials and trademarks are not relicensed; see [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
