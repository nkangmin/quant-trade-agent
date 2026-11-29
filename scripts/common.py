"""공용 상수/유틸: 경로, 유니버스, JSON 저장소, 환경변수, 교훈 메모리."""
from __future__ import annotations

import contextlib
import json
import os
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"

ATTACK = ["NVDA", "AAPL", "MSFT", "META", "AMZN", "AVGO", "TSLA", "GOOGL"]
DEFENSE = ["QQQ", "SGOV", "TLT", "GLD"]
UNIVERSE = ATTACK + DEFENSE
# 국면별 상한이 적용되는 "주식 비중" 대상 = 개별주 8 + QQQ
RISK_ASSETS = ATTACK + ["QQQ"]
SAFE_ASSETS = ["SGOV", "TLT", "GLD"]

NAMES = {
    "NVDA": "NVIDIA", "AAPL": "Apple", "MSFT": "Microsoft", "META": "Meta Platforms",
    "AMZN": "Amazon", "AVGO": "Broadcom", "TSLA": "Tesla", "GOOGL": "Alphabet",
    "QQQ": "Invesco QQQ", "SGOV": "iShares 0-3M Treasury", "TLT": "iShares 20+Y Treasury",
    "GLD": "SPDR Gold",
}

REGIME_CAPS = {"BULL_TREND": 0.80, "OVERHEATED": 0.50, "SIDEWAYS": 0.60, "BEAR_CRASH": 0.20}
MAX_SINGLE_WEIGHT = 0.20
MDD_BUY_BLOCK = 0.15
DEFAULT_CAPITAL = 10_000.0


def load_env() -> None:
    try:
        from dotenv import load_dotenv
        load_dotenv(ROOT / ".env")
    except Exception:
        pass


def is_paper() -> bool:
    """PAPER_TRADING 이 명시적으로 false 계열일 때만 실전. 기본값은 모의."""
    return os.getenv("PAPER_TRADING", "True").strip().lower() not in ("false", "0", "no")


@contextlib.contextmanager
def ledger_lock():
    """장부를 읽고 고쳐 쓰는 동안 다른 프로세스(세션 감시, 주문 집행)가 끼어들지 못하게 한다."""
    DATA.mkdir(parents=True, exist_ok=True)
    with open(DATA / ".ledger.lock", "w") as f:
        try:
            import fcntl
            fcntl.flock(f, fcntl.LOCK_EX)
        except ImportError:       # Windows
            pass
        yield


def load_json(path: Path, default):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return default


def save_json(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)


def default_state(capital: float = DEFAULT_CAPITAL) -> dict:
    return {
        "cash_usd": capital, "initial_capital": capital, "positions": {},
        "last_prices": {}, "peak_equity": capital, "prev_equity": capital,
        "qqq_baseline": None, "emergency_halt": False,
        "trades_today": [], "history": [],
        "live_initialized": False, "live_orders_today": 0,
    }


def state_file() -> Path:
    """모의투자와 실전 장부를 분리한다 (모의 포지션이 실계좌 기준에 섞이지 않게)."""
    return DATA / ("portfolio_state.json" if is_paper() else "portfolio_state_live.json")


def load_state(path: Path | None = None) -> dict:
    path = path or state_file()
    st = load_json(path, None)
    if not st:
        st = default_state()
    for k, v in default_state().items():
        st.setdefault(k, v)
    return st


def save_state(state: dict, path: Path | None = None) -> None:
    save_json(path or state_file(), state)


def equity(state: dict, prices: dict | None = None) -> float:
    prices = {**state.get("last_prices", {}), **(prices or {})}
    total = float(state["cash_usd"])
    for t, p in state["positions"].items():
        px = float(prices.get(t, p["avg_price"]))
        total += p["qty"] * px
    return total


def add_lesson(text: str, outcome: str = "SUCCESS", path: Path | None = None, keep: int = 20) -> list:
    path = path or DATA / "lessons_learned.json"
    items = load_json(path, [])
    items.append({"date": datetime.now().strftime("%Y-%m-%d"), "outcome": outcome.upper(), "lesson": text[:200]})
    items = items[-keep:]
    save_json(path, items)
    return items


def to_float(v, default: float = 0.0) -> float:
    """토스 API 는 숫자를 문자열로 준다. 안전 변환."""
    if v is None or v == "":
        return default
    try:
        return float(str(v).replace(",", ""))
    except ValueError:
        return default
