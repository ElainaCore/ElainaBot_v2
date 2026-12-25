# 机器人和用户的年度统计

[开发文档](README.md) · [统计服务](../core/storage/statistics.py) · [年表实现](../core/storage/annual_stats.py)

按服务器本地日期统计，结果截至最后一次成功日结。跨年以原始日志日期为准。

## 读取

```python
stats = app.statistics_service
personal = await stats.get_user_year_stats(appid, user_id, 2026)
group = await stats.get_group_year_stats(appid, group_id, 2026)
bot = await stats.get_bot_year_stats(appid, 2026)
```

没有权限、年表未就绪或无记录时返回 `None`。`get_user_stats()` 和 `get_group_stats()` 返回的是历史累计。

| 字段 | 用户和群年报 | 机器人年报 |
| --- | --- | --- |
| `command_total` | 全年可核实的指令总数，含月份未知的记录 | `annual_daily` 中有记录的每日指令总数之和 |
| `top_commands` | 前 10 名，按次数降序，同次数按名称升序 | `[]` |
| `command_stats` | 各指令全年使用次数 | `{}` |
| `monthly_commands` | 各指令每月使用次数，逐月相加可能小于全年总数 | `{}` |

## 统计口径

- 群全量消息只计 @ 机器人。指令只计首个命中的普通处理器，无回复也计一次。机器人汇总不重复累加用户和群计数。
- 旧日志未跟踪命中时才识别斜杠指令。主动推送不计个人回复。首次互动以统计库现存记录为准。
- 凌晨为 00:00–04:59。最晚互动按 05:00 至次日 04:59 排序，日期仍按自然日切分。
- 对比 `command_days`、`chat_days`、`timed_days` 与 `active_days` 可判断明细完整度。

## 数据表

年表位于 `data/log/<appid>/statistics.db`。总收发量和好友、群增减数来自 `dau.db`。统计不读取插件数据库。

| 表 | 内容 |
| --- | --- |
| `yearly_activity` | 用户和群的消息数、活跃日期和月份。个人明细含私聊、分群、时段、首条有记录的指令和回复数 |
| `monthly_commands` | 用户和群每月指令次数。月份 `0` 表示只确定年份 |
| `annual_daily` | 每日互动、新用户、时段、指令、私聊和回复数。旧记录空值表示无法还原 |
| `monthly_activity` | 每月去重用户和群数。月均以有记录的月份为分母 |
| `yearly_distribution` | 各互动次数对应的用户和群数。百分位排除本人，同次数不计为超过 |

## 升级与重试

日结由 `statistics.enabled`、`schedule_hour` 和 `schedule_minute` 控制。

- 框架更新后首次启动时，逐个检查已有的 `statistics.db` 并删除旧表 `bot_command_counts`。关闭统计也会清理。清理成功后，后续启动和日结均跳过删除。机器人年报保留每日指令总数，不再按指令名汇总。
- 首次补算或日结分批迁移，失败从上次提交处恢复。保留累计表和原始日志，首次升级需额外磁盘空间。
- 逐日消息按年拆分。旧指令和私聊累计数仅在所有活跃日期同年且逐日合计吻合时归入该年。缺失明细只从留存日志补齐。
- `processed` 标记日结，`annual_daily.detailed` 标记年度明细已完成。年表与累计表一同提交，重试和回放不重复计数。
