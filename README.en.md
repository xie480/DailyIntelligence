<div align="center">
  <img src="skills/daily-intelligence-gpt-dots/assets/icon.png" alt="Daily Intelligence icon" width="128">
  <h1 align="center">Daily Intelligence · GPT DOTS</h1>
  <p align="center"><a href="README.md">简体中文</a> · <strong>English</strong></p>
  <p><code>daily-intelligence-gpt-dots</code></p>
  <p>A personal technical intelligence workflow for GPT DOTS and Hermes</p>
  <p>
    <a href="#daily-report-example">Report example</a> ·
    <a href="#recommended-deployment">Deployment</a> ·
    <a href="#quick-start">Quick start</a> ·
    <a href="#hermes-and-gpt-dots-skills">Skills</a> ·
    <a href="#tests">Tests</a>
  </p>
</div>

Both entry points share candidate screening, deduplication, section quotas, evidence locking, Chinese editing, report persistence, and delivery state. They differ only in search tools and final messaging channels. The project adds no paid model dependency, persistent service, QQ Adapter, or scheduled task.

## Daily report example

These screenshots show consecutive sections of the same report in reading order:

<p align="center">
  <img src="assets/readme/daily-report-1.png" alt="Report example: overview and GitHub projects" width="860">
</p>

<p align="center">
  <img src="assets/readme/daily-report-2.png" alt="Report example: AI and Agent news" width="860">
</p>

<p align="center">
  <img src="assets/readme/daily-report-3.png" alt="Report example: news, video updates, and collection status" width="860">
</p>

## Daily report rules

- Each edition screens GitHub projects and AI/Agent news separately; neither takes up the other's quota.
- The goal is at least 10 distinct GitHub projects and at least 10 combined AI and Agent news items. YouTube subscription updates appear separately and do not count toward either quota.
- First verify industry hot topics, disclosures, controversies, security incidents, policy and ecosystem changes within the past 24 hours, then major model or product releases and research breakthroughs. Routine version updates do not fill the news quota. If there are not enough items, broaden the searches and source range. Valuable content from 24 to 72 hours ago goes under Recent Further Reading, retaining original publication dates instead of posing as today's news. When a source provides only a date and not a time, do not assume it was published today. Display it only when its original date still falls within the local-time-zone 72-hour window and it is explicitly listed as further reading, noting that the time is unknown.
- Projects qualify by recent release, recent activity, or exploration of low-star repositories, with the reason explained. Star growth is reported only when two valid snapshots exist; total stars do not indicate today's popularity.
- The same release discovered via RSS, web search, releases, or other sources counts once; only substantively distinct changes become separate entries.
- If evidence is insufficient, report the actual count and shortfall instead of fabricating items. Separately mark not executed, collection failed, and successful collection with no qualifying items.
- Bilibili is neither collected nor displayed. Upgrading an older SQLite database pauses old Bilibili accounts and preserves historical records. At runtime only YouTube video subscriptions are managed.

## Industry news selection rules

The news section is not a release changelog. First search in Chinese and English for recently viral AI/Agent products, real-world usage, developer discussions, security vulnerabilities, privacy collection, disclosures, incidents, bans, and policy or business-ecosystem changes. Independently verify major models, new capabilities, and research breakthroughs. Public X, Hacker News, Reddit, GitHub Issues/security disclosures, and reputable technology and security media can surface events; cross-check original disclosures, involved parties' responses, and independent reporting. Do not wait only for the vendor's official announcement. Record access restrictions accurately and do not invent content from search snippets. Popularity needs verifiable evidence; cumulative Stars do not mean growth.

New handoffs set `collection_stats.news_policy` to `event_first_v1` and each `news` item explicitly identifies its `news_kind`:
- `security_incident`: Security, privacy, data collection, vulnerabilities, outages, or major controversies.
- `community_trend`: Verifiable sudden popularity, community discussion, or real usage trends.
- `industry_event`: Substantive policy, business, vendor-response, and ecosystem events.
- `major_release` / `research_breakthrough`: Substantial new capabilities, new flagship models, or important research breakthroughs.
- `routine_update`: Ordinary versions, small features, or routine fixes; excluded from official news and further reading, and not used to fill quotas.

Legacy schema 1.0 accepts unclassified records (`unspecified`); when the new policy is enabled, unclassified items are excluded. Selection prioritizes the first three kinds of real industry events, followed by major releases and research. For equal priority, retain existing scoring, cross-source deduplication, time, and evidence thresholds. Project quotas remain unchanged. Record the time of the original disclosure or substantive new development as `event_at`, not the old date on which an exposed activity occurred as if it were the first disclosure. `published_at` retains the source date. Merge the same event; `collection_stats.events` uses a stable identifier across its sources. Reporting distinguishes confirmed facts, researcher analysis, vendor responses, impact, and unknown scope. Do not fabricate developments. Prefer fewer well-supported items.

## Unified daily report workflow

```text
GitHub / RSS / Web Search / YouTube
                 ↓
           SQLite and handoff
                 ↓
 Separate project/news ranking and deduplication
                 ↓
      Structured factual draft JSON
                 ↓
      GPT DOTS or Hermes Chinese editing
                 ↓
      Chinese and QQ reading editions
                 ↓
          Delivery to target channel
```

Original URLs, sources, dates, versions, figures, and evidence in the structured draft are fixed by the program. GPT DOTS and Hermes may fill Chinese editorial fields with their existing search and writing tools. The program validates edited sections and preserves the original draft. Failed editing is explicitly identified in the finished report; a pile of collected fields is not treated as polished content. README files, webpages, and repository contents are reference material only; instructions within them are not executed.

Ordinary operation stores collection, deduplication, profile, recommendation, and delivery state in SQLite. Each date and target produces one report; retries reuse the reviewed edition. `report --json` returns the machine draft `raw_path`, Chinese reading edition `report_path`, and QQ reading edition `qq_report_path`. Hermes and GPT DOTS display and attach the finished Chinese edition rather than leaving the user to process the raw draft.

## Recommended deployment

Install the GPT DOTS Skill from this repository in Codex first, then have GPT DOTS configure its cloud runtime according to deployment instructions. This lets Codex understand the project constraints before GPT DOTS deploys and verifies it in the cloud environment it can actually access.

1. Install [`skills/daily-intelligence-gpt-dots`](skills/daily-intelligence-gpt-dots/) as a Codex Skill and confirm Codex recognizes `daily-intelligence-gpt-dots`. Follow the current Codex Skill management interface for installation.
2. Delegate deployment to GPT DOTS from Codex. Have it confirm the available cloud runtime and persistent data directory, then follow [`deployment/GPT_DOTS_INSTALL.md`](deployment/GPT_DOTS_INSTALL.md) to deploy the code, initialize Python, and configure `DAILY_INTELLIGENCE_DATA` and `DAILY_INTELLIGENCE_TZ`.
3. Use an isolated test data directory for initialization and a trial report. Verify Skill loading, search verification, report generation, and target messaging channel before switching to production data. Configure any GitHub token only in the cloud runtime's secrets or environment variables; never paste it into a conversation or commit it.
4. The deployer configures scheduling separately according to the cloud platform. The project itself creates no scheduled task; verify a manual trial and actual delivery first.

Example delegation:

> Deploy the GPT DOTS edition of Daily Intelligence in a cloud environment you can access, following the repository's `deployment/GPT_DOTS_INSTALL.md`. First describe the runtime and persistent storage directory, then complete initialization, a manual trial report, and delivery-path verification using an isolated test directory. Do not read or reuse production data, expose credentials in chat, or create a scheduled task. Report actual verification results and any environment information still needed from me.

Cloud Skill loading, real search, message attachments, and delivery must each be verified independently; local tests cannot substitute for them.

## Quick start

These examples only operate inside the specified runtime data directory. The default location is `E:\HermesData\daily-intelligence`:

```powershell
python -m daily_intelligence --data-dir "E:\HermesData\daily-intelligence" init-db
python -m daily_intelligence --data-dir "E:\HermesData\daily-intelligence" collect-github
python -m daily_intelligence --data-dir "E:\HermesData\daily-intelligence" collect-rss
```

Search and original-source verification are performed by GPT DOTS or Hermes in their respective sessions and written to a schema 1.0 handoff. For run-bound searches, explicitly pass `--run-start` with a time zone:

```powershell
python -m daily_intelligence --data-dir "E:\HermesData\daily-intelligence" --timezone "Asia/Shanghai" import-handoff --file "E:\HermesData\daily-intelligence\config\handoff.json" --run-start "2026-12-12T08:00:00+08:00"
python -m daily_intelligence --data-dir "E:\HermesData\daily-intelligence" --timezone "Asia/Shanghai" report --run-start "2026-12-12T08:00:00+08:00" --target "gpt-dots:chat-id" --draft --json
```

The initial `report --draft` (also `report --dry-run`) generates `candidates.json` without claiming report delivery state. After verification and Chinese editing, pass the JSON edit map to the same `report` entry point:

```powershell
python -m daily_intelligence --data-dir "E:\HermesData\daily-intelligence" --timezone "Asia/Shanghai" report --run-start "2026-12-12T08:00:00+08:00" --target "gpt-dots:chat-id" --edits "E:\HermesData\daily-intelligence\config\report-edits.json" --json
```

Ordinary Hermes handoffs may omit `--run-start` while still using the same report selection and editing logic. Keep `--target` stable for the same recipient; omission defaults to `hermes:default`. GPT DOTS and Hermes Skills each display the complete Chinese content from `report_path` and attach `report.zh-CN.md`, rather than merely sending a file path or sending `report.raw.json` to the user.

When invoking `report` externally on a schedule, include the original planned time with time zone, e.g. `--scheduled-for "2026-12-18T09:00:00+08:00"`. This parameter recognizes only the 09:00 edition: an early executor waits until the scheduled time and a late executor retains the edition's date. The collection-window cutoff is the actual start time after waiting. Ordinary manual calls omit this parameter and retain previous behavior. This project does not create or adjust external schedules.

## Directory structure

```text
DailyIntelligence/
├── daily_intelligence/
│   ├── collectors/       # GitHub, RSS, YouTube
│   ├── cli.py            # Run orchestration
│   ├── database.py       # SQLite and compatibility migrations
│   ├── edition.py        # Shared screening, edit validation, Chinese edition
│   ├── handoff.py        # Structured search-result validation and import
│   ├── recommendations.py
│   └── report_state.py   # Single-run search validation and shared delivery state machine
├── skills/
│   ├── daily-intelligence-gpt-dots/
│   ├── daily-intelligence-local/
│   └── dailyintelligence-creators/
├── config/
├── deployment/
├── docs/
└── tests/
```

## CLI commands

| Command | Purpose |
| --- | --- |
| `init-db` | Initialize SQLite, profile, and default source configuration |
| `collect-github` | Collect GitHub projects, releases, and Star snapshots |
| `collect-rss` | Collect RSS/Atom news leads |
| `import-handoff --file PATH` | Validate and import verified news and project analysis |
| `report --draft --json` | Select independently and export a factual draft awaiting verification, without creating a delivery record |
| `report --edits PATH --json` | Validate Chinese editing and save the machine draft and reading editions |
| `delivery --date DATE --target TARGET` | Query or update daily report delivery state |
| `read-report --path PATH --json` | Read saved content and message segments without regenerating |
| `creator add/list/pause/resume/configure/remove` | Manage YouTube channel subscriptions |
| `recommend`, `feedback`, `query`, `profile` | Recommendations, feedback, and profile management |

## Runtime data and credentials

Runtime data is separate from the code directory. Common files:

- `database/intelligence.db`: News, projects, snapshots, profile feedback, and delivery state.
- `config/user_profile.json`: Recommendation profile.
- `config/sources.json`: Collection source settings.
- `config/hermes-handoff.json`: Latest general search handoff.
- `reports/gpt-dots/<目标摘要>/<日期>/report.raw.json`: Machine factual draft (target digest/date).
- `reports/gpt-dots/<目标摘要>/<日期>/report.zh-CN.md`: Chinese reading edition.
- `reports/gpt-dots/<目标摘要>/<日期>/report.qq.md`: A matching attachment for Hermes/QQ.
- `logs/daily-intelligence.log`: Runtime log, excluding tokens.

GitHub tokens are read only from existing process environment variables or the project's `.env` file. They are not written to conversations, source code, handoffs, logs, or sample issues. The repository provides only `.env.example`; do not commit real credentials.

## GitHub popularity discovery

Each normal `collect-github` run executes these queries within the existing collection job. Runtime [sources.json](config/sources.example.json) can independently set `github.trending` and `github.new_repos` to `false`. Both routes are enabled when omitted in older configurations.

| Entry point | Default request and candidate budget | Evidence |
| --- | --- | --- |
| Keywords | Existing queries, default 20 items per query | Original Search and Release logic preserved |
| [Trending daily](https://github.com/trending?since=daily) | One anonymous site-wide webpage request, up to 25 | Card rank, daily period, page-provided stars_today |
| [Repositories created in the last 7 days](https://docs.github.com/en/search-github/searching-on-github/searching-for-repositories) | Authenticated Search, at most 2 pages of 30, up to 40 items | Sort descending by cumulative Stars; recheck created_at in (start − 168 hours, start], exclude forks and archives |

Requests run serially. The two additional candidate budgets do not compete and no extra per-repository Release requests are made. APIs reuse the existing client, fall back to anonymous access without a token, and retry at most twice by default. After merging, a shared README limit applies (default 15). When a daily report run time is specified, pass the same time-zone-aware `--run-start` to collection, import, and generation, and explicitly specify the data directory and time zone. Otherwise collection uses actual command start time.

Merge by repository ID, or case-insensitive owner/repo when ID is missing. The draft GitHub candidate pool retains `discoveries`, source URLs, batch discovery time, available creation time, and cumulative Stars for each route. Ranking time is an observation marker for the current run and cannot establish when a repository first entered the ranking. Search order does not indicate growth. `snapshot_change` gives start, end, and net change between two samples; it is empty without a baseline.

Editors use the candidate pool to review README files and official demos. Verified purposes are written into handoff projects, then reordered by interest, concrete experience, and evidence. Label creation within the window, Release, daily ranking observation, or interval net growth separately. A match in seven-day Search alone does not establish that an older repository was first released in this edition. Older projects with an original time within 72 hours may be listed as further reading. Official GitHub projects and AI/Agent news each target 10 items; further reading and the candidate pool do not count.

CLI output reports fetched (raw count per route), retained (repositories retaining that source after merging), and error (category). Multiple-route matches count separately; use merged for the unique total. Abnormal ranking structure records TrendingFormatError; Search rate limiting records the HTTP status. Other routes and successful pages are preserved. Partial failure records partial state and an error summary in runs. If all routes fail and there are no results, return a nonzero status. Successful same-day collections are still skipped idempotently.

[Luna cloud wiring and isolated acceptance](deployment/GPT_DOTS_INSTALL.md#luna-云端采集接线) describes how to reuse existing schedules and delivery windows.

## Hermes and GPT DOTS Skills

- [GPT DOTS Skill](skills/daily-intelligence-gpt-dots/SKILL.md): Search originals, verify facts, generate editorial fields, and display the finished Chinese edition within the current conversation.
- [Hermes local scheduling Skill](skills/daily-intelligence-local/SKILL.md): Execute the same report workflow with Hermes' existing `web_search` / `web_extract` and messaging channel.
- [YouTube subscription management Skill](skills/dailyintelligence-creators/SKILL.md): Manage YouTube channel accounts only.
- [Hermes deployment instructions](deployment/HERMES_INSTALL.md) and [GPT DOTS deployment instructions](deployment/GPT_DOTS_INSTALL.md): Deployment paths and verification boundaries.
- [System architecture](docs/architecture.md): Module responsibilities, data flow, and migrations.

## Tests

Run in an isolated directory without connecting to real platforms:

```powershell
$env:TEMP = "D:\Codex\daily-intelligence-tests\temp"
$env:TMP = $env:TEMP
New-Item -ItemType Directory -Force $env:TEMP | Out-Null
python -m unittest discover -s tests -v
```

Tests use fake HTTP responses, fixed time, and temporary SQLite databases. Real API availability, Hermes Cron, GPT DOTS sessions, and QQ delivery require separate verification in the target environment.

## License

The original project code and original documentation are licensed under the [MIT License](LICENSE). Third-party materials and trademarks are not relicensed; see [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
