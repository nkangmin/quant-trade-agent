"""레드팀 거부는 응답의 다른 부분이 깨져도 사라지지 않는다."""
import cognitive_round as cr


def _route(text):
    return lambda *a, **k: {"ok": True, "text": text, "family": "claude", "tier": "opus"}


def test_veto_survives_broken_fields():
    for text in ('{"veto": true, "penalties": {"regime_fragility": 50}}', '{"veto":"true"}', '{"veto_request": true, oops'):
        assert cr._red_team("NVDA", "", None, _route(text)) == (None, "veto_unparsed"), text


def test_no_veto_stays_parse_error():
    red, why = cr._red_team("NVDA", "", None, _route('{"veto": false}'))
    assert red is None and why.startswith("parse:")
