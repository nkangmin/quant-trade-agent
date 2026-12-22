import pytest

import gemini_client as gc


class ReadTimeout(Exception):
    pass


class Resp:
    def __init__(self, code=200):
        self.status_code = code

    def json(self):
        return {"candidates": [{"content": {"parts": [{"text": "ok"}]}}]}


@pytest.fixture(autouse=True)
def _key(monkeypatch):
    monkeypatch.setattr(gc, "api_key", lambda: "k")
    monkeypatch.delenv("GEMINI_THINKING_BUDGET", raising=False)
    monkeypatch.delenv("GEMINI_THINKING_LEVEL", raising=False)


def _http(results, seen):
    def post(url, json, headers, timeout):
        seen.append((dict(json["generationConfig"]), timeout))
        r = results.pop(0)
        if isinstance(r, Exception):
            raise r
        return r
    return post


@pytest.mark.parametrize("tier,budget,read", [("flash", 1024, 120), ("pro", 4096, 300)])
def test_default_thinking_and_timeout(tier, budget, read):
    seen = []
    assert gc.generate("p", tier=tier, http=_http([Resp()], seen)) == "ok"
    assert seen[0][0]["thinkingConfig"] == {"thinkingBudget": budget}
    assert seen[0][1] == (15, read)


def test_env_overrides(monkeypatch):
    monkeypatch.setenv("GEMINI_THINKING_LEVEL", "low")
    assert gc.thinking_config("pro") == {"thinkingLevel": "low"}
    monkeypatch.setenv("GEMINI_THINKING_BUDGET", "0")
    assert gc.thinking_config("pro") == {"thinkingBudget": 0}


def test_http_400_retries_once_without_thinking():
    seen = []
    assert gc.generate("p", http=_http([Resp(400), Resp()], seen)) == "ok"
    assert len(seen) == 2 and "thinkingConfig" not in seen[1][0]
    seen = []
    with pytest.raises(gc.GeminiError):
        gc.generate("p", http=_http([Resp(400), Resp(400)], seen))
    assert len(seen) == 2


def test_read_timeout_retries_once():
    seen = []
    assert gc.generate("p", http=_http([ReadTimeout(), Resp()], seen)) == "ok"
    seen = []
    with pytest.raises(gc.GeminiError) as e:
        gc.generate("p", http=_http([ReadTimeout(), ReadTimeout()], seen))
    assert e.value.kind == "timeout" and len(seen) == 2


def test_503_retries_once(monkeypatch):
    monkeypatch.setattr(gc.time, "sleep", lambda s: None)
    seen = []
    assert gc.generate("p", http=_http([Resp(503), Resp()], seen)) == "ok" and len(seen) == 2
    seen = []
    with pytest.raises(gc.GeminiError):
        gc.generate("p", http=_http([Resp(503), Resp(503)], seen))
    assert len(seen) == 2


@pytest.mark.parametrize("first", [ReadTimeout(), Resp(503), Resp(400)])
def test_retry_false_makes_exactly_one_call(first):
    seen = []
    with pytest.raises(gc.GeminiError):
        gc.generate("p", http=_http([first, Resp()], seen), retry=False)
    assert len(seen) == 1
