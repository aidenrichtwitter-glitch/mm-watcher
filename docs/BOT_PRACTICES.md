# Telegram bot practices for the "Market maker moves" alert group

Researched 2026-12-05. The current Bot API version is 10.5 (Nov 22, 2026). Each practice below gives its source and how this repo applies it.

## Sources
1. **Bot API reference:** https://core.telegram.org/bots/api
   - `sendMessage`: `disable_notification` ("Sends the message silently. Users will receive a notification with no sound."), `message_thread_id` ("target message thread (topic) of a forum; for forum supergroups … only"), `link_preview_options`, `reply_parameters`.
   - `editMessageText`, `sendPhoto` (caption ≤ 1024 chars) and `pinChatMessage` (the bot must be an admin with `can_pin_messages`).
   - `ResponseParameters`: `retry_after` on flood control, `migrate_to_chat_id` when a group is upgraded to a supergroup.
   - `Chat.is_forum`: a supergroup with topics enabled.
2. **Bots FAQ, "My bot is hitting limits":** https://core.telegram.org/bots/faq
   - In a single chat, avoid more than one message per second; short bursts may pass, "but eventually you'll begin receiving 429 errors".
   - "In a group, bots are not able to send more than 20 messages per minute."
3. **grammY, "Scaling Up IV: Flood Limits":** https://grammy.dev/advanced/flood. This is a widely used framework's guide.
   - The exact limits are unspecified and change over time.
   - On a 429, wait `retry_after` and retry. Ignoring 429s is what leads to bans.
   - About 20 message edits per minute per group is a commonly observed limit, but it is not official.
4. **Telegram blog, "Topics in Groups":** https://telegram.org/blog/topics-in-groups-collectible-usernames (Nov 2022).
   - Topics "function as individual chats within the group – supporting their own shared media and notification settings".
   - Admins enable them in Group Settings.

## Practices and what the code does

| Practice | Why (source) | Implementation (config) |
|---|---|---|
| **Priority tiers.** Only high-signal alerts make a sound. | `disable_notification` exists for exactly this [1]. Alert fatigue makes people mute the whole group. | `tiers.py` (`features.priority_tiers`), three tiers below. |
| — Notify tier | | ≥ `tiers.notify_usd` ($5M), plus "largest in 30d" anomalies and matched flows (`tiers.notify_kinds`). Hyperliquid changes ≥ $25M. |
| — Silent tier | | Everything else is sent with `disable_notification`. |
| — Digest-only tier | | Exchange flows < `tiers.digest_only_below_usd` ($250K) are logged and counted in the digest but never posted. |
| **Aggregate minimum** (Aiden, Dec 5) | One line per burst instead of many small posts | Single transfers post only at ≥ $700K for exchange flows (`thresholds.exchange_flow_usd`) or ≥ $1M for other transfers. Smaller ones (≥ $25K) are summed per entity + counterparty + token + direction over a rolling 30 min (`aggregate.window_min`, our default). When the sum reaches the minimum, ONE line goes out with the count, total and tx links. Below that they're only counted in net flow and digests (`features.aggregate_flows`). |
| A message notifies only if it contains a notify-tier alert | Same as above | `tiers.batch_silent` |
| Follow-ups and the daily digest are silent; the weekly summary notifies | Low urgency [1] | `Message.silent` |
| **Quiet hours** (option, off by default) | Per-message `disable_notification` [1] | `quiet_hours: {enabled, start, end, utc_offset_hours}` makes every message silent in the window. |
| **Dedupe and coalescing** | Fewer, denser messages keep well under the per-chat and per-group limits [2] | Dedupe keys in SQLite. A 2-minute batch window (several alerts → one message), and burst grouping (same entity + exchange + direction → one line with tx¹ tx² links). |
| **Edit instead of posting** when a pattern completes | `editMessageText` [1]. An edit makes no new notification and doesn't clutter the chat. | Matched flows append a "🔗 Update: likely sold X" line to the original message. Max 3 edits per message, `telegram.max_edits_per_hour` = 10 (well below the ~20/min reported in [3]). |
| **Strict caps** | [2], [3] | Alerts 12/hour (`batching.max_messages_per_hour`). Follow-ups 4/hour. One digest per day, one weekly per week. **All kinds together ≤ 120/day** (`telegram.max_messages_per_day`). At least 1.1 s between sends (`telegram.min_gap_sec`). |
| **Respect 429 `retry_after`** | [1], [3] | Waits ≤ 10 s are retried once. Longer waits keep the message queued for the next run, and the run is never blocked. |
| **Link previews off** | Previews of tx links add noise | `link_preview_options: {is_disabled: true}` |
| **Threads per message type** (forum groups only) | `message_thread_id` [1], topics [4] | `telegram.threads: {alert: <id>, swap: <id>, followup: <id>, digest: <id>, weekly: <id>, perp: <id>, default: <id>}`. Unset means the main chat. |
| **Group → supergroup migration** | `migrate_to_chat_id` [1] | The sink retries once with the new id and stores it in state. Update the secret afterwards. |
| **Minimal API surface** | Success Bot shares this bot and owns its update stream | Only `sendMessage`, `editMessageText` and `sendPhoto`. Never `getUpdates`, `setWebhook` or `deleteWebhook` (enforced by a unit test). |
| **No pinning (decided against)** | `pinChatMessage` needs admin rights and creates a service message [1] | Not used. If Aiden wants a pinned weekly summary, pin it by hand. |

## What Aiden can do in Telegram (optional)
- **Topics** (recommended once the volume grows):
  1. Group → Edit → turn on **Topics**. This converts the group to a supergroup, and its chat id changes to `-100…`.
  2. Make the topics, e.g. *Alerts*, *Swaps & perps*, *Digests*.
  3. Send me each topic's link (right-click a message in the topic → Copy Link: `t.me/c/<id>/<thread>/<msg>`). I'll put the thread ids into `telegram.threads`.
  4. Update the `OPENGRID_TG_CHAT_ID` secret to the new `-100…` id. The watcher also detects the migration and keeps posting, but the secret should match.
  - Members can then mute or unmute each topic separately.
- **Admin rights:** not needed. The bot only sends and edits its own messages.

## Redesign additions (see MESSAGE_FORMAT.md)
- Expandable blockquotes keep the group scannable: one collapsed card per alert, details one tap away.
- Inline **URL** buttons only (no callback buttons, which would create updates for the bot that shares this token); no getUpdates / webhooks, ever.
- Pinned scoreboard is *edited* (separate `scoreboard_edit` budget, ≤ 3/hour) instead of posting new messages; pin is silent; missing admin right degrades to "unpinned", never to an error loop.
- Photos only for ≥ $5M cards and only when the caption fits 1024 characters; otherwise plain text.
