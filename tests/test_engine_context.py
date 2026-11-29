import json
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import engine_context as ec  # noqa: E402
import loss_guard  # noqa: E402


def chart(data, symbol, daily_vol, seed=1, n=200):
    r = np.random.default_rng(seed)
    c = 100 * np.exp(np.cumsum(r.normal(0, daily_vol, n)))
    rows = [[i * 86400, float(c[i - 1] if i else 100), float(c[i] * (1 + daily_vol / 2)), float(c[i] * (1 - daily_vol / 2)), float(c[i]), 1000]
            for i in range(n)]
    (data / "charts").mkdir(parents=True, exist_ok=True)
    (data / "charts" / f"{symbol}.json").write_text(json.dumps({"daily": rows}))


def test_volatile_stocks_get_smaller_caps(tmp_path):
    chart(tmp_path, "CALM", 0.01)
    chart(tmp_path, "WILD", 0.05)
    assert ec.annual_vol("WILD", tmp_path) > 3 * ec.annual_vol("CALM", tmp_path)
    assert ec.weight_cap("WILD", tmp_path) < 0.08 < ec.weight_cap("CALM", tmp_path) and ec.weight_cap("NONE", tmp_path) is None
    state = {"cash_usd": 1000, "positions": {}, "last_prices": {}}
    buy = lambda t, qty: [{"ticker": t, "side": "BUY", "qty": qty, "limit_price": 100}]   # noqa: E731
    assert "상한" in loss_guard.size_violations(buy("WILD", 1.5), state, tmp_path)[0]      # 15% 비중
    assert loss_guard.size_violations(buy("WILD", 0.3), state, tmp_path) == []
    assert loss_guard.size_violations([{"ticker": "WILD", "side": "SELL", "qty": 9, "limit_price": 100}], state, tmp_path) == []


def test_reports_carry_metrics_learned_rank_and_honest_verdict(tmp_path):
    chart(tmp_path, "MSFT", 0.02)
    (tmp_path / "learned_scores.json").write_text(json.dumps({"percentile": {"MSFT": 0.9}}))
    (tmp_path / "research_swing.json").write_text(json.dumps({"from": "a", "to": "b", "tried": 6, "passed": []}))
    out = ec.enrich("[스윙 엔진]\n- MSFT: 눌림\n- 없음\n", "swing", tmp_path)
    assert "- MSFT: 눌림 | 연변동성" in out and "학습순위 상위 10%" in out and "s점수" in out
    assert "통과한 방식 없음" in out and "- 없음 |" not in out


def test_verdict_compares_with_just_holding_the_index(tmp_path):
    (tmp_path / "research_long.json").write_text(json.dumps({"from": "a", "to": "b", "tried": 2, "passed": [], "table": {
        "qqq": {"전체": {"cagr": 0.18}}, "universe": {"전체": {"cagr": 0.03}}, "momentum": {"전체": {"cagr": 0.02}},
        "high52": {"전체": {"cagr": 0.06}}}}))
    assert "QQQ 보유 연 18%, 시험한 방식 중 최고 연 6%" in ec.verdict("long", tmp_path)
