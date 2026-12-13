---
name: dailyintelligence-creators
description: 通过 Hermes 私聊管理 Daily Intelligence 的 YouTube 频道视频订阅。
version: 2.0.0
author: Daily Intelligence
license: MIT
platforms: [windows, linux, macos]
metadata:
  hermes:
    tags: [daily-intelligence, creators, youtube]
    category: research
---

# Daily Intelligence 创作者管理

本 Skill 只管理 YouTube 频道订阅。日报采集仍由 Daily Intelligence 共用报告流程执行，不创建后台监控、Cron 或即时通知。B 站账号管理和采集已经退役；历史记录由数据库迁移停用并保留。

## 交互规则

- 只接受 YouTube 频道主页链接，例如 `https://www.youtube.com/@handle` 或 `/channel/UC...`；不把视频、播放列表或搜索结果当作频道主页。
- 添加时需要可信 sender ID。它必须来自当前 Hermes 入站会话，不能让用户在正文中自报 owner。
- 频道 handle 需要先解析为真实 Channel ID；解析失败时不写入账号。
- 列表、暂停、恢复和配置前，先从 Backend 查询当前 owner 的账号并确认唯一目标。多个匹配时请用户选择。
- 删除前必须确认，并在自然语言交互中取得明确授权。
- 每次调用都检查退出码、合法 JSON 和 `ok`。遇到 `CREATOR_ALREADY_EXISTS`、`CREATOR_UNAUTHORIZED` 或其他错误时不得反馈成功。
- 不把用户正文拼接成 Shell 命令，不读取或写入 Hermes Memory，不保存完整 QQ 聊天记录，不回显 Token/Cookie。

## CLI 调用

使用 Hermes 现有 `terminal` 工具，在项目目录运行。路径与可信 sender ID 从当前部署上下文取得，不写入 Skill 常量：

```text
python -m daily_intelligence --data-dir <DATA_DIR> creator --json add --owner-key <TRUSTED_SENDER_ID> <YOUTUBE_CHANNEL_URL>
python -m daily_intelligence --data-dir <DATA_DIR> creator --json list --owner-key <TRUSTED_SENDER_ID>
python -m daily_intelligence --data-dir <DATA_DIR> creator --json pause youtube <CHANNEL_ID> --owner-key <TRUSTED_SENDER_ID>
python -m daily_intelligence --data-dir <DATA_DIR> creator --json resume youtube <CHANNEL_ID> --owner-key <TRUSTED_SENDER_ID>
python -m daily_intelligence --data-dir <DATA_DIR> creator --json configure youtube <CHANNEL_ID> --no-videos --owner-key <TRUSTED_SENDER_ID>
python -m daily_intelligence --data-dir <DATA_DIR> creator --json remove youtube <CHANNEL_ID> --owner-key <TRUSTED_SENDER_ID>
```

`configure` 是视频监控设置，不存在动态监控选项。成功命令返回实际账号状态；失败响应包含稳定错误码。账号授权和变更由 Python 服务及 SQLite 负责，Skill 不直接读写数据库。
