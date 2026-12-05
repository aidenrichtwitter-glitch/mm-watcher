from .base import Sink
from .stdout import StdoutSink
from .telegram import TelegramSink
from .webhook import WebhookSink

def build_sinks(cfg):
    out = []
    for s in cfg.get("sinks", []):
        t = s["type"]
        if t == "stdout": out.append(StdoutSink(**{k: v for k, v in s.items() if k != "type"}))
        elif t == "telegram":
            tg = cfg.get("telegram") or {}
            topics = tg.get("topics") if (cfg.get("features") or {}).get("topics_routing") else None      # topics are used ONLY when routing is switched on
            out.append(TelegramSink(**{"threads": tg.get("threads") or {}, "topics": topics, "min_gap_sec": tg.get("min_gap_sec", 1.1), **{k: v for k, v in s.items() if k != "type"}}))
        elif t == "webhook": out.append(WebhookSink(**{k: v for k, v in s.items() if k != "type"}))
        else: raise ValueError(f"unknown sink type {t}")
    return out
