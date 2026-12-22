import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import antigravity_team as ag  # noqa: E402
import codex_team as cx  # noqa: E402
import handover  # noqa: E402

NOW = 100_000


@pytest.fixture
def box(tmp_path, monkeypatch):
    for module in (cx, ag, handover):
        monkeypatch.setattr(module, "DATA", tmp_path)
    monkeypatch.setattr(cx, "SANDBOX", tmp_path / "cx")
    monkeypatch.setattr(ag, "SANDBOX", tmp_path / "agy")
    monkeypatch.setattr(ag, "OUT_DIR", tmp_path / "ag")
    monkeypatch.setattr(ag, "symbols", lambda limit=10: ["NVDA"])
    monkeypatch.setattr(ag, "window", lambda cutoff: (0, 4_000_000_000))
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "secret")
    (tmp_path / "news_raw.json").write_text(json.dumps({"items": [{"title": "Nvidia pauses shipments", "ts": 2},
                                                                    {"title": "Apple beats estimates", "ts": 1}]}))
    return tmp_path


def test_codex_clerks_have_search_only_and_drop_front_page_links(box):
    calls = []
    row = {"symbol": "NVDA", "title": "Nvidia files a notice with the SEC", "source": "SEC", "published": "2026-11-01T00:00:00Z",
           "url": "https://www.reuters.com/"}

    def run(cmd, **kw):
        calls.append((cmd, kw))
        Path(cmd[cmd.index("-o") + 1]).write_text(json.dumps([row]), encoding="utf-8")
        return type("R", (), {"stdout": "", "stderr": ""})()
    out = cx.clerks(runner=run, exe="/x/codex", now=NOW)
    assert out["ok"] and len(calls) == 1 and not out["quota"]      # 기본 지시에서는 일정만
    cmd, kw = calls[0]
    assert 'web_search="live"' in cmd and cmd[cmd.index("--sandbox") + 1] == "read-only"
    assert all(cmd[cmd.index(f) - 1] == "--disable" for f in ("shell_tool", "unified_exec", "plugins", "computer_use"))
    assert "TELEGRAM_BOT_TOKEN" not in kw["env"] and "portfolio" not in cmd[-1]
    kept = json.loads((box / "ag" / "items.json").read_text())["items"]
    assert kept[0]["url"] == "" and kept[0]["src"].startswith("CX:")          # 첫 화면 주소는 원문 링크가 아니다
    assert "3시간" in cx.clerks(runner=run, exe="/x/codex", now=NOW + 10)["reason"]


def test_site_shows_translation_next_to_original(box, monkeypatch):
    import dashboard
    monkeypatch.setattr(dashboard, "DATA", box)
    (box / "news_ko.json").write_text(json.dumps({"titles": {"Apple beats estimates": "애플, 예상치 상회"}}))
    titles = [r["title"] for r in dashboard.build_news()["market"]]
    assert "애플, 예상치 상회 (원문: Apple beats estimates)" in titles and "Nvidia pauses shipments" in titles
