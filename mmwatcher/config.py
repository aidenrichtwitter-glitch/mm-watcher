"""Configuration: YAML file + environment overrides. Secrets (tokens, API keys) come ONLY from the environment."""
from __future__ import annotations
import copy, os
import yaml

DEFAULTS = {
    "poll_interval_sec": 90,
    "slow_chains": ["solana"],     # polled last (after Hyperliquid); in oneshot runs capped at slow_chain_max_sec, rotating wallets
    "slow_chain_max_sec": 90,
    "heartbeat_minutes": 10,
    "thresholds": {               # ADJUSTABLE DEFAULTS chosen by us, not researched values
        "exchange_flow_usd": 700_000,      # single exchange deposit/withdrawal minimum (Aiden, Dec 5 2026)
        "other_transfer_usd": 1_000_000,
        "binance_btc_move_usd": 5_000_000,
        "binance_btc_hot_internal_alerts": False,   # hot<->hot Binance churn stays suppressed
        "binance_btc_inflow_alerts": False,         # "external -> Binance wallet" >= $5M; muted by default (these look like Binance deposit-address sweeps)
        "binance_btc_poll_min_balance_btc": 100,
        "include_other_large_transfers": True,
        "exchange_whale_exchanges": ["Binance"],   # exchanges whose BTC cold/reserve/hot wallets (lists/exchanges.csv) are polled for standalone whale moves; add a name here + rows in the csv to cover another exchange
    },
    "batching": {"window_sec": 120, "max_messages_per_hour": 12, "max_lines_per_message": 8, "stale_alert_max_age_min": 180, "promote_after_min": 45},
    "chains": {
        "ethereum": {"enabled": True, "provider": "auto", "include_internal_txs": True, "token_min_holders": 300, "max_pages": 4,
                     "blockscout_url": "https://eth.blockscout.com/api/v2", "etherscan_chainid": 1},
        "solana": {"enabled": True, "rpc_url": "https://api.mainnet-beta.solana.com", "max_tx_per_wallet_cycle": 25},
        "bitcoin": {"enabled": True, "mempool_url": "https://mempool.space/api", "fallback_url": "https://blockstream.info/api"},
        # base is on (B2C2's EOA is active there); arbitrum / bsc stay off - they need watchlist/exchange rows and a reachable API (see README)
        "base": {"enabled": True, "provider": "blockscout", "blockscout_url": "https://base.blockscout.com/api/v2", "etherscan_chainid": 8453,
                 "include_internal_txs": False, "token_min_holders": 300, "max_pages": 4},
        "arbitrum": {"enabled": False, "provider": "blockscout", "blockscout_url": "https://arbitrum.blockscout.com/api/v2", "etherscan_chainid": 42161,
                     "include_internal_txs": False, "token_min_holders": 300, "max_pages": 4},
        "bsc": {"enabled": False, "provider": "etherscan", "etherscan_chainid": 56, "include_internal_txs": False, "token_min_holders": 300, "max_pages": 4},
    },
    "lists": {"dir": "./lists", "watchlist": "watchlist.csv", "exchanges": ["exchanges.csv", "exchanges_deposit_addrs.csv"]},
    "state": {"dir": "./data"},
    "sinks": [{"type": "telegram"}],
    "features": {                 # message features - each can be switched off independently
        "group_bursts": True,     # same entity+exchange+direction+chain in one batch -> one line with numbered tx links
        "chart_links": True,      # 📈 link (DexScreener for tokens, TradingView for BTC/ETH/SOL/BNB)
        "net_flow_line": True,    # per-entity 1h net exchange flow appended when that entity alerts
        "size_context": True,     # "14x median (7d)" when the wallet has >= history.min_samples prior transfers
        "dormancy_context": True, # "first move in 10d"
        "followups": True,        # ~1h later reply to the original message with the price change
        "daily_digest": True,     # one summary per day at digest.hour_utc
        # --- upgrades (Dec 2026); each can be switched off independently
        "priority_tiers": True,   # only high-signal alerts notify; the rest are silent messages or digest-only (tiers:)
        "matched_flows": True,    # deposit token X + withdraw stables from the same exchange (or reverse) -> likely sold / bought
        "trade_flow": True,       # follow-up adds Binance taker buy/sell share after the move (majors only; market-wide)
        "dex_swaps": True,        # decode DEX swaps by watched wallets (EVM transfer legs + Swap events; Solana balance deltas)
        "base_rates": False,      # OFF: historical hit-rate lines are never shown in posts (none passed strict testing)
        "holdings": True,         # rotate balance snapshots of tracked wallets (feeds digest / weekly)
        "anomaly_30d": True,      # 'largest <entity> <kind> in 30d' badge (+ notify tier)
        "weekly_report": True,    # weekly summary with a chart image (sendPhoto)
        "hyperliquid": True,      # positions of publicly attributed Hyperliquid accounts (lists/hyperliquid.csv)
        "aggregate_flows": True,  # sum sub-minimum transfers per (entity, counterparty, token, direction) over aggregate.window_min
        # --- message redesign (Dec 2026, docs/MESSAGE_FORMAT.md); each switch is independent, all on by default except topics_routing
        "card_layout": True,      # bold headline card: size badge, amount, token, direction, entity + DEPOSIT/WITHDRAWAL/TRANSFER/INTERNAL tag
        "heat_bar": True,         # 5-cell 🟥/⬜ bar: size vs the wallet's own 7d median (only when that history exists)
        "price_line": True,       # "BTC $91,240 (−0.8% 1h)" at alert time
        "url_buttons": True,      # inline URL buttons: Tx / Chart / Wallet / Trade on OpenGrid (biggest move of a batch)
        "expandable": True,       # tx lists, stats, net-flow and footer inside <blockquote expandable>
        "sort_by_usd": True,      # biggest first; beyond card.top_n -> one "+N smaller moves" line inside the expandable part
        "scoreboard": True,       # one pinned message with each firm's 24h net exchange flow, edited every ~20 min
        "mini_chart": True,       # whale (>= card.whale_usd) cards: ~6h price chart with the transfer marked (sendPhoto)
        "daily_recap": True,      # 8 AM CST: top moves, net flow per firm, how the guesses looked since
        "exchange_whales": True,  # exchange whale moves (standalone cold/reserve/hot wallet moves): size-tiered alerts, ranked in the recap, own section (not in MM net) on scoreboard + leaderboard
        "unknown_flows": True,    # transfers to/from UNLABELED wallets: own category ("to unknown wallet · possible client/OTC"), own leaderboard columns, never mixed into exchange net
        "leaderboard": True,      # public GitHub Pages leaderboard + 📊 Leaderboard URL button (never a bot command; Success Bot already owns the update stream)
        "topics_routing": False,  # forum topics per category (telegram.topics); OFF until the group has Topics + ids are set
    },
    "tiers": {                    # Telegram best practice: notify only for high-signal messages
        "notify_usd": 5_000_000,          # deposit/withdrawal/swap/transfer at or above this -> notification
        "digest_only_below_usd": 250_000, # exchange flows below this skip the chat and only appear in the digest (0 = off)
        "notify_kinds": ["matched", "anomaly"],   # badges that always notify
        "perp_notify_usd": 25_000_000,    # Hyperliquid position change that notifies
        "exchange_whale_notify_usd": 100_000_000,   # exchange whale move (feature exchange_whales) at or above this -> notification; below -> silent message (our default, adjustable)
        "exchange_whale_loud_usd": 1_000_000_000,   # at or above this the card gets a 🚨 badge (still one notification)
    },
    "quiet_hours": {"enabled": False, "start": "22:00", "end": "07:00", "utc_offset_hours": -6},   # all messages silent in this window
    "telegram": {
        "topics": {"BTC": None, "ETH": None, "Stables": None, "Hyperliquid": None, "Digest": None},   # category -> message_thread_id; used only if features.topics_routing and the id is set
        "threads": {},            # forum groups only: {alert: 12, swap: 34, followup: 12, digest: 56, weekly: 56, perp: 78} (message_thread_id)
        "max_messages_per_day": 120,      # all kinds together; per-hour caps live in batching/followups
        "max_edits_per_hour": 10,
        "min_gap_sec": 1.1,               # never more than ~1 msg/s per chat (Bot FAQ)
    },
    "card": {"top_n": 5, "dolphin_usd": 1_000_000, "whale_usd": 5_000_000, "opengrid_url": "https://opengrid.us"},     # badge sizes: <1M 🐟, 1-5M 🐬, 5M+ 🐋
    "scoreboard": {"window_hours": 24, "min_interval_min": 20, "refresh_unchanged_min": 60, "pin": True, "pin_retry_hours": 6, "max_resend": 1},
    "recap": {"hour_cst": 8, "top_moves": 5, "max_calls": 6},
    "leaderboard": {"url": "https://aidenrichtwitter-glitch.github.io/mm-watcher/",
                    "min_interval_min": 15,          # Pages republish at most this often (force-push, single commit)
                    "windows": {"1h": 3600, "24h": 86400, "7d": 604800, "30d": 2592000},
                    "breakdown_top": 8},
    # Address labels: exchange attribution for counterparties the chain data leaves untagged (cached lookups, see labels.py).
    # ttl / budget / batch are OUR defaults (keep a oneshot run well inside its 4-7 min), not researched values.
    "labels": {"enabled": True, "url": "https://metadata.services.blockscout.com/api/v1/metadata", "ttl_hit_days": 14, "ttl_miss_hours": 24,
               "max_lookups_per_run": 300, "batch": 50},
    "market": {"timeout_sec": 8, "chart_hours": 6},
    "matched_flows": {"window_hours": 12, "min_ratio": 0.5, "edit_original": True},     # 12h / 50% are OUR defaults, not researched values
    "trade_flow": {"symbols": ["BTC", "ETH", "SOL", "BNB", "XRP", "DOGE", "LINK", "UNI", "AAVE", "AVAX", "ARB", "OP", "PEPE", "WIF", "ENA", "SUI", "TRX", "LTC"],
                   "aliases": {"WETH": "ETH", "WBTC": "BTC", "CBBTC": "BTC", "WSOL": "SOL", "STETH": "ETH"}},
    "swaps": {"min_usd": 500_000},
    # Aggregate threshold: smaller transfers of the same (entity, counterparty, token, direction) are summed over a rolling
    # window and alert as ONE line once the total reaches the same minimum (exchange_flow_usd / other_transfer_usd).
    # window_min and min_part_usd are OUR defaults, not researched values.
    "aggregate": {"window_min": 30, "min_part_usd": 25_000, "max_links": 6},
    "base_rates": {"min_n": 30, "horizon": "24h", "file": "research/track_record.json"},
    "holdings": {"wallets_per_run": 4, "min_usd": 10_000},
    "anomaly": {"window_days": 30, "min_prior": 10},
    "weekly": {"weekday_utc": 0, "hour_utc": 0},      # Monday 00:00 UTC = Sunday 6 PM CST
    "hyperliquid": {"list": "hyperliquid.csv", "change_usd": 10_000_000, "anchor_min": 60, "api": "https://api.hyperliquid.xyz/info"},
    "history": {"min_usd": 10_000, "window_days": 7, "min_samples": 10, "dormant_days": 7},
    "net_flow": {"window_min": 60},
    "followups": {"delay_min": 60, "min_usd": 1_000_000, "max_per_hour": 4, "kinds": ["deposit", "withdrawal"], "max_attempts": 3, "max_lines": 4},
    "digest": {"hour_utc": 0, "top_entities": 8, "top_flows": 3},      # 00:00 UTC = 6 PM CST (UTC-6)
    "stablecoins": ["USDC", "USDT", "DAI", "USDS", "FDUSD", "PYUSD", "RLUSD", "USD1", "USDE", "TUSD", "BUSD", "GUSD", "USDP", "LUSD", "FRAX", "USDD", "CRVUSD", "EURC"],
    "format": {"show_base_rate_badge": False,      # historical hit-rate lines stay OFF: none passed strict testing (docs/PREREG_track_record.md)
               "entity_emoji": True, "hashtags": True, "max_tx_links": 10, "size_min_multiple_to_show": 1.0, "fire_multiple": 10,
               "entity_emoji_map": {"Wintermute": "🧊", "Jump Trading": "🦘", "DWF Labs": "🐋", "GSR": "📊", "Amber Group": "🟧", "Cumberland": "🏛", "B2C2": "🔁"}},
}

def _merge(a, b):
    for k, v in b.items():
        if isinstance(v, dict) and isinstance(a.get(k), dict): _merge(a[k], v)
        else: a[k] = v
    return a

class Config(dict):
    def g(self, dotted, default=None):
        cur = self
        for p in dotted.split("."):
            if not isinstance(cur, dict) or p not in cur: return default
            cur = cur[p]
        return cur
    def replace(self, other):
        self.clear(); self.update(other)

def load(path=None) -> Config:
    data = copy.deepcopy(DEFAULTS)
    path = path or os.environ.get("MMW_CONFIG") or ("config.yaml" if os.path.exists("config.yaml") else None)
    if path and os.path.exists(path):
        with open(path) as f: _merge(data, yaml.safe_load(f) or {})
    env = os.environ
    if env.get("MMW_SINKS"):                         # e.g. MMW_SINKS=stdout  or  telegram,webhook
        data["sinks"] = [{"type": t.strip()} for t in env["MMW_SINKS"].split(",") if t.strip()]
    if env.get("MMW_STATE_DIR"): data["state"]["dir"] = env["MMW_STATE_DIR"]
    if env.get("MMW_LISTS_DIR"): data["lists"]["dir"] = env["MMW_LISTS_DIR"]
    if env.get("MMW_POLL_INTERVAL_SEC"): data["poll_interval_sec"] = int(env["MMW_POLL_INTERVAL_SEC"])
    if env.get("SOLANA_RPC_URL"): data["chains"]["solana"]["rpc_url"] = env["SOLANA_RPC_URL"]
    elif env.get("HELIUS_API_KEY"): data["chains"]["solana"]["rpc_url"] = "https://mainnet.helius-rpc.com/?api-key=" + env["HELIUS_API_KEY"]
    if env.get("MMW_CHAINS"):                         # e.g. MMW_CHAINS=bitcoin,solana
        want = {c.strip() for c in env["MMW_CHAINS"].split(",")}
        for name, c in data["chains"].items(): c["enabled"] = name in want
    return Config(data)

def formatter_opts(cfg):
    """Flatten the config sections the Formatter needs."""
    o = dict(cfg["format"]); o.update(cfg["features"])
    o["card"] = cfg["card"]; o["leaderboard_cfg"] = cfg.get("leaderboard") or {}; o["show_base_rate_badge"] = bool(cfg["format"].get("show_base_rate_badge", False))
    o["exchange_whale_loud_usd"] = cfg["tiers"].get("exchange_whale_loud_usd", 1_000_000_000); o["stablecoins"] = cfg["stablecoins"]; o["agg_max_links"] = cfg["aggregate"]["max_links"]; o["net_flow_window_min"] = cfg["net_flow"]["window_min"]
    return o
