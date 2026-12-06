"""SQLite state: dedupe ('posted'), per-wallet seen ids / cursors, pending queue, post-rate windows (per kind),
wallet history (size/dormancy context), alert log (net-flow line + digest), price follow-up schedule."""
from __future__ import annotations
import json, os, sqlite3, time
from typing import Iterable, List, Optional, Set, Tuple
from .models import Alert
from .classify import out_in_class, UNKNOWN

class State:
    def __init__(self, path: str):
        if path != ":memory:": os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        self.db = sqlite3.connect(path)
        self.db.executescript("""
        CREATE TABLE IF NOT EXISTS kv(k TEXT PRIMARY KEY, v TEXT);
        CREATE TABLE IF NOT EXISTS seen(scope TEXT, id TEXT, PRIMARY KEY(scope,id));
        CREATE TABLE IF NOT EXISTS posted(key TEXT PRIMARY KEY, ts REAL);
        CREATE TABLE IF NOT EXISTS pending(key TEXT PRIMARY KEY, json TEXT, queued_at REAL);
        CREATE TABLE IF NOT EXISTS post_times(ts REAL, kind TEXT DEFAULT 'alert');
        CREATE TABLE IF NOT EXISTS history(wallet TEXT, key TEXT, ts REAL, chain TEXT, entity TEXT, usd REAL, PRIMARY KEY(wallet,key));
        CREATE INDEX IF NOT EXISTS history_w_ts ON history(wallet, ts);
        CREATE TABLE IF NOT EXISTS alerts_log(key TEXT PRIMARY KEY, ts REAL, entity TEXT, kind TEXT, usd REAL, json TEXT);
        CREATE INDEX IF NOT EXISTS alerts_log_ts ON alerts_log(ts);
        CREATE TABLE IF NOT EXISTS messages(message_id INTEGER, sink TEXT, kind TEXT, ts REAL, html TEXT, keys TEXT, edits INTEGER DEFAULT 0, PRIMARY KEY(sink, message_id));
        CREATE TABLE IF NOT EXISTS alert_msg(key TEXT PRIMARY KEY, sink TEXT, message_id INTEGER);
        CREATE TABLE IF NOT EXISTS holdings(wallet TEXT, chain TEXT, entity TEXT, token TEXT, symbol TEXT, amount REAL, usd REAL, ts REAL, PRIMARY KEY(wallet, chain, token));
        CREATE TABLE IF NOT EXISTS holdings_daily(day TEXT, entity TEXT, usd REAL, PRIMARY KEY(day, entity));
        CREATE TABLE IF NOT EXISTS followups(key TEXT PRIMARY KEY, due_ts REAL, message_id INTEGER, sink TEXT, json TEXT, attempts INTEGER DEFAULT 0, done INTEGER DEFAULT 0);
        CREATE TABLE IF NOT EXISTS addr_labels(chain TEXT, addr TEXT, ts REAL, exchange TEXT, PRIMARY KEY(chain, addr));
        """)
        try: self.db.execute("ALTER TABLE messages ADD COLUMN meta TEXT")      # older state.db files (state branch) lack it
        except sqlite3.OperationalError: pass
        self.db.commit()
    # --- kv / cursors
    def get(self, k, default=None):
        r = self.db.execute("SELECT v FROM kv WHERE k=?", (k,)).fetchone(); return json.loads(r[0]) if r else default
    def set(self, k, v):
        self.db.execute("INSERT OR REPLACE INTO kv VALUES(?,?)", (k, json.dumps(v))); self.db.commit()
    def initialized(self, scope): return self.get("init:" + scope, False)
    def mark_init(self, scope): self.set("init:" + scope, True)
    # --- seen ids
    def seen_set(self, scope) -> Set[str]:
        return {r[0] for r in self.db.execute("SELECT id FROM seen WHERE scope=?", (scope,))}
    def seen_add(self, scope, ids: Iterable[str], keep=4000):
        self.db.executemany("INSERT OR IGNORE INTO seen VALUES(?,?)", [(scope, i) for i in ids])
        self.db.execute("DELETE FROM seen WHERE scope=? AND rowid NOT IN (SELECT rowid FROM seen WHERE scope=? ORDER BY rowid DESC LIMIT ?)", (scope, scope, keep))
        self.db.commit()
    # --- posted / pending
    def is_posted(self, key): return self.db.execute("SELECT 1 FROM posted WHERE key=?", (key,)).fetchone() is not None
    def mark_posted(self, keys: Iterable[str]):
        now = time.time(); self.db.executemany("INSERT OR REPLACE INTO posted VALUES(?,?)", [(k, now) for k in keys]); self.db.commit()
    def prune(self, max_age=14 * 86400):
        now = time.time()
        self.db.execute("DELETE FROM posted WHERE ts<?", (now - max_age,))
        self.db.execute("DELETE FROM history WHERE ts<?", (now - 30 * 86400,))
        self.db.execute("DELETE FROM alerts_log WHERE ts<?", (now - 30 * 86400,))
        self.db.execute("DELETE FROM followups WHERE done=1 AND due_ts<?", (now - 86400,))
        self.db.execute("DELETE FROM addr_labels WHERE ts<?", (now - 60 * 86400,))
        self.db.commit()
    def pending_keys(self) -> Set[str]: return {r[0] for r in self.db.execute("SELECT key FROM pending")}
    def pending_add(self, a: Alert):
        self.db.execute("INSERT OR REPLACE INTO pending VALUES(?,?,?)", (a.key, json.dumps(a.to_dict()), a.queued_at)); self.db.commit()
    def pending_all(self) -> List[Alert]:
        return [Alert.from_dict(json.loads(r[0])) for r in self.db.execute("SELECT json FROM pending")]
    def pending_remove(self, keys: Iterable[str]):
        self.db.executemany("DELETE FROM pending WHERE key=?", [(k,) for k in keys]); self.db.commit()
    # --- post rate windows (alerts, followups and digests are capped separately)
    def post_times(self, window=3600, kind="alert") -> List[float]:
        self.db.execute("DELETE FROM post_times WHERE ts<?", (time.time() - max(window, 86400),))
        return [r[0] for r in self.db.execute("SELECT ts FROM post_times WHERE kind=? AND ts>=?", (kind, time.time() - window))]
    def post_count(self, window=86400, exclude=("edit", "scoreboard_edit")) -> int:
        q = "SELECT COUNT(*) FROM post_times WHERE ts>=?" + "".join(" AND kind!=?" for _ in exclude)
        return self.db.execute(q, (time.time() - window, *exclude)).fetchone()[0]
    def add_post_time(self, kind="alert"):
        self.db.execute("INSERT INTO post_times VALUES(?,?)", (time.time(), kind)); self.db.commit()
    # --- wallet history (context features)
    def history_add(self, wallet, key, ts, chain, entity, usd):
        self.db.execute("INSERT OR IGNORE INTO history VALUES(?,?,?,?,?,?)", (wallet, key, ts, chain, entity, usd)); self.db.commit()
    def history_values(self, wallet, since, until, exclude_key="") -> List[float]:
        return [r[0] for r in self.db.execute("SELECT usd FROM history WHERE wallet=? AND ts>=? AND ts<=? AND key!=?", (wallet, since, until, exclude_key))]
    def history_last_ts(self, wallet, until, exclude_key="") -> Optional[float]:
        r = self.db.execute("SELECT MAX(ts) FROM history WHERE wallet=? AND ts<=? AND key!=?", (wallet, until, exclude_key)).fetchone()
        return r[0] if r and r[0] is not None else None
    # --- alert log (net-flow line, digest)
    def log_alert(self, a: Alert):
        self.db.execute("INSERT OR IGNORE INTO alerts_log VALUES(?,?,?,?,?,?)", (a.key, a.ts, a.entity, a.kind, a.usd, json.dumps(a.to_dict()))); self.db.commit()
    def alerts_between(self, since, until) -> List[Alert]:
        return [Alert.from_dict(json.loads(r[0])) for r in self.db.execute("SELECT json FROM alerts_log WHERE ts>=? AND ts<=? ORDER BY ts", (since, until))]
    def flow_sums(self, entity, since, until) -> Tuple[float, float]:
        """(deposits_usd, withdrawals_usd) of exchange-flow alerts for an entity."""
        out = {"deposit": 0.0, "withdrawal": 0.0}
        for kind, usd in self.db.execute("SELECT kind, SUM(usd) FROM alerts_log WHERE entity=? AND ts>=? AND ts<=? AND kind IN ('deposit','withdrawal') AND key NOT LIKE 'agg:%' GROUP BY kind", (entity, since, until)):
            out[kind] = usd or 0.0
        return out["deposit"], out["withdrawal"]
    def earliest_alert_ts(self) -> Optional[float]:
        r = self.db.execute("SELECT MIN(ts) FROM alerts_log").fetchone()
        return r[0] if r and r[0] is not None else None
    def flow_breakdown(self, entity, since, until):
        """[(chain, symbol, dep_usd, wd_usd)] for exchange-flow alerts, largest |net| first."""
        acc = {}
        for js, kind, usd in self.db.execute("SELECT json, kind, usd FROM alerts_log WHERE entity=? AND ts>=? AND ts<=? AND kind IN ('deposit','withdrawal') AND key NOT LIKE 'agg:%'", (entity, since, until)):
            try: a = json.loads(js)
            except Exception: a = {}
            key = (a.get("chain") or "?", a.get("symbol") or "?")
            d, w = acc.get(key, (0.0, 0.0))
            if kind == "deposit": d += usd or 0
            else: w += usd or 0
            acc[key] = (d, w)
        return sorted(((c, s, d, w) for (c, s), (d, w) in acc.items()), key=lambda r: -abs(r[2] - r[3]))
    def unknown_rows(self, entity, since, until, firms: Iterable[str]) -> List[Tuple[float, str, float, str, str]]:
        """[(ts, kind, usd, chain, symbol)] of out/in alerts whose counterparty is an UNLABELED wallet (not an exchange, not a tracked firm).
        kind 'out' = sent to the unknown wallet, 'in' = received from it. Aggregate rows are skipped (their parts are logged individually)."""
        firms = set(firms); rows = []
        for ts, kind, usd, js in self.db.execute("SELECT ts, kind, usd, json FROM alerts_log WHERE entity=? AND ts>=? AND ts<=? AND kind IN ('out','in') AND key NOT LIKE 'agg:%' ORDER BY ts", (entity, since, until)):
            try: a = json.loads(js)
            except Exception: a = {}
            if a.get("extra") == "reclassified:internal": continue
            if out_in_class(kind, a.get("cp") or "", a.get("cp_kind") or "", firms) == UNKNOWN:
                rows.append((ts, kind, usd or 0.0, a.get("chain") or "?", a.get("symbol") or "?"))
        return rows
    def alert_reclass(self, a: Alert):
        """Backfill: change an old row's kind/class (kind column + json)."""
        self.db.execute("UPDATE alerts_log SET kind=?, json=? WHERE key=?", (a.kind, json.dumps(a.to_dict()), a.key))
    # --- exchange-tag lookups (labels.py)
    def label_get(self, chain, addrs) -> dict:
        out = {}; addrs = list(addrs)
        for i in range(0, len(addrs), 400):
            ch = addrs[i:i + 400]
            for a, ts, ex in self.db.execute(f"SELECT addr, ts, exchange FROM addr_labels WHERE chain=? AND addr IN ({','.join('?' * len(ch))})", (chain, *ch)):
                out[a] = (ts, ex)
        return out
    def label_put(self, chain, rows, ts):
        self.db.executemany("INSERT OR REPLACE INTO addr_labels VALUES(?,?,?,?)", [(chain, a, ts, ex) for a, ex in rows]); self.db.commit()
    # --- price follow-ups
    def followup_add(self, a: Alert, due_ts, message_id, sink):
        self.db.execute("INSERT OR IGNORE INTO followups(key,due_ts,message_id,sink,json) VALUES(?,?,?,?,?)", (a.key, due_ts, message_id, sink, json.dumps(a.to_dict()))); self.db.commit()
    def followups_due(self, now) -> List[Tuple[Alert, int, str]]:
        return [(Alert.from_dict(json.loads(j)), mid, sink) for j, mid, sink in
                self.db.execute("SELECT json,message_id,sink FROM followups WHERE done=0 AND due_ts<=? ORDER BY due_ts", (now,))]
    def followup_done(self, keys: Iterable[str]):
        self.db.executemany("UPDATE followups SET done=1 WHERE key=?", [(k,) for k in keys]); self.db.commit()
    def followup_attempt(self, keys: Iterable[str], delay):
        self.db.executemany("UPDATE followups SET attempts=attempts+1, due_ts=? WHERE key=?", [(time.time() + delay, k) for k in keys]); self.db.commit()
    def followup_attempts(self, key) -> int:
        r = self.db.execute("SELECT attempts FROM followups WHERE key=?", (key,)).fetchone(); return r[0] if r else 0
    # --- posted messages (for editMessageText upgrades)
    def message_add(self, sink, message_id, kind, html, keys, meta=None):
        self.db.execute("INSERT OR REPLACE INTO messages(message_id,sink,kind,ts,html,keys,meta) VALUES(?,?,?,?,?,?,?)",
                        (message_id, sink, kind, time.time(), html, json.dumps(list(keys)), json.dumps(meta) if meta else None))
        self.db.executemany("INSERT OR REPLACE INTO alert_msg VALUES(?,?,?)", [(k, sink, message_id) for k in keys]); self.db.commit()
    def message_for_alert(self, key) -> Optional[Tuple[str, int, str, int]]:
        r = self.db.execute("SELECT m.sink, m.message_id, m.html, m.edits FROM alert_msg a JOIN messages m ON m.sink=a.sink AND m.message_id=a.message_id WHERE a.key=?", (key,)).fetchone()
        return tuple(r) if r else None
    def message_meta(self, sink, message_id) -> dict:
        """{'buttons': [[...]], 'photo': bool} stored with a posted card, so an edit can keep the keyboard / use editMessageCaption."""
        r = self.db.execute("SELECT meta FROM messages WHERE sink=? AND message_id=?", (sink, message_id)).fetchone()
        return json.loads(r[0]) if r and r[0] else {}
    def message_update(self, sink, message_id, html):
        self.db.execute("UPDATE messages SET html=?, edits=edits+1 WHERE sink=? AND message_id=?", (html, sink, message_id)); self.db.commit()
    def alerts_where(self, sql, args=()) -> List[Alert]:
        return [Alert.from_dict(json.loads(r[0])) for r in self.db.execute("SELECT json FROM alerts_log WHERE " + sql, args)]
    def alert_update(self, a: Alert):
        self.db.execute("UPDATE alerts_log SET json=? WHERE key=?", (json.dumps(a.to_dict()), a.key)); self.db.commit()
    # --- holdings snapshots
    def holdings_set(self, wallet, chain, entity, rows):
        """rows: [(token, symbol, amount, usd)] - replaces the wallet's previous snapshot."""
        now = time.time()
        self.db.execute("DELETE FROM holdings WHERE wallet=? AND chain=?", (wallet, chain))
        self.db.executemany("INSERT OR REPLACE INTO holdings VALUES(?,?,?,?,?,?,?,?)", [(wallet, chain, entity, t, s, a, u, now) for t, s, a, u in rows]); self.db.commit()
    def holdings_by_entity(self) -> dict:
        out = {}
        for ent, sym, usd, n in self.db.execute("SELECT entity, symbol, SUM(usd), COUNT(DISTINCT wallet) FROM holdings GROUP BY entity, symbol"):
            e = out.setdefault(ent, {"total": 0.0, "tokens": {}}); e["total"] += usd or 0; e["tokens"][sym] = (e["tokens"].get(sym, 0) + (usd or 0))
        return out
    def holdings_wallets(self) -> int:
        return self.db.execute("SELECT COUNT(DISTINCT wallet) FROM holdings").fetchone()[0]
    def holdings_daily_set(self, day, entity, usd):
        self.db.execute("INSERT OR REPLACE INTO holdings_daily VALUES(?,?,?)", (day, entity, usd)); self.db.commit()
    def holdings_daily_since(self, day) -> List[Tuple[str, str, float]]:
        return list(self.db.execute("SELECT day, entity, usd FROM holdings_daily WHERE day>=? ORDER BY day", (day,)))
    def close(self): self.db.close()
