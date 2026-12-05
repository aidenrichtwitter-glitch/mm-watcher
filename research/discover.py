"""OFFLINE wallet auto-discovery (daily research workflow). Finds CANDIDATE addresses that (1) received >= $100K from a tracked
market-maker wallet on Ethereum and (2) themselves sent funds to a known exchange address. Writes <state>/research/candidates.csv
for human review. Nothing is ever added to the watchlist or to alerts automatically.

Limits: Ethereum only (Bitcoin change-address heuristics are too error-prone for this); recent history only (a few pages per wallet);
recipients that are contracts, exchanges or already-tracked wallets are skipped; amounts use Blockscout's current token rates."""
from __future__ import annotations
import argparse, collections, csv, datetime, logging, os, time
from research.common import Backoff, Deadline, out_dir, setup

log = logging.getLogger("discover")

def main(argv=None):
    ap = argparse.ArgumentParser(); ap.add_argument("--config"); ap.add_argument("--max-minutes", type=float, default=8)
    ap.add_argument("--pages", type=int, default=6); ap.add_argument("--min-usd", type=float, default=100_000); ap.add_argument("--top", type=int, default=25)
    a = ap.parse_args(argv)
    cfg, reg, http, pricing, bs = setup(a.config); dl = Deadline(a.max_minutes * 60)
    recv = collections.defaultdict(lambda: {"usd": 0.0, "n": 0, "from": set(), "first": 1e18, "last": 0, "tx": ""})
    for w in reg.watched("ethereum"):
        for ep in ("token", "tx"):
            if dl.over(): break
            try: items = bs.fetch_pages(w.address, ep, a.pages)
            except Backoff as e: log.warning("skip %s: %s", w.address[:8], e); continue
            for e in bs.normalize(ep, items):
                if e.fr.lower() != w.address.lower() or not e.usd or e.usd < a.min_usd or e.to_contract: continue
                to = e.to
                if reg.watch_row("ethereum", to) or reg.exchange_name("ethereum", to) or e.to_exchange: continue
                r = recv[to.lower()]; r["usd"] += e.usd; r["n"] += 1; r["from"].add(w.entity); r["first"] = min(r["first"], e.ts); r["last"] = max(r["last"], e.ts); r["tx"] = r["tx"] or e.hash
    cands = sorted(recv.items(), key=lambda kv: -kv[1]["usd"])[: a.top]
    log.info("%d recipient addresses >= $%d; checking the top %d for forwards to exchanges", len(recv), a.min_usd, len(cands))
    rows = []
    for addr, r in cands:
        if dl.over(): log.warning("deadline: stopping candidate checks early"); break
        fwd = collections.Counter(); fwd_tx = ""
        for ep in ("token", "tx"):
            try: items = bs.fetch_pages(addr, ep, 2)
            except Backoff: continue
            for e in bs.normalize(ep, items):
                if e.fr.lower() != addr or not e.usd: continue
                ex = reg.exchange_name("ethereum", e.to) or e.to_exchange
                if ex: fwd[ex] += e.usd; fwd_tx = fwd_tx or e.hash
        if not fwd: continue
        iso = lambda t: datetime.datetime.fromtimestamp(t, datetime.timezone.utc).strftime("%Y-%m-%d")
        rows.append({"address": addr, "chain": "ethereum", "linked_entity": "|".join(sorted(r["from"])), "received_usd": round(r["usd"]),
                     "n_received": r["n"], "forwarded_to_exchanges_usd": round(sum(fwd.values())), "exchanges": "|".join(f"{k}:{round(v)}" for k, v in fwd.most_common(3)),
                     "first_seen": iso(r["first"]), "last_seen": iso(r["last"]), "sample_in_tx": r["tx"], "sample_fwd_tx": fwd_tx,
                     "status": "candidate - review before adding; NOT alerted"})
    rows.sort(key=lambda x: -x["forwarded_to_exchanges_usd"])
    p = os.path.join(out_dir(cfg), "candidates.csv")
    with open(p, "w", newline="") as f:
        cols = ["address", "chain", "linked_entity", "received_usd", "n_received", "forwarded_to_exchanges_usd", "exchanges", "first_seen", "last_seen", "sample_in_tx", "sample_fwd_tx", "status"]
        wr = csv.DictWriter(f, fieldnames=cols); wr.writeheader(); wr.writerows(rows)
    log.info("discovery: %d candidates written to %s (http ok=%d fail=%d)", len(rows), p, http.stats["ok"], http.stats["fail"])
    return rows

if __name__ == "__main__":
    main()
