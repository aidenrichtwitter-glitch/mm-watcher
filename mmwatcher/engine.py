"""Orchestration: poll chains -> rules -> batcher/sinks, with heartbeat, health file, graceful stop and SIGHUP reload."""
from __future__ import annotations
import fcntl, json, logging, logging.handlers, os, random, signal, sys, threading, time
from . import config as cfgmod
from .batcher import Batcher
from .context import Enricher
from .holdings import Holdings
from .hyperliquid import Hyperliquid
from .aggregate import Aggregator
from .matched import Matcher
from .tiers import tier_of
from .tradeflow import TradeFlow
from .weekly import Weekly
from .digest import Digest
from .marketdata import MarketData
from .recap import Recap
from .scoreboard import Scoreboard
from .leaderboard import Leaderboard
from .followups import FollowUps
from .chains import build_chains
from .chains.base import Context
from .formatter import Formatter
from .http import Http
from .pricing import Pricing
from .registry import Registry
from .rules import Rules
from .sinks import build_sinks, StdoutSink
from .state import State
from .labels import AddressLabels
from .backfill import Backfill

log = logging.getLogger("mmw")

def setup_logging(state_dir, verbose=False):
    os.makedirs(state_dir, exist_ok=True)
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    root = logging.getLogger(); root.setLevel(logging.INFO)
    for h in list(root.handlers): root.removeHandler(h)
    fh = logging.handlers.RotatingFileHandler(os.path.join(state_dir, "watcher.log"), maxBytes=5_000_000, backupCount=5); fh.setFormatter(fmt); root.addHandler(fh)
    sh = logging.StreamHandler(sys.stderr); sh.setFormatter(fmt); root.addHandler(sh)

class Engine:
    def __init__(self, config_path=None, lookback_minutes=0, sinks_override=None, state_path=None):
        self.config_path = config_path
        self.cfg = cfgmod.load(config_path)
        if sinks_override: self.cfg["sinks"] = [{"type": t} for t in sinks_override]
        self.sinks_override = sinks_override
        sdir = self.cfg["state"]["dir"]; os.makedirs(sdir, exist_ok=True)
        self.state = State(state_path or os.path.join(sdir, "state.db"))
        self.http = Http(); self.pricing = Pricing(self.http, self.cfg)
        L = self.cfg["lists"]
        self.registry = Registry(L["dir"], L["watchlist"], L["exchanges"])
        self.labels = AddressLabels(self.cfg, self.state, self.http)
        self.ctx = Context(self.cfg, self.registry, self.pricing, self.state, self.http, lookback_sec=lookback_minutes * 60, labels=self.labels)
        self.chains = build_chains(self.ctx)
        self.rules = Rules(self.cfg, self.registry, self.pricing.btc)
        self.formatter = Formatter(cfgmod.formatter_opts(self.cfg))
        self.sinks = build_sinks(self.cfg)
        self.enricher = Enricher(self.cfg, self.state, self.registry, self.pricing.btc)
        mig = self.state.get("telegram:migration")        # {"from": old_id, "to": new_id}; only applied while the configured id is still the old one
        for s in self.sinks:
            if s.name == "telegram":
                old_id = str(s.chat_id)                       # the configured id (secret)
                if isinstance(mig, dict) and str(mig.get("from")) == old_id:
                    log.warning("telegram: configured chat id is the pre-migration id; using the migrated id (update OPENGRID_TG_CHAT_ID)")
                    s.chat_id = str(mig["to"])
                s.on_migrate = lambda new, old_id=old_id: self.state.set("telegram:migration", {"from": old_id, "to": str(new)})
        self.tradeflow = TradeFlow(self.cfg, self.http)
        self.followups = FollowUps(self.cfg, self.state, self.pricing, self.formatter, self.sinks, self.tradeflow)
        self.digest = Digest(self.cfg, self.state, self.registry, self.formatter, self.sinks)
        self.weekly = Weekly(self.cfg, self.state, self.registry, self.formatter, self.sinks)
        self.market = MarketData(self.http, self.cfg)
        self.recap = Recap(self.cfg, self.state, self.registry, self.formatter, self.sinks, self.pricing, self.market)
        self.scoreboard = Scoreboard(self.cfg, self.state, self.registry, self.formatter, self.sinks)
        self.leaderboard = Leaderboard(self.cfg, self.state, self.registry, self.formatter)
        self.matcher = Matcher(self.cfg, self.state, self.sinks)
        self.aggregator = Aggregator(self.cfg, self.state)
        self.holdings = Holdings(self.cfg, self.state, self.registry, self.http, self.pricing)
        self.hl = Hyperliquid(self.cfg, self.state, self.http)
        self.batcher = Batcher(self.cfg, self.state, self.formatter, self.sinks, on_posted=self.followups.schedule, market=self.market)
        self.stop = False; self.reload_flag = False; self.oneshot_mode = False
        self.cycles = 0; self.last_cycle_ts = 0.0; self.last_cycle_sec = 0.0; self.last_hb = time.time()
        self.health_path = os.path.join(sdir, "health.json")
        try: Backfill(self.state, self.registry, self.cfg).run()      # one-off per list change: re-class old out/in rows (idempotent, cheap when nothing changed)
        except Exception: log.exception("backfill failed (ignored)")
        try:
            btc = next((c for c in self.chains if c.name == "bitcoin"), None)
            if btc is not None: Backfill(self.state, self.registry, self.cfg).run_bmoves(lambda txid: btc._get(f"/tx/{txid}"))     # old 'external' cold-wallet rows that were really internal
        except Exception: log.exception("whale backfill failed (ignored)")

    # ------------------------------------------------------------ one polling cycle
    def cycle(self):
        t0 = time.time(); n_obs = n_alerts = 0; hl_done = False
        self.labels.begin_run()
        slow = set(self.cfg.get("slow_chains", ["solana"]))
        order = sorted(self.chains, key=lambda c: c.name in slow)          # fast/reliable chains first, rate-limited ones last
        for ch in order:
            if self.ctx.stopping: break
            if ch.name in slow and not hl_done:
                n_alerts += self.poll_hl(); hl_done = True
            share = self.cfg.get("slow_chain_max_sec", 90) if self.oneshot_mode else 0
            self.ctx.chain_stop_at = (time.time() + share) if (ch.name in slow and share) else 0.0
            try:
                obs = ch.poll()
            except Exception:
                log.exception("chain %s failed", ch.name); continue
            finally: self.ctx.chain_stop_at = 0.0
            alerts = []
            for o in obs:
                n_obs += 1
                try:
                    a = self.rules.evaluate(o)          # baseline observations return None (history only)
                    if a and a.sub:                     # below the single-transfer minimum: record, maybe aggregate, never post alone
                        agg = self.record_part(a)
                        if agg: alerts.append(self.prepare(agg))
                    elif a: alerts.append(self.prepare(a))
                    self.enricher.record(o)
                except Exception: log.exception("rules/context error"); continue
            n_alerts += len(alerts)
            self.batcher.queue(alerts)
        if not hl_done and not self.ctx.stopping: n_alerts += self.poll_hl()
        self.cycles += 1; self.last_cycle_ts = time.time(); self.last_cycle_sec = self.last_cycle_ts - t0
        log.info("cycle %d done in %.0fs: %d observations, %d alerts queued", self.cycles, self.last_cycle_sec, n_obs, n_alerts)

    def poll_hl(self) -> int:
        try:
            hl = [self.prepare(a) for a in self.hl.poll()]
            self.batcher.queue(hl); return len(hl)
        except Exception: log.exception("hyperliquid error"); return 0

    def record_part(self, a):
        """Log a sub-minimum transfer (tier 'sub': counts in net flow / digest, never posted) and feed the aggregate threshold."""
        if self.state.is_posted(a.key) or self.state.alerts_where("key=?", (a.key,)): return None
        a.tier = "sub"; self.state.log_alert(a)
        return self.aggregator.add(a)

    def prepare(self, a):
        """Enrich (size/dormancy/anomaly/base rate, BEFORE the move enters history), match flows, set the priority tier, log it."""
        if self.state.is_posted(a.key): return a
        self.enricher.enrich(a)
        try: self.matcher.check(a)
        except Exception: log.exception("matched-flow check failed")
        a.tier = tier_of(a, self.cfg)
        self.state.log_alert(a)
        return a

    def housekeeping(self, first_ever: bool = False):
        """Lower-priority extras that run after alerts went out: message edits, holdings rotation, weekly report."""
        for name, fn in (("edits", self.matcher.apply_edits), ("scoreboard", self.scoreboard.maybe_update), ("recap", self.recap.maybe_send),
                         ("leaderboard", self.leaderboard.write),
                         ("holdings", self.holdings.run), ("weekly", self.weekly.maybe_send)):
            if self.ctx.stopping and name == "holdings": continue
            if first_ever and name == "scoreboard": continue            # silent baseline run: nothing is posted yet
            try: fn()
            except Exception: log.exception("%s failed", name)

    def reload(self):
        new = cfgmod.load(self.config_path)
        if self.sinks_override: new["sinks"] = [{"type": t} for t in self.sinks_override]
        self.cfg.replace(new); self.registry.reload(); self.formatter.o = cfgmod.formatter_opts(self.cfg); log.info("config + lists reloaded")

    # ------------------------------------------------------------ health / heartbeat
    def write_health(self):
        h = {"ts": time.time(), "pid": os.getpid(), "cycles": self.cycles, "last_cycle_ts": self.last_cycle_ts, "last_cycle_sec": round(self.last_cycle_sec, 1),
             "pending": len(self.state.pending_keys()), "msgs_last_hour": len(self.state.post_times()), "followups_last_hour": len(self.state.post_times(3600, "followup")), "chains": [c.name for c in self.chains],
             "wallets": {c: len(self.registry.watched(c)) for c in {w.chain for w in self.registry.watch}}, "http": self.http.stats,
             "errors": self.ctx.health.get("errors", {})}
        tmp = self.health_path + ".tmp"; json.dump(h, open(tmp, "w")); os.replace(tmp, self.health_path); return h
    def heartbeat(self):
        h = self.write_health()
        log.info("HEARTBEAT cycles=%d last_cycle=%.0fs pending=%d msgs_1h=%d wallets=%s http_ok=%d http_fail=%d", h["cycles"], h["last_cycle_sec"], h["pending"],
                 h["msgs_last_hour"], h["wallets"], h["http"]["ok"], h["http"]["fail"])

    # ------------------------------------------------------------ one-shot mode (GitHub Actions / cron / any scheduler)
    def run_once(self, max_seconds: float = 270, settle: bool = True, settle_until_sec: float = 210) -> dict:
        """ONE poll cycle, then exit. Everything that spans runs lives in the persisted state (SQLite):
        dedupe (posted/seen), per-wallet baselines (silent only the very first time a wallet is ever seen), the pending batch queue
        (older-than-window items are flushed at the start of each run), hourly caps, follow-up schedule, and the daily digest marker.
        settle=True: after the cycle, wait out the batch window (bounded by the deadline and by settle_until_sec after the run start) so new alerts go out in the same run;
        whatever is still inside its window is flushed at the start of the next run."""
        self.oneshot_mode = True
        t0 = time.time(); deadline = t0 + max_seconds
        def on_term(*_): self.ctx.stopping = True; log.info("stop requested; finishing current step")
        signal.signal(signal.SIGTERM, on_term); signal.signal(signal.SIGINT, on_term)
        timer = threading.Timer(max(1.0, max_seconds - 30), lambda: (setattr(self.ctx, "stopping", True), log.warning("time budget reached; stopping the poll early")))
        # Slow upstreams (e.g. Blockscout HTTP 500 after ~20-40 s, retried) used to keep one request/wallet going past the
        # budget, so the run hit the workflow's "timeout 300" and the step failed (exit 124) although the work had finished.
        # Now: after the soft budget no failed request is retried, and nothing waits/retries past max_seconds - 5.
        self.http.should_stop = lambda: self.ctx.stopping
        self.http.hard_stop_at = deadline - 5
        timer.daemon = True; timer.start()
        n_before = self.state.get("run:count", 0); first_ever = n_before == 0
        log.info("oneshot run #%d starting (%s)", n_before + 1, "VERY FIRST RUN: silent baseline, nothing will be posted" if first_ever else "normal run")
        sent = {"alerts": 0, "followups": 0, "digest": False}
        try:
            sent["alerts"] += self.batcher.flush()                  # carry-over from earlier runs (window already elapsed)
            sent["followups"] += self.followups.run() or 0
            self.cycle()
            if first_ever:
                dropped = self.state.pending_keys()
                if dropped: self.state.pending_remove(list(dropped)); log.warning("first-ever run: dropped %d queued alerts (silent baseline)", len(dropped))
            # One run = one poll, so everything this cycle found is already in the queue: waiting out the batch window would only
            # delay it (and could push it to the next run). settle=True flushes it now as one batch (caps still apply).
            sent["alerts"] += self.batcher.flush(force=bool(settle and not first_ever))
            self.housekeeping(first_ever)
            sent["digest"] = bool(self.digest.maybe_send())
        finally:
            timer.cancel()
            self.http.should_stop = None; self.http.hard_stop_at = 0.0
            self.state.set("run:count", n_before + 1); self.state.set("run:last_ts", time.time())
            h = self.write_health(); self.state.db.commit()
        out = {"run": n_before + 1, "first_ever": first_ever, "seconds": round(time.time() - t0, 1), "sent": sent, "pending": h["pending"],
               "msgs_last_hour": h["msgs_last_hour"], "http": h["http"], "errors": h["errors"]}
        log.info("oneshot done: %s", json.dumps(out)); return out

    # ------------------------------------------------------------ main loop
    def run(self):
        lock = open(os.path.join(self.cfg["state"]["dir"], "watcher.lock"), "w")
        try: fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError: log.error("another watcher instance holds the lock; exiting"); sys.exit(1)
        def on_term(*_): self.stop = True; self.ctx.stopping = True; log.info("stop requested; finishing current step")
        def on_hup(*_): self.reload_flag = True
        signal.signal(signal.SIGTERM, on_term); signal.signal(signal.SIGINT, on_term)
        if hasattr(signal, "SIGHUP"): signal.signal(signal.SIGHUP, on_hup)
        log.info("watcher v2 starting pid=%d chains=%s sinks=%s", os.getpid(), [c.name for c in self.chains], [s.name for s in self.sinks])
        next_poll = 0.0
        while not self.stop:
            try:
                if self.reload_flag: self.reload_flag = False; self.reload()
                if time.time() >= next_poll:
                    self.reload(); self.cycle()
                    next_poll = time.time() + self.cfg["poll_interval_sec"] + random.uniform(-5, 5)
                self.batcher.flush()
                self.followups.run()
                self.matcher.apply_edits()
                self.digest.maybe_send()
                if time.time() - getattr(self, "_last_house", 0) > 300: self._last_house = time.time(); self.housekeeping()
                if time.time() - self.last_hb >= self.cfg["heartbeat_minutes"] * 60: self.last_hb = time.time(); self.heartbeat()
                else: self.write_health()
            except Exception:
                log.exception("loop error"); next_poll = time.time() + 60
            for _ in range(10):
                if self.stop: break
                time.sleep(1)
        self.batcher.flush(force=False); self.write_health(); self.state.close(); log.info("watcher stopped cleanly")

def health_check(state_dir, poll_interval) -> int:
    p = os.path.join(state_dir, "health.json")
    try: h = json.load(open(p))
    except Exception: print("no health file"); return 1
    age = time.time() - h.get("last_cycle_ts", 0)
    limit = max(600, 4 * poll_interval)
    if h.get("last_cycle_ts", 0) == 0 and time.time() - h["ts"] < 900 and h.get("cycles", 0) == 0:
        print("starting (first cycle running)"); return 0
    print(f"last cycle {age:.0f}s ago (limit {limit}s), cycles={h['cycles']} pending={h['pending']}")
    return 0 if age < limit else 1
