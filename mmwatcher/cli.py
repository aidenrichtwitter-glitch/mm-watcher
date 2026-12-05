"""CLI: python -m mmwatcher {run|once|health|status|demo}"""
from __future__ import annotations
import argparse, json, os, sys, time
from . import config as cfgmod
from .engine import Engine, setup_logging, health_check

def main(argv=None):
    ap = argparse.ArgumentParser(prog="mmwatcher")
    ap.add_argument("cmd", choices=["run", "once", "oneshot", "health", "status", "demo"])
    ap.add_argument("--config"); ap.add_argument("--sink", help="override sinks, e.g. stdout or telegram,webhook")
    ap.add_argument("--samples", action="store_true", help="demo: render the redesigned message types (card, batch, scoreboard, recap) with made-up data")
    ap.add_argument("--png-dir", help="demo --samples: also write a sample mini chart PNG here")
    ap.add_argument("--cycles", type=int, default=1, help="once: number of polling cycles")
    ap.add_argument("--lookback-minutes", type=float, default=0, help="once (dry mode only): treat events newer than this as new even on the baseline cycle")
    ap.add_argument("--force-followups", action="store_true", help="once (stdout only): treat all scheduled price follow-ups as due now")
    ap.add_argument("--digest-now", action="store_true", help="once (stdout only): print today's digest now")
    ap.add_argument("--state", help="once: sqlite path (default: a throwaway file in the state dir)")
    ap.add_argument("--max-seconds", type=float, default=270, help="oneshot: hard time budget for the whole run")
    ap.add_argument("--no-settle", action="store_true", help="oneshot: do not wait for the batch window to close inside this run")
    a = ap.parse_args(argv)
    cfg = cfgmod.load(a.config)
    sdir = cfg["state"]["dir"]
    if a.cmd == "health": sys.exit(health_check(sdir, cfg["poll_interval_sec"]))
    if a.cmd == "status":
        p = os.path.join(sdir, "health.json"); print(open(p).read() if os.path.exists(p) else "no health file"); return
    if a.cmd == "demo":
        from .demo import run_demo, run_samples
        (run_samples(a.png_dir) if a.samples else run_demo()); return
    setup_logging(sdir)
    sinks = a.sink.split(",") if a.sink else None
    if a.cmd == "oneshot":      # scheduler mode (GitHub Actions): real sinks from config, persistent state, one cycle, exit
        eng = Engine(a.config, 0, sinks, a.state or os.path.join(sdir, "state.db"))
        r = eng.run_once(a.max_seconds, settle=not a.no_settle); print(json.dumps(r)); return
    if a.cmd == "run":
        Engine(a.config, 0, sinks).run(); return
    # once = dry-mode friendly: default sink stdout, throwaway state unless --state is given
    sinks = sinks or ["stdout"]
    if (a.lookback_minutes or a.force_followups or a.digest_now) and sinks != ["stdout"]:
        sys.exit("--lookback-minutes / --force-followups / --digest-now are only allowed with --sink stdout (they would post out of schedule)")
    state = a.state or os.path.join(sdir, "once-state.db")
    eng = Engine(a.config, a.lookback_minutes, sinks, state)
    for i in range(a.cycles):
        eng.cycle()
        if i < a.cycles - 1: time.sleep(min(eng.cfg["poll_interval_sec"], 30))
    eng.batcher.flush(force=True)
    if a.force_followups: eng.followups.run(force=True)
    if a.digest_now: eng.digest.send_now()
    eng.write_health()
    print(json.dumps(json.load(open(eng.health_path)), indent=1))
