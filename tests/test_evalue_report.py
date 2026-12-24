from evalue_report import report


def _rows(x, n):
    return [{"h0014": {"net": x}, "tbill": 0.0}] * n


def test_empty_and_direction():
    assert report([])["e_value"] == 1.0
    assert report(_rows(-0.01, 100))["rejects_h0"] is False
    assert report(_rows(0.05, 300))["rejects_h0"] is True


def test_loss_beyond_bound_reports_instead_of_crashing():
    import evalue_report
    out = evalue_report.report([{"h0014": {"net": -0.25}, "tbill": 0.0}])
    assert out["e_value"] is None and not out["rejects_h0"] and out["error"]
