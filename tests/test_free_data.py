import json
import sys
from datetime import date
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import free_data as fd  # noqa: E402
import loss_guard  # noqa: E402
import trade_memory  # noqa: E402

VIX = "DATE,OPEN,HIGH,LOW,CLOSE\n" + "".join(f"d{i},1,1,1,{10 + i % 20}\n" for i in range(300))
SHORT = "Date|Symbol|ShortVolume|ShortExemptVolume|TotalVolume|Market\n20261125|AAPL|50|0|100|Q\n20261125|BAD|x|0|y|Q\n"
HALT = ("<rss><channel><item><ndaq:IssueSymbol>STOP</ndaq:IssueSymbol><ndaq:ResumptionTradeTime></ndaq:ResumptionTradeTime></item>"
        "<item><ndaq:IssueSymbol>BACK</ndaq:IssueSymbol><ndaq:ResumptionTradeTime>10:00:00</ndaq:ResumptionTradeTime></item></channel></rss>")


def test_public_data_is_parsed_and_halted_names_are_blocked(tmp_path, monkeypatch):
    monkeypatch.setattr(fd, "path", lambda: tmp_path / "free.json")

    def fetch(url, timeout=20):
        if "VIX" in url:
            return VIX
        if "shvol20261128" in url:
            raise OSError("holiday")
        return SHORT if "shvol" in url else HALT
    out = fd.collect(fetch, today=date(2026, 11, 28), now=1000)
    assert out["short"] == {"AAPL": 0.5} and out["short_date"] == "20261127" and out["halts"] == ["STOP"] and out["vix"]["close"] == 29
    assert fd.halted("STOP", now=1500) and not fd.halted("BACK", now=1500) and not fd.halted("STOP", now=99999)
    assert "VIX 29.0" in fd.vix_line()


def chart(data, symbol, returns):
    c = 100 * np.cumprod(1 + returns)
    (data / "charts").mkdir(parents=True, exist_ok=True)
    (data / "charts" / f"{symbol}.json").write_text(json.dumps({"daily": [[i, v, v, v, v, 1] for i, v in enumerate(c.tolist())]}))


def test_portfolio_tail_risk_blocks_oversized_wild_positions(tmp_path):
    r = np.random.default_rng(3)
    chart(tmp_path, "WILD", r.normal(0, 0.08, 300))
    chart(tmp_path, "CALM", r.normal(0, 0.005, 300))
    state = {"cash_usd": 1000, "positions": {}, "last_prices": {}}
    buy = lambda t: [{"ticker": t, "side": "BUY", "qty": 2, "limit_price": 100}]   # noqa: E731
    assert "하위 5%" in loss_guard.tail_violations(buy("WILD"), state, tmp_path)[0]
    assert loss_guard.tail_violations(buy("CALM"), state, tmp_path) == []
    assert loss_guard.tail_violations([{"ticker": "WILD", "side": "SELL"}], state, tmp_path) == []


def test_memory_uses_only_real_paper_results():
    rows = [{"ticker": "A", "side": "SELL", "realized_pnl": 2.0, "book": "모의", "reason": "익절"},
            {"ticker": "A", "side": "SELL", "realized_pnl": -1.0, "book": "모의", "reason": "손절"},
            {"ticker": "A", "side": "SELL", "realized_pnl": 99.0, "book": "모의(재현)"}]
    assert trade_memory.line("A", rows) == "과거 2회 청산 1승, 합계 +1.00$, 직전 -1.00$(손절)"
    assert trade_memory.line("B", rows) == ""
