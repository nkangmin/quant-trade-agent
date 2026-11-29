import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import publish  # noqa: E402


def test_secrets_and_private_files_are_caught():
    token = "123456789:" + "A" * 35
    assert publish.findings("scripts/a.py", f"BOT = '{token}'") == [("scripts/a.py", "텔레그램 봇 토큰")]
    assert publish.findings("data/state.json", "{}") and publish.findings(".env", "") and publish.findings("x/token_cache.json", "")
    assert publish.findings("a.md", "me@" + "gmail.com") and publish.findings("a.md", "host.tailab12.ts" + ".net")


def test_examples_and_empty_settings_pass():
    assert publish.findings(".env.example", "TELEGRAM_BOT_TOKEN=\nTOSS_CLIENT_SECRET=\nPAPER_TRADING=True\n") == []
    assert publish.findings("tests/t.py", "mymac.tail1234.ts" + ".net") == []
