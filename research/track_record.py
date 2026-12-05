"""OFFLINE track-record study, exactly as pre-registered in docs/PREREG_track_record.md (do not change choices here without
a new pre-registration version). Runs in the separate daily research workflow, never in the 5-minute cron.

Output: <state>/research/track_record.json (cells used by the live 'base_rates' feature) + track_record.md (full table)."""
from __future__ import annotations
import argparse, collections, datetime, json, logging, os, time
from research.common import Backoff, Deadline, binom_two_sided, out_dir, setup, wilson

log = logging.getLogger("track_record")
HORIZONS = {"1h": 1, "4h": 4, "24h": 24}               # pre-registered
MIN_USD = 100_000                                      # pre-registered
DISPLAY_MIN_N = 30                                     # pre-registered
ETH_PAGES, BTC_PAGES = 40, 20                          # pre-registered
ALIASES = {"WETH": "ETH", "WBTC": "BTC"}
KL = "https://data-api.binance.vision/api/v3/klines"

def eth_events(cfg, reg, bs, dl):
    st = {x.upper() for x in cfg["stablecoins"]}; ev = []; pages_used = {}
    for w in reg.watched("ethereum"):
        for ep in ("token", "tx"):
            if dl.over(): log.warning("deadline: stopping ETH history early"); return ev, pages_used
            try: items = bs.fetch_pages(w.address, ep, ETH_PAGES)
            except Backoff as e: log.warning("skip %s %s: %s", w.address[:8], ep, e); continue
            pages_used[f"{w.entity}:{w.address[:8]}:{ep}"] = len(items)
            for e in bs.normalize(ep, items):
                wa = w.address.lower(); sent, recv = e.fr.lower() == wa, e.to.lower() == wa
                if sent == recv: continue
                cp = e.to if sent else e.fr
                ex = reg.exchange_name("ethereum", cp) or (e.to_exchange if sent else e.fr_exchange)
                if not ex: continue
                sym = ALIASES.get(e.symbol.upper(), e.symbol.upper())
                if sym in st: continue
                ev.append({"entity": w.entity, "token": sym, "dir": "deposit" if sent else "withdrawal", "ts": e.ts, "amount": e.amount, "exchange": ex, "chain": "ethereum", "tx": e.hash})
    return ev, pages_used

def btc_events(cfg, reg, http, dl):
    base = cfg["chains"]["bitcoin"]["mempool_url"]; ev = []; pages_used = {}
    watched = {w.address: w for w in reg.watched("bitcoin")}
    for a, w in watched.items():
        last = None; n = 0
        for _ in range(BTC_PAGES):
            if dl.over(): break
            try: txs = http.get("mempool_r", f"{base}/address/{a}/txs/chain" + (f"/{last}" if last else ""), gap=0.6, retries=2)
            except Backoff as e: log.warning("btc %s: %s", a[:8], e); break
            if not txs: break
            n += len(txs); last = txs[-1]["txid"]
            for tx in txs:
                ins, outs = {}, {}
                for v in tx["vin"]:
                    po = v.get("prevout") or {}; x = po.get("scriptpubkey_address")
                    if x: ins[x] = ins.get(x, 0) + po.get("value", 0)
                for o in tx["vout"]:
                    x = o.get("scriptpubkey_address")
                    if x: outs[x] = outs.get(x, 0) + o.get("value", 0)
                ts = tx["status"].get("block_time")
                if not ts: continue
                exo = {x: v for x, v in outs.items() if x not in ins and reg.exchange_row("bitcoin", x)}
                if a in ins and exo:
                    ex = reg.exchange_row("bitcoin", max(exo, key=exo.get))["exchange"]
                    ev.append({"entity": w.entity, "token": "BTC", "dir": "deposit", "ts": ts, "amount": sum(exo.values()) / 1e8, "exchange": ex, "chain": "bitcoin", "tx": tx["txid"]})
                elif a in outs and a not in ins:
                    exi = [x for x in ins if reg.exchange_row("bitcoin", x)]
                    if exi:
                        ev.append({"entity": w.entity, "token": "BTC", "dir": "withdrawal", "ts": ts, "amount": outs[a] / 1e8,
                                   "exchange": reg.exchange_row("bitcoin", exi[0])["exchange"], "chain": "bitcoin", "tx": tx["txid"]})
            if len(txs) < 25: break
        pages_used[f"{w.entity}:{a[:8]}:btc"] = n
    return ev, pages_used

def klines(http, pair, t0, t1):
    """Hourly opens {bar_open_ts: open} for [t0, t1]. None if Binance has no such USDT pair."""
    out = {}; start = int(t0 // 3600 * 3600 * 1000)
    while start < t1 * 1000:
        try: rows = http.get("binance_r", KL, {"symbol": pair, "interval": "1h", "startTime": start, "limit": 1000}, gap=0.3, retries=2)
        except Backoff as e:
            if "HTTP 400" in str(e): return None
            raise
        if not rows: break
        for r in rows: out[int(r[0] / 1000)] = float(r[1])
        start = int(rows[-1][0]) + 3600 * 1000
        if len(rows) < 1000: break
    return out

def main(argv=None):
    ap = argparse.ArgumentParser(); ap.add_argument("--config"); ap.add_argument("--max-minutes", type=float, default=22)
    a = ap.parse_args(argv)
    cfg, reg, http, pricing, bs = setup(a.config); dl = Deadline(a.max_minutes * 60); started = time.time()
    e1, p1 = eth_events(cfg, reg, bs, dl); e2, p2 = btc_events(cfg, reg, http, dl)
    raw = e1 + e2; now = time.time(); resolved_until = now - 25 * 3600
    log.info("raw exchange-flow events: %d (eth %d, btc %d)", len(raw), len(e1), len(e2))
    prices, no_pair, skipped = {}, set(), set()
    by_count = collections.Counter(e["token"] for e in raw)
    for tok, _ in by_count.most_common():                       # most frequent tokens first, so a deadline cut loses the rare ones
        if dl.left() < 60: skipped.add(tok); continue           # keep a minute for the analysis + writing results
        ts = [e["ts"] for e in raw if e["token"] == tok]
        try: k = klines(http, tok + "USDT", min(ts) - 3600, max(ts) + 26 * 3600)
        except Backoff: k = None
        if k: prices[tok] = k
        else: no_pair.add(tok)
    # events -> P0, USD filter, collapse by (entity, token, dir, UTC hour)
    coll = collections.OrderedDict(); dropped = collections.Counter()
    for e in sorted(raw, key=lambda e: e["ts"]):
        if e["token"] in skipped: dropped["price fetch skipped (deadline)"] += 1; continue
        if e["token"] not in prices: dropped["no Binance USDT pair"] += 1; continue
        if e["ts"] > resolved_until: dropped["24h horizon not passed yet"] += 1; continue
        b0 = int(e["ts"] // 3600 * 3600) + 3600; p0 = prices[e["token"]].get(b0)
        if not p0: dropped["no price bar"] += 1; continue
        if e["amount"] * p0 < MIN_USD: dropped["below $100K"] += 1; continue
        k = (e["entity"], e["token"], e["dir"], b0 - 3600)
        c = coll.setdefault(k, {"entity": e["entity"], "token": e["token"], "dir": e["dir"], "b0": b0, "p0": p0, "usd": 0.0, "n_raw": 0, "txs": []})
        c["usd"] += e["amount"] * p0; c["n_raw"] += 1; c["txs"].append(e["tx"])
    events = list(coll.values())
    span = (min(e["b0"] for e in events), max(e["b0"] for e in events)) if events else (None, None)
    # unconditional base rates per token & horizon over the same span
    uncond = {}
    for tok, k in prices.items():
        if not events: break
        for hn, h in HORIZONS.items():
            lo = hi = n = 0
            for t, p in k.items():
                if span[0] <= t <= span[1] and (t + h * 3600) in k:
                    q = k[t + h * 3600]; n += 1; lo += q < p; hi += q > p
            uncond[(tok, hn)] = {"n": n, "share_lower": lo / n if n else None, "share_higher": hi / n if n else None}
    cells = collections.defaultdict(lambda: {"lower": 0, "higher": 0, "ties": 0, "tokens": set()})
    for e in events:
        for hn, h in HORIZONS.items():
            ph = prices[e["token"]].get(e["b0"] + h * 3600)
            if ph is None: continue
            r = "lower" if ph < e["p0"] else "higher" if ph > e["p0"] else "ties"
            for cell in ((e["entity"], e["token"], e["dir"], hn), (e["entity"], "*", e["dir"], hn), ("*", "*", e["dir"], hn)):
                cells[cell][r] += 1; cells[cell]["tokens"].add(e["token"])
    m = len(cells); out_cells = []
    for cell, c in sorted(cells.items()):
        n = c["lower"] + c["higher"]
        if n == 0: continue
        k_main = c["lower"] if cell[2] == "deposit" else c["higher"]
        p = binom_two_sided(k_main, n)
        u = uncond.get((cell[1], cell[3])) if cell[1] != "*" else None
        out_cells.append({"cell": list(cell), "n": n, "ties": c["ties"], "share_lower": c["lower"] / n, "share_higher": c["higher"] / n,
                          "ci_lower": list(wilson(c["lower"], n)), "ci_higher": list(wilson(c["higher"], n)), "p_vs_50": p,
                          "significant_bonferroni": p < 0.05 / m, "displayable": n >= DISPLAY_MIN_N,
                          "unconditional": u, "tokens": sorted(c["tokens"])})
    res = {"generated_utc": datetime.datetime.fromtimestamp(now, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "prereg": "docs/PREREG_track_record.md",
           "horizons": list(HORIZONS), "min_usd": MIN_USD, "display_min_n": DISPLAY_MIN_N, "cells_tested": m,
           "bonferroni_alpha": 0.05 / m if m else None, "raw_events": len(raw), "collapsed_events": len(events), "dropped": dict(dropped),
           "tokens_without_binance_pair": sorted(no_pair), "tokens_skipped_deadline": sorted(skipped), "span_utc": [datetime.datetime.fromtimestamp(x, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") if x else None for x in span],
           "history_items_per_wallet": {**p1, **p2}, "runtime_sec": round(time.time() - started), "http": http.stats,
           "cells": out_cells, "displayable_cells": sum(1 for c in out_cells if c["displayable"])}
    d = out_dir(cfg)
    json.dump(res, open(os.path.join(d, "track_record.json"), "w"), indent=1)
    open(os.path.join(d, "track_record.md"), "w").write(to_md(res))
    log.info("track record: %d collapsed events, %d cells, %d displayable (n >= %d)", len(events), m, res["displayable_cells"], DISPLAY_MIN_N)
    return res

def to_md(r):
    L = [f"# Track record (pre-registered: {r['prereg']})", "",
         f"Generated {r['generated_utc']}. Event span {r['span_utc'][0]} → {r['span_utc'][1]}. Raw events {r['raw_events']}, collapsed {r['collapsed_events']}. "
         f"Cells tested m = {r['cells_tested']}; Bonferroni alpha = {r['bonferroni_alpha']}. Shown in alerts only if n ≥ {r['display_min_n']}.",
         f"Dropped: {r['dropped']}. Tokens without a Binance USDT pair: {', '.join(r['tokens_without_binance_pair']) or 'none'}.",
         "CIs assume independent events; overlapping windows and clustered flows make them optimistic.", "",
         "| entity | token | direction | horizon | n | % lower | % higher | 95% CI (main) | p vs 50% | Bonferroni sig. | token unconditional % lower/higher | shown in alerts |",
         "|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for c in r["cells"]:
        e, t, d, h = c["cell"]; ci = c["ci_lower"] if d == "deposit" else c["ci_higher"]; u = c.get("unconditional") or {}
        uu = f"{u['share_lower'] * 100:.0f}/{u['share_higher'] * 100:.0f}" if u.get("share_lower") is not None else "–"
        L.append(f"| {e} | {t} | {d} | {h} | {c['n']} | {c['share_lower'] * 100:.0f} | {c['share_higher'] * 100:.0f} | {ci[0] * 100:.0f}–{ci[1] * 100:.0f} | "
                 f"{c['p_vs_50']:.3g} | {'yes' if c['significant_bonferroni'] else 'no'} | {uu} | {'yes' if c['displayable'] else 'no'} |")
    if not r["cells"]: L.append("| (no resolved events) | | | | | | | | | | | |")
    return "\n".join(L) + "\n"

if __name__ == "__main__":
    main()
