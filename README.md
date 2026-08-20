# Overwatch 2 Twitch Drops → Discord Webhook

这个小工具会定时检查公开的 Overwatch/Twitch 掉宝公告，发现新公告或活动页发生变化时，通过 Discord Webhook 发送嵌入式消息。

监控来源按以下顺序固定为：官方 Rewards 负责奖励内容与起止日期，TwitchDrops.app 负责活动标题与链接，Twitch Drops Campaigns 负责辅助校验：

1. `TwitchDrops.app`
2. `Overwatch Esports Rewards`
3. `Twitch Drops Campaigns`

仅发布当前正在进行的 Overwatch Drops，尚未开始的未来预告和历史/已结束项目会被过滤。

它不会登录 Twitch，也不会读取个人 Drops Inventory、观看时长或领取进度。

## 配置

1. 在 Discord 服务器的目标频道中创建 Webhook：频道设置 → 整合 → Webhook → 新建 Webhook → 复制 Webhook URL。
2. 将 `.env.example` 复制为 `.env`，填入 `DISCORD_WEBHOOK_URL`。脚本会自动读取当前目录下的 `.env`；进程环境变量优先级更高。
3. 也可以直接使用环境变量。PowerShell 示例：

```powershell
$env:DISCORD_WEBHOOK_URL = "https://discord.com/api/webhooks/你的ID/你的TOKEN"
```

不要把真实 Webhook URL 提交到 Git 或发到公开聊天中；它相当于该频道的发信凭证。

## 运行

先做一次不发消息的检查：

```powershell
python .\ow2_twitch_drops_monitor.py --once --dry-run --notify-existing
```

首次正式运行时，如果希望把当前已经存在的相关公告也发一次：

```powershell
python .\ow2_twitch_drops_monitor.py --once --notify-existing
```

之后持续监控（默认每 3 小时检查一次）：

```powershell
python .\ow2_twitch_drops_monitor.py --poll-seconds 10800
```

状态默认保存为 `ow2_twitch_drops_state.json`，用于去重；不要删除它，否则现有项目会被当作新项目再次通知。可用 `--state` 指定其他位置。

每次检查都会与状态文件中的上次结果比较；如果掉宝名称、活动链接和页面内容都没有变化，则不会发送 Discord 通知。
官方 Rewards 页面按日期分段提供奖励卡片和活动时间，TwitchDrops.app 的 `Active Campaigns` 提供活动标题、Twitch 链接和可用的倒计时，`Viewer` 区域用于交叉校验奖励；活动描述段落会忽略。三个来源会按活动标题和日期区段交叉比对，再为每个活动分别合并通知；不同活动、不同日期区段不会粘合在一起。

## Windows 后台运行

建议使用 Windows 任务计划程序，每 3 小时运行一次：

- 程序：`python`
- 参数：`C:\路径\ow2_twitch_drops_monitor.py --once`
- 起始位置：`C:\路径`
- 环境变量：在任务使用的账户环境中配置 `DISCORD_WEBHOOK_URL`

如果使用持续轮询模式，也可以让任务计划程序在用户登录时启动：

```powershell
python .\ow2_twitch_drops_monitor.py --poll-seconds 10800
```

Discord 通知使用英文格式：

```text
Overwatch New Drops Alert
[Campaign name]
🟢 Start: ...
🔴 Ends: ...
⏱ Time left: ...
🎁 Drops:
• Esports Loot Box x2
• Kimbap Spray
Source: [Overwatch Esports Rewards](https://esports.overwatch.com/en-us/rewards)
```

奖励名称会从公开活动页或赛事文章中提取；同名奖励会合并显示为 `x2`、`x3` 等。

## 说明

公开页面通常只能告诉我们“有哪些掉宝活动/公告”，不能告诉我们某个 Twitch 账户当前已经看了多少分钟或是否已经领取。若需要监控个人进度，需要登录态浏览器自动化，这和公开公告监控是另一套方案，也更容易受到 Twitch 页面变化影响。
