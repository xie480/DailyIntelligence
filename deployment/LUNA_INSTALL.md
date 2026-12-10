# DailyIntelligence Luna 部署

Luna 负责核实原文和在当前 ChatGPT 私聊投递。Python CLI 负责采集、去重、画像、推荐、创作者游标和报告落盘。Luna 使用 [Skill](../skills/daily-intelligence-luna/SKILL.md) 调用部署环境中的代码。旧的 Hermes 安装路径和 QQ 日报入口仍由 [Hermes 部署说明](HERMES_INSTALL.md) 描述。

## 用独立目录试跑

在能够运行 Python 3.10 或更新版本、具备 IANA 时区数据的环境中检出仓库。Luna 需要能调用其中的 Python CLI、访问试跑目录及读取报告。示例使用 Linux Shell，`LUNA_DATA` 为 Luna 独立状态目录。

~~~bash
export LUNA_DATA=/var/lib/daily-intelligence-luna-trial
export LUNA_TZ=Asia/Shanghai
python -m daily_intelligence --data-dir "$LUNA_DATA" --timezone "$LUNA_TZ" init-db
~~~

如需带 Hermes 数据试跑，先在源主机创建全新的快照目录。Windows 上的临时快照放在 `D:\Codex`。以下示例可保存为一次性脚本或传给 Python 标准输入，传入源运行目录和新快照目录两个参数。SQLite Backup API 会把已提交的 WAL 内容纳入同一份一致快照。读取生产库使用只读连接。

~~~python
from pathlib import Path
import shutil
import sqlite3
import sys

source, snapshot = (Path(value).resolve() for value in sys.argv[1:])
snapshot.mkdir(parents=True, exist_ok=False)
db_path = Path("database/intelligence.db")
(snapshot / db_path.parent).mkdir()
with sqlite3.connect((source / db_path).as_uri() + "?mode=ro", uri=True) as live:
    with sqlite3.connect(snapshot / db_path) as copy:
        live.backup(copy)
        if copy.execute("PRAGMA quick_check").fetchone() != ("ok",):
            raise RuntimeError("SQLite 快照校验失败")
(snapshot / "config").mkdir()
for filename in ("sources.json", "user_profile.json"):
    entry = Path("config") / filename
    if (source / entry).is_file():
        shutil.copy2(source / entry, snapshot / entry)
~~~

只传输快照中的 SQLite、订阅与画像配置。传输前核对订阅 URL 没有凭证。运行凭证由 Luna 环境分别配置，仓库与快照均不包含生产 `.env`、Cookie、Token 或旧 handoff。将快照恢复到全新的 Luna 目录后，用它作为 `LUNA_DATA` 执行 `init-db`。Hermes 与 Luna 使用各自的数据库。

可以在 Luna 进程环境独立设置 `BILIBILI_PAUSE_VIDEO=1` 或 `BILIBILI_PAUSE_DYNAMIC=1`，删除设置或改为 `0` 后恢复。暂停仅影响对应的 B 站日报采集，YouTube、GitHub 和 RSS 可继续。云端首次试跑先完成一次手动 `report --json`，核对每个来源状态，并从返回路径检查正文。试跑可停在 `ready`。

## 分别核对采集和投递

B 站按接口类别把 UTC 冷却截止保存到 SQLite。HTTP 412、业务码 -352 和 -412 触发冷却，不立即重试。有效的 `Retry-After` 可延长冷却。到期后先进行一次正常请求，连续失败继续降级并提示人工检查。日志报告实际失败或冷却跳过、时间、接口和代码。平台故障排查只查看脱敏日志和运行环境中的授权配置。

失败或暂停的来源在日报标为“暂未核实”，并保留自己的上次成功时间。恢复后用旧游标补采。达到分页或可见范围边界时，日报列出能识别的未覆盖区间，游标保留，已核实且跨日的条目标为“历史补采”。

`report --json --luna-run-start START --luna-target TARGET` 从本次 handoff 读取搜索状态，按指定日期和私聊目标保存报告。Luna 同日重试可省略 `--luna-run-start`，传入原来的 `--date DATE` 和目标，只读取已存在的报告。查询及投递状态更新使用以下命令。

~~~bash
python -m daily_intelligence --data-dir "$LUNA_DATA" --timezone "$LUNA_TZ" \
  luna-delivery --date "$DATE" --luna-target "$TARGET"
~~~

用 `--state sending` 原子领取一次发送资格。确认送达或未送达后分别更新为 `sent` 或 `failed`。发送结果不明确时保留 `sending`，先核对聊天历史或回执。确认未送达后复用原文件。若进程在生成中断开，先确认 CLI 已结束，再核对报告文件与 SQLite 中的 `luna_reports` 记录。保留现场供人工核对。

## 切换生产调度

1. 从目标 Luna 云端核实真实的新闻原文访问、GitHub、RSS、YouTube 和 B 站视频及动态结果，记录实际成功、失败和冷却跳过。通过用户授权的手动私聊试投递确认可见正文，以及下一次调用能查到投递结果。
2. 选定切换时间，等 Hermes 当次任务结束后，由运营者停用其生产调度。此时取最终 SQLite 快照和必要配置，导入 Luna 的独立生产目录。核对当天是否已通过 Hermes 发过日报，明确 Luna 首次计划投递的日期，避免双端重复。
3. 生产仅安排一个调度者。需要回退时先停 Luna，核对当天投递和采集游标，再由运营者恢复 Hermes。试跑、切换和回退都使用各自独立的状态目录。

本次代码验收使用本地 unittest、fake HTTP 和时钟。目标云端的实际平台可达性、私聊投递及生产切换需要目标环境验收。
