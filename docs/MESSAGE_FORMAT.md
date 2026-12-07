# Message format (redesign, Dec 2026)

Everything below is a feature flag under `features:` (see `config.example.yaml`). All are **on by default except `topics_routing`**. Switching `card_layout`
off gives the previous one-line messages. Caps are unchanged: 120 messages/day, 12 alert messages/hour, 10 matched-flow edits/hour; the tiers
(notify only for big/anomalous/matched, everything else silent) are unchanged.

## Card (one per alert / burst)

```
🐋 $5.56M BTC deposit                  <- line 1: badge, bold USD amount, token, direction
🧊 Wintermute → Binance                <- line 2: entity and counterparty
📥 Bitcoin · BTC $91,240 (−0.8% 1h)    <- line 3: tag icon, chain, price at alert time
possible sell · 🟥🟥🟥⬜⬜ 5.2×          <- label guess + heat bar (heat only if the wallet has history)
▾ tap to expand: native amount, tx · 📈 · 👛 links, dormancy, "+N smaller moves", 1h net flow per firm
Direction labels are guesses from      <- the ONE disclaimer (italic)
on-chain flow, not confirmed trades.
#Wintermute                            <- hashtags: one final line
[🔎 Tx] [📈 Chart] [👛 Wallet]
[📊 Leaderboard] [⚡ Trade on OpenGrid]
```

Mobile first: ~35 characters per line, no card line wraps past 2 lines, one blank line between cards, `NBSP` inside "BTC $91,240" and "(−0.8% 1h)" so they never split.
Only the Telegram HTML subset `b`, `i`, `a`, `blockquote expandable` is used. `tests/test_redesign.py` fails if a rendered line (links reduced to their label) passes 60 characters.
Net-flow lines are one short line each: `🧊 Wintermute 1h: −$9.73M net (leaving exchanges)`.

| Piece | Rule |
|---|---|
| Size badge | 🐟 < $1M · 🐬 $1M–$5M · 🐋 ≥ $5M (`card.dolphin_usd`, `card.whale_usd`; display choices, not researched values) |
| Direction | `→ Exchange` for deposits/outgoing, `← Exchange` for withdrawals/incoming, `SOLD/BOUGHT X on Venue` for DEX swaps |
| Tags | 📥 DEPOSIT · 📤 WITHDRAWAL · 🔁 TRANSFER · 🟡 INTERNAL (Binance wallet reshuffles) · 🟣 SWAP · 📐 PERPS |
| Heat bar | one 🟥 per doubling of the move vs the wallet's own 7-day median (1×→1 … 16×+→5 cells). Hidden when there is no history (`history.min_samples`) |
| Price line | Binance klines (`data-api.binance.vision`, then `api.binance.com`), falling back to Coinbase candles; if none answer, the price implied by the alert itself (USD ÷ amount) without a 1h change; none for stablecoins. Never invented |
| Matched-flow / 30-day-anomaly badges | stay visible on the collapsed card (they are the high-signal ones) |
| Base-rate lines | **never shown**: `features.base_rates` is off (the badge is not even computed) and the card layout ignores any `base:` badge. No hit-rate percentage appears anywhere in posts |
| Links | shortened (`tx`, `tx¹ tx²`, `📈`, `👛`) inside the expandable part |

**Buttons** are URL buttons only (`inline_keyboard` with `url`). Never callback buttons: those create `callback_query` updates that the other bot sharing this token would
have to consume. A batch gets buttons for its single biggest move. Wallet = explorer page of the market-maker address (Etherscan, Solscan, mempool.space, Basescan, Arbiscan, BscScan, Hypurrscan).

**Batches**: header `Market maker moves (N)`, cards sorted by USD (biggest first), top `card.top_n` (5) shown, the rest folded into one
`➕ +N smaller moves · $X total · largest $Y · tx¹ tx²…` line inside the expandable part, which also holds the net-flow lines and the footer.
If the HTML would exceed Telegram's 4096 limit, fewer cards are shown.

**Whale chart** (`mini_chart`): a 🐋 card whose asset has candles is sent with `sendPhoto`: ~6h of 5-minute closes (3h before, up to 3h after, clipped to now), the transfer
marked, the card as the caption. Captions are limited to 1024 characters; a longer card (big batches, long badges) is sent as plain text without the chart. If `sendPhoto` fails for any reason the card is re-sent as text.
Matched-flow upgrade edits use `editMessageCaption` for photo cards and always re-send the buttons.

## Transfers to / from unlabeled wallets

A large transfer whose counterparty is neither an exchange nor a tracked firm is its own category (not an exchange deposit/withdrawal, not in the exchange net):

```
🐬 $2.4M USDC transfer
🧊 Wintermute → 0x2222…2222
🔁 Ethereum
to unknown wallet · possible client/OTC      (inflow: "from unknown wallet · …")
🟥🟥⬜⬜⬜ 3.1×                                (heat bar, own line, only with history)
```
plus one italic note ("Unlabeled wallet: not matched to an exchange or a tracked firm. Client/OTC is a possibility, not confirmed.") and a 👤 link to the counterparty in the expandable part.
Thresholds, silent tiers, grouping and the 120/day · 12/hour caps are the ones every transfer uses; in a capped batch exchange flows are sent before these. The pinned scoreboard and the recap list them in a separate "Unlabeled wallets (not in net)" block; the leaderboard has separate columns (`unlabeled`, `unlabeled_breakdown`, `totals_unlabeled`).
Switch off with `features.unknown_flows: false`.

## Exchange whale moves

Standalone moves of an exchange's own BTC wallets (kind `bmove`; Binance cold/reserve/hot from `lists/exchanges.csv`) are a **separate category**: they are never part of the
market-maker net exchange flow, the MM leaderboard `windows` / `totals`, or any firm's numbers.

```
🚨🐋 $3.03B BTC internal move             (🚨 at >= tiers.exchange_whale_loud_usd, $1B)
Binance internal: cold → cold
🟡 Bitcoin · BTC $45,900
internal reshuffle (not a trade)           (external: "apparent external · not necessarily a sale")
```
- **internal** = every destination is one of the same exchange's listed wallets; **external** = part or all goes to another address (client withdrawal, OTC, another exchange); **inflow** = from outside into its wallets (muted by default). Old rows are classified from their text, and a one-off backfill re-checks old "external" cold/reserve rows against the current list (so moves into Binance's newly published cold wallets turn internal).
- **Alerts** (our own defaults, adjustable under `tiers:`): logged and posted from `thresholds.binance_btc_move_usd` ($5M) up; **notification at >= `exchange_whale_notify_usd` ($100M)**, silent message below. Same bar for internal and external. Quiet hours and the 12/hour · 120/day caps apply as for every alert; data is logged before posting so a cap never drops it. In a capped batch notify-tier moves go first; silent whale moves share the second class with unlabeled-wallet transfers (so ~40/day hot-wallet flows cannot crowd out tracked-firm flows) and are promoted after `batching.promote_after_min` (45) minutes so they do not starve. A batch that includes one is headed "Large moves".
- **Recap**: Top moves ranks every large movement together by USD, each with a type tag (`🏦 Binance internal`, `🏦 Binance external`, `MM · exchange`, `MM · unlabeled`, `MM · swap`, ...); an "Exchange whale moves" block (internal / external per exchange) sits after the net and unlabeled blocks. **Scoreboard**: one summary line + the same block in the expandable part. **Leaderboard**: JSON key `exchange_whales` (per window: per-exchange class totals, overall totals, largest moves) and its own section on the page.
- **Adding another exchange (BTC)**: add its wallets to `lists/exchanges.csv` with `kind` cold / reserve / hot (hot wallets are polled when `por_balance_btc` >= `binance_btc_poll_min_balance_btc`), and put its name in `thresholds.exchange_whale_exchanges`. Nothing else changes. ETH / Tron / BSC exchange wallets are NOT covered yet: the EVM pollers only watch watchlist wallets (they need a "poll these exchange addresses" path, a price source per token, and a rate-limit budget), and Tron has no poller at all.
Switch off with `features.exchange_whales: false`.

## Scoreboard (pinned)

One message: each firm's 24h net exchange flow with a 5-cell bar (🟥 = net into exchanges, 🟩 = net out of exchanges, ⬜ = within 5% of balanced; bar length is relative to the biggest firm),
quiet firms listed, per-firm deposits/withdrawals + the all-firm total inside the expandable part, and `🕒 Updated Dec 5, 11:35 AM CST`.

* Created once (silent). Its message_id lives in state key `scoreboard`; pinned with `disable_notification`.
* **Pinning needs the bot to be a group admin with "Pin messages".** If it is not, the scoreboard is still created and edited; the failure is logged
  (`SCOREBOARD NOT PINNED`) and stored (`scoreboard.pin.err` in state), and pinning is retried every `scoreboard.pin_retry_hours` (6) so it starts working once the right is granted.
* Edit pace: at most one edit per `scoreboard.min_interval_min` (20 min → ≤ 3/hour), only when the numbers changed, otherwise refreshed hourly so "Updated" stays honest.
  Counted as kind `scoreboard_edit`: **separate** from `telegram.max_edits_per_hour` (matched-flow edits are never starved) and not part of the 120/day cap (only its one-time creation is).
* Three failed edits in a row (e.g. the message was deleted) → a new scoreboard is created (and pinned).

## Daily recap (8 AM CST)

Top 5 moves of the last 24h, net exchange flow per firm, and (expandable) how each "possible sell / possible buy" guess looked in price since the alert (largest 6 priced, non-stablecoin flows).
Worded neutrally with a reminder that price change is not proof of a trade or of cause. **No hit-rate or "played out X of Y" numbers**: none passed strict testing (`PREREG_track_record.md`).

Schedule: with 5-minute one-shot runs the first run at or after 08:00 CST (fixed UTC−6; 9 AM during US daylight time) posts it and sets `recap:last` = that CST date, so it posts once per day. A run that comes late still posts it that day. The very first start only sets the flag (no stale recap).
The 6 PM CST digest and the Sunday weekly report are unchanged.

## Topics routing (off)

`features.topics_routing: true` plus ids in `telegram.topics` (`BTC`, `ETH`, `Stables`, `Hyperliquid`, `Digest`) route messages by the asset of the biggest move
(WBTC/cbBTC count as BTC, WETH/stETH as ETH; other tokens go to the general topic). Digest = digest, weekly, scoreboard, recap. Price follow-ups are replies and stay in the topic of the message they answer.
Unset ids are ignored, so enabling it half-configured never fails. The group must have Topics switched on (Telegram then migrates it again: update `OPENGRID_TG_CHAT_ID`; the bot remembers the new id meanwhile).

## Previewing locally

`python -m mmwatcher demo --samples [--png-dir DIR]` prints a whale card, a batch, the scoreboard and the recap with made-up data through the stdout sink (no network, nothing posted) and can write a sample chart PNG.


## Leaderboard (GitHub Pages)

Public page: https://aidenrichtwitter-glitch.github.io/mm-watcher/ (`leaderboard.url`). Net exchange flow per tracked firm over 1h, 24h, 7d and 30d (deposits, withdrawals, net), with a per-chain/token breakdown. Times in CST. Same disclaimer as the scoreboard; **no hit-rate percentages**. Windows longer than the collected history show "collecting data since &lt;date&gt;".

Each oneshot run writes `data/leaderboard.json`. `scripts/pages_sync.sh` force-pushes it with `pages/index.html` as the only commit on `gh-pages` (history never grows), at most every `leaderboard.min_interval_min` (15). A change to the HTML is published immediately. The page is a single static file (dark, mobile-first, no external trackers or fonts) that fetches `leaderboard.json`.

A **📊 Leaderboard** URL button (never a bot command, never callback data — Success Bot already owns the update stream on this token) is added:
- on alert cards, second row next to Trade on OpenGrid (Tx / Chart / Wallet stay on the first row, tidy on a phone);
- on the pinned scoreboard (the next edit attaches `reply_markup`; a button-set change is allowed even inside the 20-minute edit interval);
- on the daily recap.

Each firm row also shows **to unlabeled wallets / from unlabeled wallets** on its own line (sortable), with a second table per asset; the exchange net and bar never include them.

Switch off with `features.leaderboard: false`.
