# mm-watcher — OpenGrid market-maker move watcher (v2, modular)

Watches known market-maker wallets (Wintermute, Jump, DWF, GSR, Amber, Cumberland, B2C2 …) on **Ethereum, Solana and Bitcoin** and posts short
alerts (Telegram by default) when they move funds to/from exchanges or make very large transfers, plus large Binance BTC wallet moves.
**Minimums (Dec 5, 2026): $700K exchange flows / $1M other transfers, as an aggregate threshold.** A single transfer at or above
the minimum alerts immediately. Smaller transfers (≥ $25K) of the same entity, counterparty, token and direction are summed over a
rolling 30-minute window and post as ONE line (count, total, tx links) once the sum reaches the minimum. Sub-minimum transfers never
post alone but still count in net flow, digests and history (`features.aggregate_flows`, `aggregate:` in the config; the 30 min and
$25K values are our defaults).

Other detection defaults match the live v1 script: **90 s poll, $5M Binance BTC moves,
Binance hot↔hot churn suppressed, 2-minute batching, 12 messages/hour cap, silent baseline on first start.** Differences from v1: the BTC
"external → Binance wallet" inflow alerts are **muted by default** (`binance_btc_inflow_alerts: false`) and the message features below are on.
Thresholds are *adjustable defaults*, not researched values.

Telegram safety: the Telegram sink only ever calls **`sendMessage`** — never `getUpdates`, `setWebhook` or `deleteWebhook` (another bot process may own the update stream).

## Layout
```
mmwatcher/
  config.py        YAML (+env overrides) -> Config            (no secrets in files)
  models.py        Transfer / UtxoTx (what chains emit), Alert, Message
  chains/          base.Chain interface + ethereum/base/arbitrum/bsc (evm.py + evm_providers.py), solana.py, bitcoin.py
  registry.py      watchlist + exchange labels from CSV or JSON (re-read every cycle)
  pricing.py       free price sources (mempool.space, Jupiter, Blockscout rates, CoinGecko, DefiLlama)
  rules.py         thresholds + direction classification + Binance churn filter   (pure; unit-tested)
  state.py         SQLite: dedupe, baselines/cursors, pending queue, hourly caps, wallet history, alert log, follow-up schedule
  batcher.py       queue -> 2-min batch -> hourly cap -> sinks (+ net-flow data, message_id hook)
  context.py       size-vs-median and dormancy context from SQLite history
  followups.py     ~1h price follow-up as a Telegram reply to the original alert
  digest.py        daily digest at 00:00 UTC (6 PM CST)
  labels.py / backfill.py / classify.py   exchange-tag lookup + cache, one-off re-class of old out/in rows, unlabeled-wallet class
  leaderboard.py   public Pages JSON (1h/24h/7d/30d net flow) · cards.py         card layout (headline, tags, heat bar, buttons, expandable) · scoreboard.py pinned board · recap.py 8 AM CST recap · marketdata.py + minichart.py price line / chart
  formatter.py     message templates (+ optional flags)                           (pure; unit-tested)
  sinks/           telegram (sendMessage only), webhook (JSON events for OpenGrid systems), stdout
  engine.py cli.py poll loop, heartbeat, health file, SIGTERM graceful stop, SIGHUP reload
lists/             watchlist.csv, exchanges.csv, exchanges_deposit_addrs.csv  (each row cites its source)
tests/             unit tests (formatter, rules, state/batcher, providers, message features, engine smoke)
```
Data flow: `Chain.poll() → [Transfer|UtxoTx] → Rules.evaluate() → Alert → Batcher (dedupe/batch/cap) → Sinks`.

## Deploy — Docker (recommended)
```bash
tar xzf mm-watcher.tar.gz && cd mm-watcher
cp .env.example .env && chmod 600 .env          # fill OPENGRID_TG_BOT_TOKEN and OPENGRID_TG_CHAT_ID
cp config.example.yaml config.yaml              # optional edits (thresholds, chains, sinks)
docker compose up -d --build
docker compose logs -f                          # cycle / HEARTBEAT lines
docker inspect --format '{{.State.Health.Status}}' mm-watcher
```
**Graceful restart:** `docker compose restart mm-watcher` (SIGTERM → finishes the current step, state is in SQLite on the `mmw-data` volume, so the
restart resumes where it left off and posts nothing twice). **Edit wallets/labels/thresholds without restart:** edit `lists/*.csv` or `config.yaml`;
both are re-read every cycle (or `docker kill -s HUP mm-watcher` to reload immediately).

## Deploy — systemd (no Docker)
```bash
sudo useradd -r -m -d /opt/mm-watcher mmw && sudo tar xzf mm-watcher.tar.gz -C /opt --strip-components=0   # -> /opt/mm-watcher
cd /opt/mm-watcher && sudo -u mmw python3 -m venv .venv && sudo -u mmw .venv/bin/pip install -r requirements.txt
sudo cp .env.example /etc/mm-watcher.env && sudo chmod 600 /etc/mm-watcher.env && sudoedit /etc/mm-watcher.env
sudo cp config.example.yaml config.yaml
sudo cp systemd/mm-watcher.service /etc/systemd/system/ && sudo systemctl daemon-reload && sudo systemctl enable --now mm-watcher
journalctl -u mm-watcher -f          # or /var/lib/mm-watcher/watcher.log
sudo systemctl reload mm-watcher     # SIGHUP: reload config + lists now
sudo systemctl restart mm-watcher    # graceful (SIGTERM, up to 120 s)
```


## Deploy — GitHub Actions (scheduled, no server)
`.github/workflows/watch.yml` runs `python -m mmwatcher oneshot` every 5 minutes (+ manual `workflow_dispatch`). One run = restore state → one poll cycle → send → save state.
- **State** is the SQLite DB, gzipped as the single commit on the `state` branch (`scripts/state_sync.sh pull|push`). All cross-run behaviour comes from it: dedupe, per-wallet silent baselines (only the very first time a wallet is ever seen; the very first run ever also drops any queued alerts), the pending batch queue (anything past the batch window is flushed at the start of the next run; new alerts wait out the window inside the run, but never past ~5 min after the run started; the rest is carried to the next run), hourly caps, price follow-ups (sent by whichever run is past due) and the daily digest (first run after 00:00 UTC, once per day).
- `concurrency: group: mm-watcher` serializes runs; `timeout-minutes: 8`; the poll step has its own 7-minute hard stop (`--max-seconds 380` stops polling early and still saves state).
- **Secrets** (Settings > Secrets and variables > Actions): `OPENGRID_TG_BOT_TOKEN`, `OPENGRID_TG_CHAT_ID`; optional `ETHERSCAN_API_KEY`, `HELIUS_API_KEY` (public Solana/Ethereum endpoints are rate-limited more aggressively from shared runner IPs).
- Scheduled runs can start 5-15+ minutes late at busy times. GitHub disables schedules after 60 days without repo activity; the state-branch push every run counts as activity, but check the Actions tab if alerts stop.
- Cutover from another running watcher: both would post new alerts. Stop the old one once the first Action run has posted a real alert. Do not run two watchers with the same bot long-term.
- Public repo: the wallet/exchange lists and the `state` branch (alert history, public on-chain data) are public. No secrets are ever written to either.
- Local equivalent: `MMW_STATE_DIR=./data python -m mmwatcher oneshot` (use `MMW_SINKS=stdout` for a dry run).

## Message features (each is a flag under `features:` in config.yaml, all on by default)
| flag | what it does |
|---|---|
| `group_bursts` | same entity + exchange + direction + chain inside one batch → one line: `5 transfers, 4.9K XYZ, $625K total (largest $150K) … tx¹ tx² tx³ tx⁴ tx⁵` |
| `chart_links` | `📈` link after the line: DexScreener for tokens, TradingView for BTC/ETH/SOL/BNB, none for stablecoins. Solana token symbols are resolved via Jupiter's free token search |
| `net_flow_line` | when an entity alerts, appends its 1h net exchange flow (deposits − withdrawals) from the SQLite alert log |
| `size_context` | `14× median (7d)` vs that wallet's median transfer (≥ `history.min_usd`) over 7 days; omitted unless ≥ `history.min_samples` (10) prior transfers exist. 🔥 at ≥ 10× |
| `dormancy_context` | `💤 first move in 10d` when the wallet's previous ≥ $10K move was ≥ 7 days ago (needs a prior record; Ethereum/Bitcoin pre-load history from the baseline poll, Solana builds it over time) |
| `followups` | ~1h after an alert is posted, one reply to the **original Telegram message** with the % price change since the alert. Uses `sendMessage` + `reply_parameters` only (message_id stored in SQLite). Only deposits/withdrawals ≥ $1M, non-stablecoin, max 4 per hour (own cap, separate from the alert cap); several alerts of one message/asset are merged into one reply |
| `priority_tiers` | only high-signal alerts notify (≥ `tiers.notify_usd` $5M, 30-day anomalies, matched flows); the rest are sent silently (`disable_notification`); exchange flows < `tiers.digest_only_below_usd` ($250K) are never posted, only counted in the digest. Optional `quiet_hours`. See `docs/BOT_PRACTICES.md` |
| `matched_flows` | deposit token X to exchange E and withdraw stables from E within `matched_flows.window_hours` (**12h, our default**) at ≥ 50% of the size (or the reverse) → `🔗 likely sold X` / `likely bought X`; the original Telegram message is **edited** (editMessageText) with an update line, the later alert notifies. Still an inference |
| `trade_flow` | the 1h follow-up adds Binance spot taker-buy share for the pair since the move vs the prior 24h (public `data-api.binance.vision` klines, majors in `trade_flow.symbols`). Market-wide: it cannot attribute volume to the wallet, and says so |
| `dex_swaps` | decodes DEX swaps by watched wallets: EVM = the wallet sent asset A and received asset B in one tx (no exchange leg), confirmed against Uniswap V2/V3/V4, Balancer, Curve Swap events in the tx logs when possible; Solana = balance deltas inside one tx + DEX program id (Jupiter, Raydium, Orca, Meteora, Pump). `🟣 Wintermute BOUGHT ETH on Uniswap V3-style … on-chain swap (definite)` ≥ `swaps.min_usd` ($500K) |
| `base_rates` | **off**: the historical base-rate line is never shown in posts (nothing passed strict testing) |
| `holdings` | balance snapshots of tracked wallets, `holdings.wallets_per_run` (4) per run round-robin; shown in the digest and weekly report. **Covers tracked wallets only** |
| `anomaly_30d` | `🚨 largest Wintermute deposit in 30d` when an alert beats every alerted move of that entity+kind in 30 days (needs ≥ 10 prior) → notify tier |
| `weekly_report` | Monday 00:00 UTC (Sunday 6 PM CST): chart image (`sendPhoto`) of per-entity daily net exchange flow + holdings w/w; first start waits a week |
| `hyperliquid` | positions of **publicly attributed** Hyperliquid accounts in `lists/hyperliquid.csv` (each row cites its source; Wintermute, Cumberland, Jump, B2C2 as of Dec 2026, medium/low confidence); one public `clearinghouseState` call per account per run; per-coin notional change ≥ $10M vs a ≥ 1h-old anchor → one 📐 line per account |
| `daily_digest` | one message per day at 00:00 UTC (= 6 PM CST): per-entity deposits/withdrawals/net, Binance BTC moves, largest flows, quiet entities. Not sent on the first start (waits for the next boundary). Fixed UTC time, so it reads 7 PM during US daylight time |
| `card_layout` + `heat_bar`, `price_line`, `url_buttons`, `expandable`, `sort_by_usd` | the card redesign: headline with size badge, DEPOSIT/WITHDRAWAL/TRANSFER/INTERNAL tag, heat bar, price line, inline URL buttons, tap-to-expand details, biggest first. See `docs/MESSAGE_FORMAT.md` |
| `scoreboard` | one pinned message with each firm's 24h net exchange flow, edited about every 20 min (needs the bot's **Pin messages** admin right to pin) |
| `mini_chart` | 🐋 ($5M+) cards go out as a photo: ~6h price chart with the transfer marked, the card as caption |
| `daily_recap` | 8 AM CST: top moves, net flow per firm, price since each "possible sell/buy" guess (neutral, not proof) |
| `leaderboard` | public GitHub Pages page (https://aidenrichtwitter-glitch.github.io/mm-watcher/) of net exchange flow per firm over 1h / 24h / 7d / 30d; a 📊 Leaderboard URL button on cards, the scoreboard and the recap. Republished at most every 15 min as a single-commit `gh-pages` branch |
| `unknown_flows` | transfers to/from **unlabeled** wallets (not an exchange, not a tracked firm) are their own category: card label "to/from unknown wallet · possible client/OTC" (unconfirmed), separate leaderboard columns, scoreboard/recap lines; **never** mixed into the exchange net. Same $1M post / $25k part floor, silent tiers and 120/day · 12/hour caps as other transfers; in a capped hour exchange flows go out first. Named deposit forwarder contracts are included, DEX/router contracts stay ignored. `labels:` (cached Blockscout metadata lookups) also recognises untagged exchange hot wallets / "X Deposit" addresses; old rows are re-classed once by `backfill.py` |
| `exchange_whales` | **exchange whale moves**: standalone moves of an exchange's own BTC wallets (Binance by default), alerted at >= $5M, **notify only at >= $100M** (🚨 badge at >= $1B), silent below; ranked together with everything else in the recap's Top moves (type tag), own "Exchange whale moves" section (internal reshuffle / apparent external) on the recap, scoreboard and leaderboard, never in the MM net. Binance's 10 new cold addresses are in `lists/exchanges.csv`, so cold→cold moves read as "internal reshuffle (not a trade)". More exchanges: `docs/MESSAGE_FORMAT.md` ("Exchange whale moves"). Off = the old always-silent behaviour |
| `topics_routing` | **off by default**: route BTC / ETH / Stables / Hyperliquid / Digest to forum topics (`telegram.topics`) |
`format.entity_emoji` / `format.hashtags` (also on) add 🧊/🦘… per firm and `#Wintermute`. `python -m mmwatcher once --sink stdout --force-followups --digest-now` previews follow-ups and the digest without waiting.

## Research jobs (separate daily workflow, never in the 5-minute run)
`.github/workflows/research.yml` (daily 09:17 UTC + manual) runs, with its own concurrency group so alerts keep flowing:
- `python -m research.discover` – **wallet auto-discovery**: addresses that received ≥ $100K from a tracked MM wallet (Ethereum) and then sent funds to a known exchange → `research/candidates.csv` on the `research` branch. **For review only; nothing is auto-added.**
- `python -m research.track_record` – the **pre-registered** track-record study (`docs/PREREG_track_record.md`) → `research/track_record.json` + `.md` on the `research` branch. The cron run reads the JSON (read-only) for the `base_rates` line.

## Telegram practices
See `docs/BOT_PRACTICES.md` (sources + how each practice is applied) – tiers, silent messages, quiet hours, caps, 429 handling, edits, forum threads (`telegram.threads`), and what to change in Telegram to use Topics.

## Health / heartbeat
* `watcher.log` (rotating) gets `cycle N done in Xs …` every poll and a `HEARTBEAT cycles=… pending=… msgs_1h=… wallets=… http_ok/http_fail` line every `heartbeat_minutes` (10).
* `health.json` in the state dir is refreshed every ~10 s. `python -m mmwatcher health` exits 0 if a cycle finished in the last `max(10 min, 4×poll)` (used by the Docker HEALTHCHECK); `python -m mmwatcher status` prints it.
* Only one instance can run per state dir (file lock). **Do not run v2 against the same Telegram group while the v1 script is still running** — stop v1 first (`./watcherctl.sh stop` in `mm-alerts/`). The two keep separate dedupe state, so running both would double-post.

## Dry runs / testing
```bash
python -m mmwatcher demo                                   # offline: made-up example data -> formatted messages
MMW_STATE_DIR=/tmp/mmw python -m mmwatcher once --sink stdout --cycles 2 --lookback-minutes 60
#   once = real polls, prints what WOULD be posted; --lookback-minutes treats the last N minutes as "new" on the baseline cycle (stdout only, refused with telegram)
pytest -q                                                  # unit tests, no network needed
#   add --force-followups --digest-now (stdout only) to preview the 1h price follow-up and the daily digest immediately
```
## First start
On first start each wallet/address is **baselined**: the current position is recorded and nothing historical is posted. A new wallet added to `watchlist.csv` later is baselined the same way.

## Configuration
`config.example.yaml` documents every key. Environment (secrets and overrides):

| env | purpose |
|---|---|
| `OPENGRID_TG_BOT_TOKEN`, `OPENGRID_TG_CHAT_ID` | Telegram sink (required when `telegram` is a sink) |
| `ETHERSCAN_API_KEY` | optional: Ethereum provider becomes Etherscan V2 (`provider: auto`) instead of flaky free Blockscout |
| `HELIUS_API_KEY` or `SOLANA_RPC_URL` | optional: keyed Solana RPC (removes the public-RPC sampling limit; raise `max_tx_per_wallet_cycle`) |
| `MMW_WEBHOOK_URL`, `MMW_WEBHOOK_SECRET` | webhook sink (add `- type: webhook` to `sinks`) |
| `MMW_SINKS`, `MMW_CHAINS`, `MMW_STATE_DIR`, `MMW_LISTS_DIR`, `MMW_CONFIG`, `MMW_POLL_INTERVAL_SEC` | overrides |

Edit wallets in `lists/watchlist.csv` (`enabled` = 1/0); exchange labels in `lists/exchanges.csv` (columns `chain,address,exchange,kind,confidence,por_balance_btc,source,source_link`; for Binance BTC `kind` = `cold`/`reserve`/`hot` drives the churn filter). `.json` lists with the same keys also work.
Reuse in other OpenGrid systems: add the `webhook` sink (body `{"version":1,"text":…,"events":[{key,ts,chain,kind,entity,cp,usd,amt,tx,extra}]}`, optionally HMAC-signed), or import `mmwatcher.rules` / `mmwatcher.chains.*` as a library.

## Adding chains (Base is on for B2C2's EOA; Arbitrum, BNB Chain are pre-wired but **disabled**)
`chains/evm.py::EvmChain` is generic. To switch one on: (1) add watchlist rows with `chain=base` (and exchange rows with `chain=base`), (2) set `chains.base.enabled: true`.
Data providers (`chains/evm_providers.py`): **Blockscout** (`https://base.blockscout.com/api/v2`, `https://arbitrum.blockscout.com/api/v2` — free, same API as Ethereum; they returned HTTP 403 from the build box, so test from the server) or **Etherscan V2** (`provider: etherscan`, `ETHERSCAN_API_KEY`; Base/Arbitrum/BSC need a paid plan, BSC has no free explorer API we could use). Unlabeled-chain tokens are priced through DefiLlama.
Any other chain (Tron, Hyperliquid, …): subclass `chains.base.Chain`, return `Transfer`/`UtxoTx` objects, register in `chains/__init__.py`; rules/sinks/state need no changes.

## Known gaps (same as v1)
Address rotation is missed, and an exchange deposit address nobody has tagged shows up as an "unknown wallet" flow (tracked separately, not as an exchange deposit); Solana exchange labels are thin and busy bot wallets are sampled on the public RPC; Blockscout is flaky (retried with per-wallet backoff); Ethereum "large transfer" ignores transfers whose counterparty is a contract (DEX/bridge legs); Bitcoin alerts fire on first sight (including unconfirmed); direction labels (sell/buy) are guesses; BTC "external → Binance wallet" can be Binance's own deposit sweeps (muted by default; enable with `binance_btc_inflow_alerts: true`). Follow-up price = current free-API price (CoinGecko/Jupiter/DefiLlama/mempool.space), so it is approximate and skipped if no price is found; size/dormancy context only counts transfers ≥ $10K the watcher has seen (history starts at first deployment plus the baseline page).

## Related tools & docs

- [OpenGrid](https://opengrid.us) — non-custodial automated grid trading; Solana is live via Jupiter.
- [How a Solana grid bot works](https://docs.opengrid.us/articles/02-how-a-solana-grid-bot-works.html)
- [Non-custodial Solana Volume Bot](https://docs.opengrid.us/articles/93-solana-volume-bot-non-custodial-atomic-cycles.html)
- [OpenGrid documentation](https://docs.opengrid.us/)
