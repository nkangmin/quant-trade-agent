"""공용 상수/유틸: 경로, 유니버스, JSON 저장소, 환경변수, 교훈 메모리."""
from __future__ import annotations

import contextlib
import csv
import functools
import json
import math
import os
import uuid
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


# 확장 유동성 후보 (NYSE·S&P500 대형주와 ETF). UNIVERSE(장기 고정 목록)는 바꾸지 않고 선별기 후보로만 쓴다.
# 표기는 Yahoo 형식(BRK-B). 다른 곳(nasdaqtrader·S&P500 목록)은 BRK.B 이므로 비교할 때 yahoo_symbol() 을 거친다.
BLUE_CHIPS = ["BRK-B", "JPM", "V", "MA", "UNH", "LLY", "XOM", "CVX", "WMT", "HD", "JNJ", "PG", "CAT", "GE", "GS",
              "MS", "BAC", "ORCL", "CRM", "NOW", "UBER", "SPOT", "ANET", "PLTR", "TSM", "NVO"]
BROAD_ETFS = ["SPY", "QQQ", "IWM"]
SECTOR_ETFS = ["XLB", "XLC", "XLE", "XLF", "XLI", "XLK", "XLP", "XLRE", "XLU", "XLV", "XLY"]
LIQUID_UNIVERSE = list(dict.fromkeys(UNIVERSE + BLUE_CHIPS + BROAD_ETFS + SECTOR_ETFS))

# market_data/symbols.csv 가 아직 없을 때 쓰는 상장 거래소. 이전 상장이 있을 수 있으므로 symbols.csv 가 우선한다.
EXCHANGES = {
    **{s: "NYSE" for s in BLUE_CHIPS if s not in ("WMT", "PLTR")},
    **{s: "NASDAQ" for s in ATTACK + ["QQQ", "TLT", "WMT", "PLTR"]},
    **{s: "ARCA" for s in ["SPY", "IWM", "GLD", "SGOV"] + SECTOR_ETFS},
}


def yahoo_symbol(symbol: str) -> str:
    """종류주 표기를 Yahoo 형식으로 맞춘다 (BRK.B → BRK-B)."""
    return str(symbol).strip().upper().replace(".", "-")


@functools.lru_cache(maxsize=4)
def _exchange_table(path: str, mtime_ns: int) -> dict:
    with open(path, "r", encoding="utf-8", newline="") as f:
        return {yahoo_symbol(r["symbol"]): r["exchange"] for r in csv.DictReader(f) if r.get("symbol") and r.get("exchange")}


def exchange_of(symbol: str, path: Path | None = None) -> str | None:
    """상장 거래소(NASDAQ·NYSE·AMEX·ARCA·BATS). 모르면 None."""
    p = path or ROOT / "market_data" / "symbols.csv"
    key = yahoo_symbol(symbol)
    try:
        table = _exchange_table(str(p), p.stat().st_mtime_ns)
    except (OSError, UnicodeDecodeError, csv.Error):
        table = {}
    return table.get(key) or EXCHANGES.get(key)


REGIME_CAPS = {"BULL_TREND": 0.80,"OVERHEATED": 0.50, "SIDEWAYS": 0.60, "BEAR_CRASH": 0.20}
MAX_SINGLE_WEIGHT = 0.20
MDD_BUY_BLOCK = 0.15
DEFAULT_CAPITAL = 10_000.0


def solo_claude() -> bool:
    """SOLO_CLAUDE(기본 켜짐): 런타임은 Claude 만 쓰고 외부 AI(Gemini·agy·codex)는 부르지 않는다. 끄려면 SOLO_CLAUDE=0."""
    return os.environ.get("SOLO_CLAUDE", "1").strip().lower() not in ("0", "false", "no", "off")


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
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{uuid.uuid4().hex}.tmp")   # 동시에 써도 겹치지 않는 이름
    try:
        with open(tmp, "x", encoding="utf-8") as f:
            json.dump(obj, f, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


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


class LedgerCorrupt(RuntimeError):
    """장부 파일이 있는데 읽을 수 없거나 값이 깨졌다. 빈 장부로 바꾸지 않고 멈춘다."""


def _check_ledger(st, path) -> None:
    """금액·수량이 유한한 숫자인지 확인한다. 아니면 LedgerCorrupt."""
    try:
        nums = [st["cash_usd"]]
        nums += [st[k] for k in ("initial_capital", "peak_equity", "prev_equity") if st.get(k) is not None]
        nums += list((st.get("last_prices") or {}).values())
        for p in (st.get("positions") or {}).values():
            nums += [p["qty"], p["avg_price"]]
        for f in st.get("futures") or []:
            nums += [f["qty"], f["entry"]]
        if not all(math.isfinite(float(n)) for n in nums):
            raise ValueError("NaN/Inf")
    except (KeyError, TypeError, ValueError, AttributeError) as e:
        raise LedgerCorrupt(f"장부 손상: {path} ({type(e).__name__}: {e}). 백업에서 복구하기 전에는 주문하지 않습니다.") from e


def load_state(path: Path | None = None) -> dict:
    path = path or state_file()
    try:
        with open(path, "r", encoding="utf-8") as f:
            st = json.load(f)
    except FileNotFoundError:
        st = default_state()
    except ValueError as e:
        raise LedgerCorrupt(f"장부 손상: {path} ({e}). 백업에서 복구하기 전에는 주문하지 않습니다.") from e
    _check_ledger(st, path)
    for k, v in default_state().items():
        st.setdefault(k, v)
    return st


def save_state(state: dict, path: Path | None = None) -> None:
    _check_ledger(state, path or state_file())     # 깨진 값은 저장하지 않는다(직전 장부 유지)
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
