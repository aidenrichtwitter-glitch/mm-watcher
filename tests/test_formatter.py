from mmwatcher.formatter import Formatter, fmt_num, fmt_usd, short, tx_link
from mmwatcher.models import Alert

def A(kind="deposit", **kw):
    d = dict(key="k", ts=1.0, chain="ethereum", kind=kind, entity="Wintermute", cp="Binance", usd=2_500_000, amt="2.5M USDC", tx="0xabc")
    d.update(kw); return Alert(**d)

def test_number_formats():
    assert fmt_num(2_500_000) == "2.5M" and fmt_num(1_790) == "1.79K" and fmt_num(1_000_000_000) == "1B"
    assert fmt_num(250) == "250" and fmt_num(1.5) == "1.5" and fmt_num(0.0123456) == "0.01235"
    assert fmt_usd(654_930) == "$654.93K"
    assert short("0x2cCbdeadbeefdeadbeefdeadbeef000000bde8") == "0x2cCb…bde8" and short("abc") == "abc"

def test_deposit_matches_v1_format():
    f = Formatter()
    assert f.text(A()) == "🟠 Wintermute → Binance: 2.5M USDC ($2.5M) on Ethereum · deposit, possible sell (guess)"

def test_withdrawal_direction_reversed():
    f = Formatter(); t = f.text(A("withdrawal"))
    assert t.startswith("🟢 Binance → Wintermute:") and "withdrawal, possible buy (guess)" in t

def test_large_transfer_and_bmove():
    f = Formatter()
    assert f.text(A("out", cp="0x2cCb…bde8")).startswith("🔷 Wintermute → 0x2cCb…bde8:") and f.text(A("in", cp="0x2cCb…bde8")).startswith("🔷 0x2cCb…bde8 → Wintermute:")
    b = A("bmove", entity="Binance cold wallet → external address(es)", cp="", chain="bitcoin", amt="1K BTC", usd=44e6, extra="x")
    assert f.text(b) == "🟡 Binance cold wallet → external address(es): 1K BTC ($44M) on Bitcoin · x"

def test_short_tx_link_html_and_plain():
    f = Formatter(); a = A()
    assert f.line(a).endswith('<a href="https://etherscan.io/tx/0xabc">tx</a>')
    assert f.line(a, html=False).endswith("https://etherscan.io/tx/0xabc")
    assert tx_link("solana", "S") == "https://solscan.io/tx/S" and tx_link("bitcoin", "T") == "https://mempool.space/tx/T"

def test_html_is_escaped():
    assert "&lt;b&gt;" in Formatter().line(A(entity="<b>x"))

def test_batch_message_header_and_guess_footer():
    f = Formatter(); m = f.message([A(), A("out", key="k2", cp="0xab…cd")])
    assert m.html.startswith("<b>Market maker moves (2)</b>\n") and "guesses" in m.html
    single = f.message([A("out", cp="0xab…cd")])
    assert not single.html.startswith("<b>") and "guesses" not in single.html

def test_optional_template_flags_default_off_and_work():
    assert "🧊" not in Formatter().text(A()) and "#" not in Formatter().text(A())
    f = Formatter({"entity_emoji": True, "hashtags": True, "entity_emoji_map": {"Wintermute": "🧊"}})
    t = f.text(A()); assert "🧊 Wintermute" in t and t.endswith("#Wintermute")
