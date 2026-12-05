"""DEX swap decoding for watched wallets (feature `dex_swaps`).

EVM: the chain module groups a wallet's transfer legs by tx hash. If, in ONE tx, the wallet sent asset A and received a different
asset B (and no leg touched a known exchange address), that is an atomic swap. For swaps above swaps.min_usd the tx logs are
checked (Blockscout, one call) for a DEX Swap event; the venue is named from the event signature (keccak topics below).
Solana: balance deltas of the wallet inside one tx (out A, in B) are already atomic; the venue comes from the DEX program ids.
Either way the wallet's trade is definite (it gave A and got B); whether that moved the market is a different question."""
from __future__ import annotations
import logging
from collections import defaultdict
from typing import Dict, List, Optional, Tuple
from .models import Swap

log = logging.getLogger("mmw.swaps")

SWAP_TOPICS = {   # keccak256 of the event signature
    "0xd78ad95fa46c994b6551d0da85fc275fe613ce37657fb8d5e3d130840159d822": "Uniswap V2-style",   # Swap(address,uint256,uint256,uint256,uint256,address)
    "0xc42079f94a6350d7e6235f29174924f928cc2ac818eb64fed8004e115fbcca67": "Uniswap V3-style",   # Swap(address,address,int256,int256,uint160,uint128,int24)
    "0x19b47279256b2a23a1665c810c8d55a1758940ee09377d4f8d26497a3577dc83": "PancakeSwap V3",     # Swap(...,uint128,uint128)
    "0x40e9cecb9f5f1f1c5b9c97dec2917b7ee92e57ba5563708daca94dd84ad7112f": "Uniswap V4",         # Swap(bytes32,address,int128,int128,uint160,uint128,int24,uint24)
    "0x2170c741c41531aec20e7c107c24eecfdd15e69c9bb0a8dd37b1840b9e0b207b": "Balancer",           # Swap(bytes32,address,address,uint256,uint256)
    "0x8b3e96f2b889fa771c53c981b40daf005f63f637f1869f707052d15a3dd97140": "Curve",              # TokenExchange(address,int128,uint256,int128,uint256)
    "0xd013ca23e77a65003c2c659c5442c00c805371b7fc1ebd4c206c41d1536bd90b": "Curve",              # TokenExchangeUnderlying
    "0xb2e76ae99761dc136e598d4a629bb347eccb9532a5f8bbd72e18467c3c34cc98": "Curve",              # TokenExchange (v2 pools)
    "0x143f1f8e861fbdeddd5b46e844b7d3ac7b86a122f36e8c463859ee6811b1f29c": "Curve",              # TokenExchange (tricrypto-ng)
}
SOLANA_DEX_PROGRAMS = {
    "JUP6LkbZbjS1jKKwapdHNy74zcZ3tLUZoi5QNyVTaV4": "Jupiter",
    "675kPX9MHTjS2zt1qfr1NYHuzeLXfQM9H24wFSUt1Mp8": "Raydium",
    "CAMMCzo5YL8w4VFF8KVHrK22GGUsp5VTaW7grrKgrWqK": "Raydium CLMM",
    "CPMMoo8L3F4NbTegBCKVNunggL7H1ZpdTHKxQB5qKP1C": "Raydium CPMM",
    "whirLbMiicVdio4qvUfM5KAg6Ct8VwpYzGff3uctyCc": "Orca",
    "LBUZKhRxPF3XUpBCjp4YzTKgLccjZhTSDM9YuVaPwxo": "Meteora",
    "pAMMBay6oceH9fJKBRHGP5D4bD4sWpmSwMn52FMfXEA": "PumpSwap",
    "6EF8rrecthR5Dkzon8Nwu78hRvfCKubJ14M5uBEwF6P": "Pump.fun",
}

def side_of(sold_symbol: str, bought_symbol: str, stables) -> str:
    s_st, b_st = sold_symbol.upper() in stables, bought_symbol.upper() in stables
    if s_st and not b_st: return "buy"
    if b_st and not s_st: return "sell"
    return "swap"

def evm_group_swaps(chain: str, wallet, events, stables, exch_of) -> Tuple[List[Swap], set]:
    """events: EvmEvent list for ONE watched wallet (new, non-baseline). Returns (swaps, ids of events consumed by swaps).
    exch_of(addr) -> exchange name or None."""
    wa = wallet.address.lower()
    by_tx: Dict[str, list] = defaultdict(list)
    for ev in events: by_tx[ev.hash].append(ev)
    swaps, used = [], set()
    for h, evs in by_tx.items():
        outs = [e for e in evs if e.fr.lower() == wa and e.to.lower() != wa]
        ins = [e for e in evs if e.to.lower() == wa and e.fr.lower() != wa]
        if not outs or not ins: continue
        if any(exch_of(e.to) or e.to_exchange for e in outs) or any(exch_of(e.fr) or e.fr_exchange for e in ins): continue
        key = lambda e: (e.token or "").lower() or e.symbol
        agg_out: Dict[str, list] = {}; agg_in: Dict[str, list] = {}
        for e in outs: agg_out.setdefault(key(e), []).append(e)
        for e in ins: agg_in.setdefault(key(e), []).append(e)
        net_out = {k: v for k, v in agg_out.items() if k not in agg_in}
        net_in = {k: v for k, v in agg_in.items() if k not in agg_out}
        if not net_out or not net_in: continue
        def pick(d):
            k = max(d, key=lambda k: (sum(e.usd or 0 for e in d[k]), sum(e.amount for e in d[k])))
            l = d[k]; return l[0], sum(e.amount for e in l), (sum(e.usd for e in l) if all(e.usd for e in l) else None)
        so, so_amt, so_usd = pick(net_out); bo, bo_amt, bo_usd = pick(net_in)
        usd = max([u for u in (so_usd, bo_usd) if u] or [0]) or None
        swaps.append(Swap(chain, h, min(e.ts for e in evs), f"{chain}:swap:{h}:{wa}", wallet.entity, wallet.address,
                          so.symbol, so_amt, so.token or "", bo.symbol, bo_amt, bo.token or "", usd))
        used |= {e.id for e in evs}
    return swaps, used

def confirm_evm_swap(http, blockscout_base: str, sw: Swap) -> None:
    """One Blockscout call: look for a DEX Swap event in the tx logs; sets venue + confirmed_event. Failures are fine (label stays 'swap')."""
    try:
        d = http.get("bs_logs", f"{blockscout_base.rstrip('/')}/transactions/{sw.tx}/logs", gap=0.35, retries=1, timeout=25)
        for it in d.get("items") or []:
            topics = it.get("topics") or []
            v = SWAP_TOPICS.get((topics[0] or "").lower()) if topics else None
            if v: sw.venue, sw.confirmed_event = v, True; return
    except Exception as e:
        log.info("swap log check skipped for %s: %s", sw.tx[:10], type(e).__name__)

def solana_swap(sig, ts, w, mine: Dict[str, float], priced: Dict[str, tuple], keys: List[str], pricing, min_usd: float) -> Optional[Swap]:
    """mine: mint -> delta for the watched wallet; priced: mint -> (delta, usd). Returns a Swap if the wallet gave one asset and got another."""
    big = max([abs(u) for _, u in priced.values()] or [0])
    if big < min_usd: return None
    sig_legs = {a: d for a, d in mine.items() if a not in priced or abs(priced[a][1]) >= 0.01 * big}
    outs = {a: d for a, d in sig_legs.items() if d < 0}; ins = {a: d for a, d in sig_legs.items() if d > 0}
    if not outs or not ins: return None
    def best(d):
        return max(d, key=lambda a: (abs(priced[a][1]) if a in priced else 0, abs(d[a])))
    so, bo = best(outs), best(ins)
    sym = lambda m: pricing.sol_symbol(m) or (m[:4] + "…")
    from .pricing import SOL_MINT
    venue = next((SOLANA_DEX_PROGRAMS[k] for k in keys if k in SOLANA_DEX_PROGRAMS), "")
    return Swap("solana", sig, ts, f"sol:swap:{sig}", w.entity, w.address, sym(so), abs(outs[so]), "" if so == SOL_MINT else so,
                sym(bo), ins[bo], "" if bo == SOL_MINT else bo, big, venue, bool(venue))
