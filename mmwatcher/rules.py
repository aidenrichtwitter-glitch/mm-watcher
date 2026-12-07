"""Rules/filters: turn chain Observations (Transfer, UtxoTx) into Alerts. Thresholds + direction classification live here only."""
from __future__ import annotations
import time
from typing import Optional
from .formatter import fmt_num, short
from .labels import is_forwarder_name
from .models import Alert, Swap, Transfer, UtxoTx
from .swaps import side_of

class Rules:
    def __init__(self, cfg, registry, btc_price):
        """cfg: Config (read live, so edits apply on reload). btc_price: callable -> float|None."""
        self.cfg, self.reg, self.btc_price = cfg, registry, btc_price
    def t(self, k): return self.cfg["thresholds"][k]

    def floor(self) -> float:
        """Smallest transfer still recorded as an aggregate part (inf when aggregation is off)."""
        return self.cfg["aggregate"]["min_part_usd"] if self.cfg["features"].get("aggregate_flows") else float("inf")

    def gate(self, a: Optional[Alert], minimum: float) -> Optional[Alert]:
        """>= minimum: a normal alert. Between the part floor and the minimum: a `sub` alert (recorded + aggregated, never posted alone)."""
        if a is None or not a.usd: return None
        if a.usd >= minimum: return a
        if a.usd >= self.floor(): a.sub = True; return a
        return None

    def evaluate(self, obs) -> Optional[Alert]:
        if getattr(obs, "baseline", False): return None
        if isinstance(obs, Transfer): return self.transfer(obs)
        if isinstance(obs, UtxoTx): return self.utxo(obs)
        if isinstance(obs, Swap): return self.swap(obs)
        return None

    # ---------------------------------------------------------------- DEX swaps (definite trades by the watched wallet)
    def swap(self, sw: Swap) -> Optional[Alert]:
        if not self.cfg["features"].get("dex_swaps") or not sw.usd or sw.usd < self.cfg["swaps"]["min_usd"]: return None
        stables = {x.upper() for x in self.cfg.get("stablecoins", [])}
        side = side_of(sw.sold_symbol, sw.bought_symbol, stables)
        sym, tok, amt = (sw.bought_symbol, sw.bought_token, sw.bought_amount) if side != "sell" else (sw.sold_symbol, sw.sold_token, sw.sold_amount)
        txt = f"{fmt_num(sw.sold_amount)} {sw.sold_symbol} → {fmt_num(sw.bought_amount)} {sw.bought_symbol}"
        return Alert(sw.key, sw.ts, sw.chain, "swap", sw.entity, sw.venue or "a DEX", sw.usd, txt, sw.tx,
                     "Swap event in tx" if sw.confirmed_event else "", wallet=sw.wallet, symbol=sym, token=tok, amount=amt, side=side)

    # ---------------------------------------------------------------- account-style chains
    def transfer(self, tr: Transfer) -> Optional[Alert]:
        if not tr.usd or not tr.counterparties: return None
        sent = tr.direction == "sent"
        cps = tr.counterparties
        best = max(cps, key=lambda c: c.amount)
        for c in cps:
            w = self.reg.watch_row(tr.chain, c.addr)
            if w and w.entity == tr.entity and len(cps) == 1: return None      # internal move between same entity's wallets
        exch = []
        for c in cps:
            n = self.reg.exchange_name(tr.chain, c.addr) or c.exchange_tag
            if n: exch.append((n, c.amount))
        amt_txt = f"{fmt_num(tr.amount)} {tr.symbol}"
        def mk(kind, cp, cp_kind="", cp_addr=""):
            return Alert(tr.key, tr.ts, tr.chain, kind, tr.entity, cp, tr.usd, amt_txt, tr.tx,
                         wallet=tr.wallet, symbol=tr.symbol, token=tr.token, amount=tr.amount, cp_kind=cp_kind, cp_addr=cp_addr)
        if exch:
            name = max(exch, key=lambda x: x[1])[0]
            return self.gate(mk("deposit" if sent else "withdrawal", name, "exchange", best.addr), self.t("exchange_flow_usd"))
        if not self.t("include_other_large_transfers") or tr.usd < min(self.t("other_transfer_usd"), self.floor()): return None
        if best.is_contract and not (self.cfg["features"].get("unknown_flows") and is_forwarder_name(best.label)):
            return None                             # DEX / router / bridge legs are not wallet-to-wallet transfers (named deposit forwarders are kept)
        w = self.reg.watch_row(tr.chain, best.addr)
        if w and w.entity == tr.entity: return None
        if w: return self.gate(mk("out" if sent else "in", w.entity, "firm", best.addr), self.t("other_transfer_usd"))
        # neither an exchange nor a tracked firm: an unlabeled wallet. Tracked on its own (possible client / OTC counterparty; unconfirmed).
        return self.gate(mk("out" if sent else "in", best.label or short(best.addr), "unknown", best.addr), self.t("other_transfer_usd"))

    # ---------------------------------------------------------------- bitcoin
    def utxo(self, tx: UtxoTx) -> Optional[Alert]:
        price = self.btc_price()
        if not price: return None
        reg, ins, outs = self.reg, tx.ins, tx.outs
        ex_btc = lambda a: reg.exchange_row("bitcoin", a)
        key = f"btc:{tx.txid}"
        ext = {a: v for a, v in outs.items() if a not in ins}            # outputs not returned to an input address (i.e. not change)
        def exch_of(d):
            tot = {}
            for a, v in d.items():
                r = ex_btc(a)
                if r: tot[r["exchange"]] = tot.get(r["exchange"], 0) + v
            return tot
        def mk(kind, entity, cp, btc, extra="", wallet="", cp_kind="", cp_addr=""):
            return Alert(key, tx.ts, "bitcoin", kind, entity, cp, btc * price, f"{fmt_num(btc)} BTC", tx.txid, extra,
                         wallet=wallet, symbol="BTC", amount=btc, cp_kind=cp_kind, cp_addr=cp_addr)
        is_watch = lambda a: reg.watch_row("bitcoin", a) is not None
        mm_in = [a for a in ins if is_watch(a)]
        mm_out = [a for a in outs if is_watch(a)]
        ex_min, other_min, bmin = self.t("exchange_flow_usd"), self.t("other_transfer_usd"), self.t("binance_btc_move_usd")
        incl = self.t("include_other_large_transfers")
        if mm_in or mm_out:
            wallet = (mm_in or mm_out)[0]; ent = reg.watch_row("bitcoin", wallet).entity
            if mm_in:
                ext2 = {a: v for a, v in ext.items() if not is_watch(a)}
                ex_tot = exch_of(ext2); dep = oth = None
                if ex_tot:
                    nm = max(ex_tot.items(), key=lambda x: x[1])[0]; btc = sum(ex_tot.values()) / 1e8
                    dep = self.gate(mk("deposit", ent, nm, btc, wallet=wallet, cp_kind="exchange"), ex_min)
                    if dep and not dep.sub: return dep
                non_ex = {a: v for a, v in ext2.items() if not ex_btc(a)}
                other = sum(non_ex.values()) / 1e8
                if incl and non_ex:
                    top = max(non_ex, key=lambda a: non_ex[a])
                    oth = self.gate(mk("out", ent, short(top), other, wallet=wallet, cp_kind="unknown", cp_addr=top), other_min)
                    if oth and not oth.sub: return oth
                return dep or oth                                   # sub-minimum parts (or None)
            recv = sum(outs[a] for a in mm_out) / 1e8
            ex_in = exch_of(ins)
            if ex_in:
                nm = max(ex_in.items(), key=lambda x: x[1])[0]
                return self.gate(mk("withdrawal", ent, nm, recv, wallet=wallet, cp_kind="exchange"), ex_min)
            if incl:
                top = max(ins, key=lambda a: ins[a])
                return self.gate(mk("in", ent, short(top), recv, wallet=wallet, cp_kind="unknown", cp_addr=top), other_min)
            return None
        # ---- exchange whale rules: standalone moves of a tracked exchange's own BTC wallets (cfg thresholds.exchange_whale_exchanges, default Binance)
        tracked = set(self.cfg["thresholds"].get("exchange_whale_exchanges") or ["Binance"])
        xname = lambda a: (ex_btc(a) or {}).get("exchange")
        x_in = [a for a in ins if xname(a) in tracked]
        if x_in:
            X = max(((n, sum(ins[a] for a in x_in if xname(a) == n)) for n in {xname(a) for a in x_in}), key=lambda t: t[1])[0]
            kinds_in = {ex_btc(a)["kind"] for a in x_in if xname(a) == X}
            dest_same = {a: v for a, v in ext.items() if xname(a) == X}
            dest_ext = {a: v for a, v in ext.items() if xname(a) != X}
            kin = "cold" if "cold" in kinds_in else ("reserve" if "reserve" in kinds_in else "hot")
            if dest_ext:
                btc = sum(dest_ext.values()) / 1e8
                if btc * price >= bmin:
                    names = exch_of(dest_ext)
                    dst = (max(names.items(), key=lambda x: x[1])[0] + " wallet") if names else "external address(es)"
                    return mk("bmove", f"{X} {kin} wallet → {dst}", X, btc,
                              "apparent external · not necessarily a sale" if not names else "", cp_kind="external")
                return None
            if dest_same:
                btc = sum(dest_same.values()) / 1e8
                kout = {ex_btc(a)["kind"] for a in dest_same}
                cold_involved = bool(kinds_in & {"cold", "reserve"}) or bool(kout & {"cold", "reserve"})
                if btc * price < bmin: return None
                if not cold_involved and not self.t("binance_btc_hot_internal_alerts"): return None      # hot<->hot churn suppressed
                kd = "cold" if "cold" in kout else ("reserve" if "reserve" in kout else "hot")
                return mk("bmove", f"{X} internal: {kin} → {kd}", X, btc, "internal reshuffle (not a trade)", cp_kind="internal")
            return None
        dest_x = {a: v for a, v in ext.items() if xname(a) in tracked}
        if dest_x and self.t("binance_btc_inflow_alerts"):
            btc = sum(dest_x.values()) / 1e8
            if btc * price >= bmin:
                X = max(((n, sum(v for a, v in dest_x.items() if xname(a) == n)) for n in {xname(a) for a in dest_x}), key=lambda t: t[1])[0]
                src_ex = exch_of(ins)
                src = max(src_ex.items(), key=lambda x: x[1])[0] if src_ex else "external address(es)"
                return mk("bmove", f"{src} → {X} wallet", X, btc, "large inflow, possible sell (guess)", cp_kind="inflow")
        return None
