# Overwatch 2 Twitch Drops Monitor

监控公开的 Overwatch 2 Twitch Drops，并通过 Discord Webhook 推送英文提醒。
Monitors public Overwatch 2 Twitch Drops and sends English alerts through a Discord Webhook.

## Rules / 规则

- 每 45 分钟检查一次。 / Checks every 45 minutes.
- 来源互相矛盾（不同活动被误配）时拆开分别提醒；信息不完整被暂缓超过 3 小时的活动仍会发送一次，并标注 Unverified。 / Conflicting sources are split and announced separately; an event held for incomplete data for over 3 hours is still announced once, marked Unverified.
- 某个来源连续失败 12 小时会在 Discord 发一次警告，恢复后再提示一次；Discord 推送失败会让本次运行标记为失败（GitHub 会发邮件）。 / A source failing for 12 hours triggers one Discord warning plus a recovery notice; a failed Discord delivery marks the run as failed so GitHub emails you.
- 只发布当前正在运行的活动；过滤未来活动和已结束活动。 / Publishes active campaigns only; future and ended campaigns are ignored.
- 标题和活动链接优先使用 `TwitchDrops.app`。 / Campaign title and link come primarily from `TwitchDrops.app`.
- Drops 内容和起止时间优先使用 `Overwatch Esports Rewards`。 / Reward names and dates come primarily from `Overwatch Esports Rewards`.
- Twitch 专属活动按 TwitchDrops.app 的完整卡片正常发送，不要求电竞官网也收录。找到官方对应活动时，核对活动与日期段，使用官方完整奖励和观看门槛修正名称、时长或缺失档位；只有无法确认同一活动或信息本身无效时才暂缓。 / Twitch-exclusive events use complete TwitchDrops.app cards without requiring esports coverage. When a matching official event exists, its complete names and watch requirements resolve source differences and missing tiers. Hold only ambiguous event matches or invalid/incomplete primary data.
- 输出采用官方卡片完整奖励标题和观看门槛，不使用页面截断标题、占位 Drop 编号或序列化数据。 / Messages use complete official card names and watch requirements, not clipped titles, placeholder Drop numbers, or hydration data.
- `Twitch Drops Campaigns` 仅用于辅助校验。 / `Twitch Drops Campaigns` is used for validation only.
- 不同日期的官方 Rewards 分段分别处理，不会粘合。 / Official Rewards sections with different dates stay separate.
- 同时进行的活动逐个解析，Viewer 奖励按卡片所属活动分配，排除历史和 Streamer 奖励。 / Concurrent campaigns are parsed separately; Viewer cards are assigned to their named campaign, excluding past and Streamer rewards.
- 官方页面真实重复奖励显示为 `x2`；不同来源不会重复相加。 / Real duplicate rewards show as `x2`; the same reward is never added across sources.
- 同一个活动只提醒一次。倒计时、标题/来源修正、日期和奖励更新均不重发；不同场次/日期段的新活动独立通知。 / Each event is announced once. Countdown, title/source corrections, date and reward updates do not resend it; new event occurrences are tracked separately.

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

The state file is `outputs/ow2_twitch_drops_state.json`. Its `notified_events` history survives empty campaign lists and prevents repeat alerts. Existing saved campaigns migrate silently. Failed deliveries are retried.
状态中的 `notified_events` 永久保留已提醒记录，活动下架或页面恢复后也不重复。旧状态自动迁移，失败推送下轮重试；请勿删除状态文件。

## GitHub Actions / GitHub 自动运行

1. Upload `outputs/ow2_twitch_drops_monitor.py` to your repository.
2. Create a workflow at `.github/workflows/ow2-drops.yml`.
3. Add a repository secret named `DISCORD_WEBHOOK_URL`.
4. Grant the workflow `contents: write` permission so it can save the state file.
5. Run the workflow once from **Actions → Run workflow**.

首次初始化默认 `notify_existing: false`，只建基线；设为 `true` 时首次也推送当前活动。此选项不会强制重发已记录的活动。
Use `notify_existing: false` for a silent first baseline, or `true` to announce current events on initialization. This option never forces a resend of a recorded event.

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
• Reward — Watch 1h
• Esports Loot Box x2 — Watch 8h / 10h

Source: TwitchDrops.app · Overwatch Esports Rewards
```
