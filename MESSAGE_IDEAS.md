# Message ideas for the "Market maker moves" group

> **STATUS (Dec 4, 2026): all 8 ideas are IMPLEMENTED in the v2 package (`mm-watcher/`)** — each behind a flag in `features:` / `format:` (all on by default).
> The live v1 watcher is unchanged; these appear once v2 is deployed. Sample output from a real dry-mode run is in `mm-watcher/docs/dryrun-features-sample.txt`.
>
> | # | idea | status | flag |
> |---|---|---|---|
> | 1 | group bursts, numbered `tx¹ tx²…` links | ✅ implemented | `features.group_bursts` |
> | 2 | net-flow footer per entity (1h) | ✅ implemented (1h window; 24h view is in the digest) | `features.net_flow_line` |
> | 3 | size vs the wallet's 7-day median (≥10 prior transfers) | ✅ implemented | `features.size_context` |
> | 4 | "first move in N days" | ✅ implemented | `features.dormancy_context` |
> | 5 | entity emoji + hashtags | ✅ implemented (now on by default) | `format.entity_emoji`, `format.hashtags` |
> | 6 | price follow-up reply ~1h later | ✅ implemented (own cap: 4/hour, deposits/withdrawals ≥ $1M, no stablecoins) | `features.followups` |
> | 7 | daily digest | ✅ implemented, 00:00 UTC = 6 PM CST | `features.daily_digest` |
> | 8 | resolved token symbols + chart link | ✅ implemented (symbols via Jupiter; DexScreener/TradingView link) | `features.chart_links` |
>
> Also changed in v2: BTC "external → Binance wallet" alerts are muted by default (`thresholds.binance_btc_inflow_alerts: false`).
> The "before/after" examples below are the original proposals (real = our log, example = made-up numbers).

Current format (live since 20:04 CST on Dec 4): one line per move + a short `tx` link, batched every ~2 minutes, e.g.

    🟠 Wintermute → Binance: 126 BTC ($5.54M) on Bitcoin · deposit, possible sell (guess) tx

**Keeping:** the emoji direction code (🟠 deposit / 🟢 withdrawal / 🔷 large transfer / 🟡 Binance wallet move), the "(guess)" wording, and the short `tx` link
(every idea below keeps the link as the last word of the line).
"Real" = taken from our own watcher.log (Dec 4, 20:09–21:09 CST). "Example" = made-up numbers, clearly marked.

What we saw in the first hour (29 alerts posted) that motivates these: bursts of near-identical lines, a Solana token shown as a raw mint (`Xs3oZw…qpH8`),
and no sense of whether a move is big or normal for that firm.

---

## 1. Group bursts into one line  *(biggest readability win)*
**Before (real, 5 lines):**

    🟢 Bybit → Wintermute: 894 Xs3oZw…qpH8 ($115.16K) on Solana · withdrawal, possible buy (guess) tx
    🟢 Bybit → Wintermute: 902 Xs3oZw…qpH8 ($116.19K) on Solana · withdrawal, possible buy (guess) tx
    🟢 Bybit → Wintermute: 945 Xs3oZw…qpH8 ($121.73K) on Solana · withdrawal, possible buy (guess) tx
    🟢 Bybit → Wintermute: 949 Xs3oZw…qpH8 ($122.25K) on Solana · withdrawal, possible buy (guess) tx
    🟢 Bybit → Wintermute: 1.16K Xs3oZw…qpH8 ($149.82K) on Solana · withdrawal, possible buy (guess) tx

**After (same data, summed; token symbol resolved — see #8):**

    🟢 Bybit → Wintermute: 5 transfers, $625K total (largest $150K) on Solana · withdrawal, possible buy (guess) · tx¹ tx² tx³ tx⁴ tx⁵

Rule: same entity + same exchange + same direction + same chain inside the batch window → one line. Costs nothing extra to compute (the batcher already has the batch).

## 2. Net-flow footer per entity (1h and 24h)
**Before:** each line stands alone, so you have to add them up yourself.
**After (real numbers: Wintermute, 20:09–21:09 CST, from our log):**

    🧊 Wintermute · net exchange flow last 1h: −$9.3M (deposits $10.4M · withdrawals $19.6M) → net coins LEAVING exchanges (guess: accumulating)

Shown as a footer on the message, or only when |net| crosses a threshold. The SQLite state in v2 already stores every posted alert, so this is one query. The
sign convention (deposits − withdrawals) is the same direction logic as the 🟠/🟢 labels, so it inherits the "guess" caveat.

## 3. Size vs. the wallet's own normal
**Before (real):** `🟢 Binance → Wintermute: 11.19K ETH ($15.23M) on Ethereum · withdrawal, possible buy (guess) tx`
**After (example multiple — we'd compute the real median from stored history):**

    🟢 Binance → Wintermute: 11.19K ETH ($15.23M) on Ethereum · withdrawal, possible buy (guess) · 🔥 14× its median transfer (7d) tx

A size tier also helps skimming: no mark under 3×, 🔥 at ≥10×, ⚠️ at the all-time top for that wallet. Fixes the "is this unusual?" question the current $ threshold can't answer.

## 4. "First move in N days" context
**Before:** a dormant wallet waking up looks like any other line.
**After (example; DWF's `0xddAc…0374` really was last active Nov 24, 21:42 CST per our list):**

    🟠 DWF Labs → Binance: 800K USDT ($800K) on Ethereum · deposit, possible sell (guess) · 💤 first move from this wallet in 10 days tx

Only shown when the gap is ≥ 7 days (configurable), so it stays rare and meaningful.

## 5. Entity emoji + hashtags (filter / mute in Telegram)  *(already a template flag)*
**Before (real):** `🟢 Coinbase → Jump Trading: 306 ETH ($420.45K) on Ethereum · withdrawal, possible buy (guess) tx`
**After (`format.entity_emoji: true`, `format.hashtags: true` — implemented in v2, now on by default):**

    🟢 Coinbase → 🦘 Jump Trading: 306 ETH ($420.45K) on Ethereum · withdrawal, possible buy (guess) #JumpTrading tx

Each firm gets a recognisable icon (map is editable in config) and a hashtag, so Telegram search (`#Wintermute`) shows one firm's history and people can mute noisy ones.
(Hashtag sits before the `tx` link.)

## 6. Price follow-up reply ~1h later
**Before:** we say "possible sell", then never learn whether the market agreed.
**After (example numbers; sent as a reply to the original message with `sendMessage` + `reply_to_message_id`, so still no other Telegram method):**

    ↩️ 1h later · BTC $44,090 → $43,610 (−1.1%) since Wintermute's 126 BTC deposit to Binance — price drifted down (not proof the deposit sold) tx

Needs the original `message_id` from the first `sendMessage` response (stored in SQLite) and a price lookup (already have one). Over weeks this also gives a rough hit-rate for the "possible sell/buy" guess.

## 7. Daily digest (e.g. 08:00 CST)
**Before:** nothing summarising the day; the group can be 40+ lines.
**After (example layout; the Wintermute line uses the real last-hour figures only as filler):**

    📊 MM digest · Dec 4, 08:00–08:00 CST
    Wintermute   deposits $10.4M · withdrawals $19.6M · net −$9.3M   (14 moves)
    Jump Trading deposits  $0.0M · withdrawals $0.9M  · net −$0.9M   (3 moves)
    Largest: 🟢 Binance → Wintermute 11.19K ETH ($15.2M) tx
    Quiet today: GSR, Amber, DWF

One scheduled message per day; lets us raise per-move thresholds without losing the big picture.

## 8. Resolved token symbols + chart link
**Before (real bug):** `🟢 Bybit → Wintermute: 894 Xs3oZw…qpH8 ($115.16K) on Solana · withdrawal, possible buy (guess) tx` — unknown Solana tokens show as a shortened mint.
**After (symbol lookup is already fixed in v2 via Jupiter's free token search; the chart link is the proposed addition; example symbol shown as `TOKEN`):**

    🟢 Bybit → Wintermute: 894 TOKEN ($115.16K) on Solana · withdrawal, possible buy (guess) · 📈 chart tx

`📈 chart` = Dexscreener link for the token mint/contract. For ETH/BTC/stables no chart link (noise).

---

### Suggested starting bundle
#1 (burst grouping) + #8 (symbols/chart) + #2 (net-flow footer) fix the biggest readability problems with the least new state. #5 is already switchable. #3/#4/#6/#7 need stored history, so add them once v2 has run for a week.

### Related noise notes (from the first hour)
* BTC "external → Binance wallet" alerts (e.g. 200 BTC in from `1Ejb…`, 199.99999 BTC out to a Binance reserve address) look like **Binance sweeping its own deposit addresses**, so "possible sell" is misleading there. v2 has `thresholds.binance_btc_inflow_alerts: false` to mute them.
* Per-hour cap is 12 messages; B2C2 and Jump Trading exchange withdrawals alone can fill it. Raising `exchange_flow_usd` to $250K–$500K, or applying #1, are the quickest fixes.
