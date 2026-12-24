import numpy as np
import pandas as pd

from scripts import credit_lead_report as r


def test_frame_timing_and_causal_controls():
    idx = pd.bdate_range("2020-01-01", periods=80)
    g = np.random.default_rng(0)
    a = pd.Series(100 * np.exp(np.cumsum(g.normal(0, 0.01, 80))), idx)
    f = r.frame(a, a)
    i = idx.get_loc(f.index[0])
    assert np.isclose(f["y"].iloc[0], a.iloc[i + 6] / a.iloc[i + 1] - 1)
    cols = ["d", "r1", "r5", "r21", "vol"]
    pd.testing.assert_frame_equal(r.frame(a[:60], a[:60])[cols], f.loc[:idx[53], cols])


def test_small_sample_blocks_pass(tmp_path, monkeypatch, capsys):
    (tmp_path / "docs" / "quant_research").mkdir(parents=True)
    idx = pd.bdate_range("2020-01-01", periods=80)
    monkeypatch.setattr(r, "ROOT", tmp_path)
    monkeypatch.setattr(r.pd, "read_csv", lambda *a, **k: pd.DataFrame({"close": np.arange(1.0, 81.0)}, idx))
    for small in (True, False):
        stats = iter([{"theta": 1.0, "se": 0.1, "p_two_sided": 0.01, "n": 1, "small_sample": small},
                      {"theta": 0.0, "se": 0.1, "p_two_sided": 0.9, "n": 1, "small_sample": small}])
        monkeypatch.setattr(r, "estimate", lambda df: next(stats))
        r.main()
        assert f'"pass": {str(not small).lower()}' in capsys.readouterr().out
