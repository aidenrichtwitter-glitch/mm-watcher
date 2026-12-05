"""Chain registry. Add a new chain by implementing chains.base.Chain and listing it here."""
from .base import Chain, Context
from .bitcoin import BitcoinChain
from .evm import EvmChain
from .solana import SolanaChain

CHAIN_FACTORIES = {
    "ethereum": lambda ctx: EvmChain(ctx, "ethereum"),
    "base": lambda ctx: EvmChain(ctx, "base"),            # stub-ready: enable in config + add watchlist/exchange rows (README "Adding chains")
    "arbitrum": lambda ctx: EvmChain(ctx, "arbitrum"),    # same; Blockscout instance or Etherscan V2 paid plan
    "bsc": lambda ctx: EvmChain(ctx, "bsc"),              # same; needs Etherscan V2 (paid) or a BSC RPC-based provider
    "solana": lambda ctx: SolanaChain(ctx),
    "bitcoin": lambda ctx: BitcoinChain(ctx),
}

def build_chains(ctx):
    cfg = ctx.cfg["chains"]
    return [CHAIN_FACTORIES[n](ctx) for n, c in cfg.items() if c.get("enabled") and n in CHAIN_FACTORIES]
