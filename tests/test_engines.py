import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import engine  # noqa: E402
import engine_long  # noqa: E402
import engine_swing  # noqa: E402


def frame(n=420, seed=1, drift=0.001):
    r = np.random.default_rng(seed)
    c = 100 * np.exp(np.cumsum(r.normal(drift, 0.015, n)))
    idx = pd.bdate_range("2024-01-01", periods=n)
    return pd.DataFrame({"open": c, "high": c * 1.01, "low": c * 0.99, "close": c, "volume": r.integers(100, 300, n)}, index=idx)


def test_each_engine_has_its_own_roster():
    flat = lambda kind, n, found, held: [a for s in engine.agents(kind, n, found, held) for a in s]  # noqa: E731
    assert flat("intraday", 2, [], []) == [] and flat("swing", 1, [], []) == []               # 후보 없으면 토큰 0
    day = flat("intraday", 1, ["NVDA"], [])
    assert day == ["02", "06", "11", "18", "19"]                                              # 분봉 pod 는 토론 없이 짧게
    swing, long_ = flat("swing", 1, ["NVDA"], ["AAPL"]), flat("long", 1, [], [])
    assert swing[0] == "21" and "07" not in swing and len(day) < len(swing) < len(long_)
    assert {"01", "03", "07", "08", "09", "10", "12"} <= set(long_)
    assert flat("intraday", 3, [], ["NVDA"]) == ["21"]


def test_swing_buys_only_engine_signals(tmp_path, monkeypatch):
    monkeypatch.setattr(engine.common, "DATA", tmp_path)
    (tmp_path / "engine_swing.md").write_text("[스윙 엔진]\n오늘 신호:\n- MSFT: 눌림 · 1\n", encoding="utf-8")
    buy = lambda t: [{"ticker": t, "side": "BUY"}]  # noqa: E731
    assert engine.violations(buy("MSFT"), "scalp") == [] and engine.violations(buy("NVDA"), "scalp")
    assert engine.violations(buy("NVDA"), "long")          # 옛 모드 이름도 단일 규칙
    assert engine.violations([{"ticker": "NVDA", "side": "SELL"}], "scalp") == []
    monkeypatch.setattr(engine.modes, "get_pod", lambda *a: "macro")
    assert engine.violations(buy("NVDA")) == []


def test_engines_do_not_look_ahead():
    d = frame()
    full, _, _ = engine_swing.signals(d)
    cut, _, _ = engine_swing.signals(d.iloc[:350])
    assert all((full[k].iloc[:350] == cut[k]).all() for k in full)
    close = pd.DataFrame({s: frame(seed=i)["close"] for i, s in enumerate("ABCDEFGHIJ")})
    bench = frame(seed=99)["close"]
    for k in engine_long.STRATEGIES:
        assert engine_long.pick(k, close, bench, 300) == engine_long.pick(k, close.iloc[:301], bench.iloc[:301], 300)
    assert engine_long.pick("momentum", close, bench, 100) == []


def test_long_strategy_passes_only_when_better_in_both_halves():
    m = lambda s, d: {"cagr": 0.1, "sharpe": s, "mdd": d}  # noqa: E731
    table = {k: {"앞": m(1.0, 0.3), "뒤": m(1.0, 0.3)} for k in engine_long.STRATEGIES}
    table["equal"] = {"앞": m(1.0, 0.3), "뒤": m(1.0, 0.3)}
    table["lowvol"] = {"앞": m(1.2, 0.2), "뒤": m(1.1, 0.25)}
    table["high52"] = {"앞": m(0.5, 0.2), "뒤": m(2.0, 0.1)}
    assert engine_long.passed(table) == ["lowvol"]


def test_site_summary_of_engines(tmp_path):
    import json
    import insights
    (tmp_path / "engine_long.md").write_text("[장기 엔진] x\n")
    (tmp_path / "backtest_long.json").write_text(json.dumps({"passed": [], "table": {"equal": {"전체": {"cagr": 0.29, "mdd": 0.32, "sharpe": 1.2}}}}))
    d = insights.engine_summary(tmp_path)
    assert d["reports"] and d["long"][0]["cagr"] == 0.29 and d["passed"] == []
