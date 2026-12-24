import json
from datetime import datetime, timezone

import telemetry

NOW = datetime(2026, 12, 23, tzinfo=timezone.utc)


def _chart(d, t0):
    m5 = [[t0 + i * 300, 1, 1, 1, 100 + (i % 7), 1000 + i] for i in range(120)]
    (d / "charts").mkdir(exist_ok=True)
    (d / "charts" / "AAA.json").write_text(json.dumps({"m5": m5, "daily": [[t0, 1, 1, 1, 100, 1000]]}))


def test_estimate_is_tagged_and_measured_wins(tmp_path):
    _chart(tmp_path, NOW.timestamp() - 86400)
    s = telemetry.microstructure_summary(tmp_path, NOW)
    assert s["avg_vpin_source"] == "estimate_bvc_m5" and 0 < s["avg_vpin"] <= 1
    assert s["avg_vpin"] == s["vpin_estimates"]["AAA"]["vpin"] and s["symbols"] == {}
    (tmp_path / "microstructure").mkdir()
    (tmp_path / "microstructure" / "AAA.json").write_text(json.dumps({"vpin": 0.3}))
    s = telemetry.microstructure_summary(tmp_path, NOW)
    assert s["avg_vpin_n"] == 1
    assert (s["avg_vpin"], s["avg_vpin_source"], s["vpin_estimates"]) == (0.3, "measured_trades", {})


def test_no_fabrication_when_missing_or_stale(tmp_path):
    assert telemetry.microstructure_summary(tmp_path, NOW)["avg_vpin"] is None
    _chart(tmp_path, NOW.timestamp() - 30 * 86400)
    s = telemetry.microstructure_summary(tmp_path, NOW)
    assert s["avg_vpin"] is None and s["avg_vpin_source"] is None
