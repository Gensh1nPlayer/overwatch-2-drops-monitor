# Overwatch 2 Twitch Drops Monitor

监控公开的 Overwatch 2 Twitch Drops，并通过 Discord Webhook 推送英文提醒。
Monitors public Overwatch 2 Twitch Drops and sends English alerts through a Discord Webhook.

## Rules / 规则

- 每 90 分钟检查一次。 / Checks every 90 minutes.
- 只发布当前正在运行的活动；过滤未来活动和已结束活动。 / Publishes active campaigns only; future and ended campaigns are ignored.
- 标题和活动链接优先使用 `TwitchDrops.app`。 / Campaign title and link come primarily from `TwitchDrops.app`.
- Drops 内容和起止时间优先使用 `Overwatch Esports Rewards`。 / Reward names and dates come primarily from `Overwatch Esports Rewards`.
- `Twitch Drops Campaigns` 仅用于辅助校验。 / `Twitch Drops Campaigns` is used for validation only.
- 不同日期的官方 Rewards 分段分别处理，不会粘合。 / Official Rewards sections with different dates stay separate.
- 同时进行的活动逐个解析，Viewer 奖励按卡片所属活动分配，排除历史和 Streamer 奖励。 / Concurrent campaigns are parsed separately; Viewer cards are assigned to their named campaign, excluding past and Streamer rewards.
- 官方页面真实重复奖励显示为 `x2`；不同来源不会重复相加。 / Real duplicate rewards show as `x2`; the same reward is never added across sources.
- 动态 `Time left`/`Ends: in ...` 倒计时不会触发重复通知；固定日期、奖励或活动信息变化仍会提醒。 / Dynamic `Time left`/`Ends: in ...` countdowns do not trigger duplicate alerts; fixed dates, rewards, and campaign changes still do.

## Sources / 来源

1. [TwitchDrops.app](https://twitchdrops.app/game/overwatch-2)
2. [Overwatch Esports Rewards](https://esports.overwatch.com/en-us/rewards)
3. [Twitch Drops Campaigns](https://www.twitch.tv/drops/campaigns)

## Local setup / 本地运行

Set the Webhook URL in the environment:

```text
DISCORD_WEBHOOK_URL=https://discord.com/api/webhooks/ID/TOKEN
```

Run a preview without sending or changing state:

```bash
python outputs/ow2_twitch_drops_monitor.py --once --dry-run --notify-existing
```

Run one real check:

```bash
python outputs/ow2_twitch_drops_monitor.py --once
```

The state file is `outputs/ow2_twitch_drops_state.json`. Keep it to prevent duplicate notifications.
状态文件用于去重，请勿随意删除。

## GitHub Actions / GitHub 自动运行

1. Upload `outputs/ow2_twitch_drops_monitor.py` to your repository.
2. Create a workflow at `.github/workflows/ow2-drops.yml`.
3. Add a repository secret named `DISCORD_WEBHOOK_URL`.
4. Grant the workflow `contents: write` permission so it can save the state file.
5. Run the workflow once from **Actions → Run workflow**.

首次初始化时将 `notify_existing` 设为 `false`；如果要实际测试 Webhook，设为 `true`。
For first-time initialization, use `notify_existing: false`; to send the current campaign as a test, use `true`.

The scheduled workflow uses UTC and may be delayed by GitHub during high load. See the [GitHub Actions schedule documentation](https://docs.github.com/en/actions/using-workflows/events-that-trigger-workflows#schedule) and [GitHub Secrets documentation](https://docs.github.com/en/actions/security-for-github-actions/security-guides/using-secrets-in-github-actions).

## Security / 安全

- Never commit `.env` or paste a real Webhook URL into source code.
- 如果 Webhook 被公开，请立即删除并重新生成。
- Do not print the Webhook URL in workflow logs.

## Alert format / 通知格式

```text
Overwatch New Drops Alert
[Campaign title](TwitchDrops link)

🟢 Start: ...
🔴 Ends: ...

🎁 Drops:
• Reward
• Esports Loot Box x2

Source: TwitchDrops.app · Overwatch Esports Rewards
```
