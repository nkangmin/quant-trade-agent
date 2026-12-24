import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
from web_api import v14_panels


def test_h0039_shows_evalue_only_when_present():
    s = {"ic": -0.01, "t": -0.8, "p": 0.8, "months": 96, "pass": False}
    d = {"names": 3, "signals": {"a": {**s, "e_last": 0.832, "e_max": 1.0}, "b": s}}
    stats, passed, _ = v14_panels._h0039(d)
    assert stats[0].endswith("96개월, e 0.832·최대 1.000)")
    assert stats[1].endswith("96개월)")
    assert passed is False
