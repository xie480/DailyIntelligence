# 创作者管理 CLI 参考

## 可信参数

`<DATA_DIR>`、`<TRUSTED_SENDER_ID>`、`<CHANNEL_ID>` 和 `<YOUTUBE_CHANNEL_URL>` 必须从当前部署配置或可信入站上下文取得。不要把用户消息拼接成 Shell 命令。

## 命令

```text
python -m daily_intelligence --data-dir <DATA_DIR> creator --json add --owner-key <TRUSTED_SENDER_ID> <YOUTUBE_CHANNEL_URL>
python -m daily_intelligence --data-dir <DATA_DIR> creator --json list --owner-key <TRUSTED_SENDER_ID>
python -m daily_intelligence --data-dir <DATA_DIR> creator --json pause youtube <CHANNEL_ID> --owner-key <TRUSTED_SENDER_ID>
python -m daily_intelligence --data-dir <DATA_DIR> creator --json resume youtube <CHANNEL_ID> --owner-key <TRUSTED_SENDER_ID>
python -m daily_intelligence --data-dir <DATA_DIR> creator --json configure youtube <CHANNEL_ID> [--no-videos] --owner-key <TRUSTED_SENDER_ID>
python -m daily_intelligence --data-dir <DATA_DIR> creator --json remove youtube <CHANNEL_ID> --owner-key <TRUSTED_SENDER_ID>
```

删除前需明确确认。`@handle` 需解析到真实 Channel ID；解析失败不得猜测或写入。

## 返回与授权

成功响应退出码为 `0`、JSON `ok=true`，包含本次操作后的真实账号状态。失败响应退出码非零、`ok=false`，需反馈实际 `error_code` 和 `message`。Backend 校验 owner 权限、账号归属及重复记录。首次私聊 sender ID 可按项目配置成为首个 owner。

账号监控只支持 YouTube 视频。B 站采集、动态订阅、Cookie 和风控处理已退役；升级旧 SQLite 时旧账号被暂停，历史事件保留。

常见错误码包括 `CREATOR_ALREADY_EXISTS`、`CREATOR_UNAUTHORIZED`、`CREATOR_NOT_FOUND` 与 `CREATOR_BACKEND_ERROR`。
