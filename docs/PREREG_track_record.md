# Pre-registration: market-maker exchange-flow track record

**Registered:** 2026-12-05 (America/Chicago), committed to branch `upgrades` and pushed BEFORE the analysis script
(`research/track_record.py`) was written or run. Git history is the timestamp. Any later change to the choices below
gets a new version of this file and is reported as a change. Results are not used to pick horizons, thresholds or cells.

## Question
After a tracked market-maker wallet deposits a token to an exchange (or withdraws one), how often was the token's price
lower (or higher) a fixed time later? This is a descriptive base rate. It is not a trading signal and not a causal claim.

## Data (fixed before looking)
- **Wallets:** the enabled rows of `lists/watchlist.csv` on Ethereum and Bitcoin. Solana is excluded because of public RPC cost.
- **History:** Ethereum via Blockscout `token-transfers` and coin `transactions`. Each wallet gets up to 40 pages of 50 items, newest first.
  Bitcoin via mempool.space `/address/{a}/txs/chain`, up to 20 pages of 25 per address.
  This reaches back only as far as those pages go. Busy wallets will cover days to weeks, not years. That limit is reported.
- **Exchange addresses:** `lists/exchanges.csv` + `lists/exchanges_deposit_addrs.csv`, as used by the live rules.
- **Events:** a transfer between a watched wallet and an exchange address.
  - Watched wallet sends to an exchange = **deposit**. Exchange sends to a watched wallet = **withdrawal**.
  - USD value at the event must be **≥ $100,000**. USD = amount × the Binance price used for P0 below.
- **Tokens:** only tokens with a Binance spot `<SYMBOL>USDT` pair from `data-api.binance.vision`. Stablecoins are excluded.
  WETH counts as ETH and WBTC as BTC. Native ETH and BTC are included.
- **Collapsing:** events with the same entity, token, direction and UTC clock hour are merged into ONE event (USD summed).
  This avoids counting one batch of transfers many times.
- **Prices:** Binance 1h klines. **P0** = open of the first hourly bar that starts after the event timestamp.
  **Ph** = open of the hourly bar starting at P0's bar time + h.
- **Horizons:** **1h, 4h, 24h**, fixed now.
- **Resolution:** only events whose 24h horizon has passed at run time.

## Outcomes and cells
- For each event and horizon: **lower** = Ph < P0; **higher** = Ph > P0; ties are dropped and their count reported.
- **Cells:**
  - (a) entity × token × direction × horizon.
  - (b) entity × direction × horizon, all tokens pooled.
  - (c) all entities × direction × horizon.
  - Every cell with n ≥ 1 is reported, including small and uninteresting ones.
- **Reported per cell:**
  - n, and % lower for deposits or % higher for withdrawals, with both shares in the table.
  - Wilson 95% CI.
  - Two-sided exact binomial p-value vs 50%.
  - The token's unconditional share of lower/higher moves for the same horizon over the same date span, as context.
- **Multiple comparisons:** the total number of cells tested (m) is printed. A cell is called "significant" only if p < 0.05 / m (Bonferroni).
  Overlapping 24h windows and clustered events are not independent, so the CIs are optimistic. That is stated with the results.

## Use in alerts
- **Where the line appears:** on deposit/withdrawal alerts only.
- **Which cell:** the **24h** cell for entity × token × direction. If that cell has n < 30, the entity × direction pooled cell is used.
- **Threshold:** shown only when the chosen cell has **n ≥ 30**.
- **Label:** "historical base rate (n, 95% CI), not a prediction". Shown whether or not the cell is significant.
- **When data is short:** if no cell reaches n ≥ 30, no line is shown and the report says the data is insufficient.


## Amendment 1 (Dec 5, 2026, ~10:55 AM CST, written before any results were produced or seen)
Operational only; the hypotheses, cells, horizons, statistics and display rule are unchanged.
- Price history is fetched token by token in order of event count (most frequent first). If the job's time budget runs out
  (less than 60 s left), the remaining tokens are not priced and their events are dropped and counted under
  `dropped["price fetch skipped (deadline)"]`, with the token list in `tokens_skipped_deadline`. Before this amendment,
  the price loop had no time check, so a run could be killed by the workflow timeout without writing any result.
