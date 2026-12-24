"""Quant Trade Agent v2: 관리자 2명만 들어가는 폐쇄형 관측 대시보드.

실행 서버는 FastAPI+Uvicorn+SSE(scripts/web_api/). 이 파일은 화면 자료를 만드는 build_* 와 실행 진입점이고,
make_server() 는 표준 라이브러리만 쓰는 이전 서버(호환용)다.

실행:  python scripts/dashboard.py            (http://127.0.0.1:8501, 외부 공개는 Tailscale/Cloudflare 가 이 포트를 전달)
       python scripts/dashboard.py --open     (브라우저 자동 열기)

안전 원칙
- 주문·매매·설정 변경 기능이 없다. 쓰기는 로그인/로그아웃/차트 종목 선택(focus) 3가지뿐이다.
- 127.0.0.1 에만 바인딩한다. Host 헤더는 로컬 + 허용 도메인(환경변수 DASHBOARD_HOSTS 또는 data/dashboard_hosts.txt)만 허용한다 (DNS 리바인딩 방어).
- 모든 데이터 API 는 로그인 세션이 필요하다. 관리자 계정이 없으면 데이터를 내주지 않는다.
- 토스 키·토큰·비밀 설정 파일은 이 프로세스가 읽지 않는다. 읽는 것은 data/ 의 화이트리스트 파일뿐이다.
- 에이전트·뉴스 문장은 화면에서 textContent 로만 그린다 (HTML 주입 방지).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import time
import threading
import webbrowser
from datetime import date, datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common  # noqa: E402
import dashboard_auth  # noqa: E402
import insights  # noqa: E402
import scheduler  # noqa: E402
import mode_playbook  # noqa: E402
import risk_policy  # noqa: E402
import engine  # noqa: E402
import cognitive_nodes  # noqa: E402
import run_state  # noqa: E402
import modes  # noqa: E402
import trade_journal  # noqa: E402
import org_chart  # noqa: E402
import agent_eval  # noqa: E402
import antigravity_team  # noqa: E402
import belief_fusion  # noqa: E402
import gemini_client  # noqa: E402
import handover  # noqa: E402
import llm_router  # noqa: E402
import usage  # noqa: E402
import research_view  # noqa: E402
import usage_board  # noqa: E402
import web_control  # noqa: E402
import home_view  # noqa: E402

ROOT = common.ROOT
DATA = common.DATA
WEB = ROOT / "dashboard"
DEFAULT_PORT = 8501
MAX_FILE_BYTES = 2_000_000

DATA_FILES = {
    "state_paper": "portfolio_state.json",
    "state_live": "portfolio_state_live.json",
    "market": "market_meta.json",
    "proposal": "proposal.json",
    "executions": "executions.json",
    "lessons": "lessons_learned.json",
    "debate": "debate_log.json",
}
STATIC_FILES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/index.html": ("index.html", "text/html; charset=utf-8"),
    "/style.css": ("style.css", "text/css; charset=utf-8"),
    "/app.js": ("app.js", "application/javascript; charset=utf-8"),
    "/avatars.js": ("avatars.js", "application/javascript; charset=utf-8"),
    "/trading.js": ("trading.js", "application/javascript; charset=utf-8"),
    "/manifest.json": ("manifest.json", "application/manifest+json; charset=utf-8"),
    "/icon.svg": ("icon.svg", "image/svg+xml"),
    "/vendor/lightweight-charts.js": ("vendor/lightweight-charts.standalone.production.js", "application/javascript; charset=utf-8"),
}
STATIC_FILES.update({f"/css/{n}.css": (f"css/{n}.css", "text/css; charset=utf-8") for n in ("tokens", "layout", "components", "home")})
STATIC_FILES.update({f"/{p}.js": (f"{p}.js", "application/javascript; charset=utf-8") for p in
                     [f"js/{n}" for n in ("api", "store", "ui", "chart")]
                     + [f"js/views/{n}" for n in ("home", "desk", "market", "mesh", "research", "control")]})
STATIC_FILES["/apple-touch-icon.png"] = ("apple-touch-icon.png", "image/png")
SYMBOL_RE = re.compile(r"^[A-Z][A-Z0-9.\-]{0,5}$")

# ---------------------------------------------------------------- 에이전트 명부
# persona/quote 는 화면용 "성격 설정"이다. 실제 판단 규칙은 .claude/agents/*.md 가 정한다.
AGENTS = [
    {"id": "00", "name": "펀드 총괄", "role": "최고 조율자 (CIO)", "team": "chief", "model": "opus", "mode": "TRADE",
     "persona": "팀에 일을 나누고 의견을 하나로 모은다", "quote": "한도 안에서, 한 팀으로 움직입니다."},
    {"id": "01", "name": "장부탐정", "role": "펀더멘털 애널리스트", "team": "analysis", "model": "haiku", "mode": "TRADE",
     "persona": "숫자 뒤에 숨은 이야기를 파헤친다", "quote": "이익은 거짓말을 못 해요."},
    {"id": "02", "name": "차트서퍼", "role": "기술적 분석가", "team": "analysis", "model": "haiku", "mode": "TRADE",
     "persona": "추세의 파도만 탄다", "quote": "추세는 친구, 역추세는 수업료."},
    {"id": "03", "name": "시장캐스터", "role": "매크로 분석가", "team": "analysis", "model": "haiku", "mode": "TRADE",
     "persona": "금리와 변동성으로 날씨를 예보한다", "quote": "오늘 시장 날씨부터 볼게요."},
    {"id": "04", "name": "여론수집가", "role": "센티먼트 분석가", "team": "analysis", "model": "haiku", "mode": "TRADE",
     "persona": "헤드라인의 온도를 잰다", "quote": "분위기가 가격보다 먼저 움직여요."},
    {"id": "05", "name": "황소", "role": "강세론자", "team": "debate", "model": "sonnet", "mode": "TRADE",
     "persona": "기회를 가장 강하게 주장한다", "quote": "기회는 기다려 주지 않아요."},
    {"id": "06", "name": "곰", "role": "약세론자", "team": "debate", "model": "sonnet", "mode": "TRADE",
     "persona": "최악의 시나리오부터 계산한다", "quote": "먼저 얼마나 잃을지부터 말해 봐요."},
    {"id": "07", "name": "가치 현자", "role": "가치투자 페르소나", "team": "debate", "model": "haiku", "mode": "TRADE",
     "persona": "안전마진 없이는 사지 않는다", "quote": "싸게 사서 오래 쥡니다."},
    {"id": "08", "name": "사이클 항해사", "role": "매크로 페르소나", "team": "debate", "model": "haiku", "mode": "TRADE",
     "persona": "거시 사이클과 자산배분을 본다", "quote": "큰 파도를 읽는 쪽이 이깁니다."},
    {"id": "09", "name": "성장 탐험가", "role": "성장투자 페르소나", "team": "debate", "model": "haiku", "mode": "TRADE",
     "persona": "오래 크는 회사를 찾는다", "quote": "좋은 회사는 오래 큽니다."},
    {"id": "10", "name": "역발상 괴짜", "role": "역발상 페르소나", "team": "debate", "model": "haiku", "mode": "TRADE",
     "persona": "군중이 웃을 때 의심한다", "quote": "다들 같은 방향이면 불안해요."},
    {"id": "11", "name": "설계자", "role": "포트폴리오 얼로케이터", "team": "decide", "model": "opus", "mode": "TRADE",
     "persona": "모든 의견을 비중 한 줄로 바꾼다", "quote": "비중이 곧 전략입니다."},
    {"id": "12", "name": "방어 건축가", "role": "헤지 스트래티지스트", "team": "decide", "model": "sonnet", "mode": "TRADE",
     "persona": "맑을 때 지붕을 고친다", "quote": "방어는 미리 지어 두는 거예요."},
    {"id": "13", "name": "과거 탐문가", "role": "백테스트 엔지니어", "team": "dev", "model": "haiku", "mode": "DEV",
     "persona": "과거에게 물어보고 결과를 적는다", "quote": "과거에게 물어봅시다."},
    {"id": "14", "name": "의심 많은 비평가", "role": "과최적화 비평가", "team": "dev", "model": "haiku", "mode": "DEV",
     "persona": "좋은 성적표부터 의심한다", "quote": "그거, 우연 아니에요?"},
    {"id": "15", "name": "초록불 집착러", "role": "TDD 코드 리뷰어", "team": "dev", "model": "sonnet", "mode": "DEV",
     "persona": "테스트가 통과해야 잠을 잔다", "quote": "초록불 전에는 못 보냅니다."},
    {"id": "16", "name": "열쇠지기", "role": "보안 감사관", "team": "dev", "model": "sonnet", "mode": "DEV",
     "persona": "열쇠는 금고에만 둔다", "quote": ".env는 누구도 못 봅니다."},
    {"id": "17", "name": "토큰 절약가", "role": "하네스 옵티마이저", "team": "dev", "model": "haiku", "mode": "DEV",
     "persona": "한 글자도 아낀다", "quote": "같은 말은 두 번 안 해요."},
    {"id": "18", "name": "거부권자", "role": "리스크 가디언", "team": "decide", "model": "opus", "mode": "TRADE",
     "persona": "한도를 넘으면 단호하게 막는다", "quote": "한도 안에서만 통과시킵니다."},
    {"id": "19", "name": "집행 트레이더", "role": "토스증권 집행 트레이더", "team": "decide", "model": "sonnet", "mode": "TRADE",
     "persona": "승인된 주문만 정확히 낸다", "quote": "승인된 것만 칩니다."},
    {"id": "20", "name": "PM 리포터", "role": "텔레그램 리포터", "team": "decide", "model": "haiku", "mode": "TRADE",
     "persona": "하루를 한 장으로 정리한다", "quote": "오늘 하루, 한 장으로 드릴게요."},
]
AGENT_BY_ID = {a["id"]: a for a in AGENTS}

PIPELINE = ["01", "02", "03", "04", "05", "06", "07", "08", "09", "10", "12", "11", "18", "19", "20"]
DEV_ORDER = ["13", "14", "15", "16", "17"]
DEV_KEYS = {
    "13_backtest_engineer": "13", "14_overfitting_critic": "14", "15_tdd_code_reviewer": "15",
    "16_security_reviewer": "16", "17_harness_optimizer": "17",
}
REGIME_KO = {"BULL_TREND": "상승 추세", "OVERHEATED": "과열", "SIDEWAYS": "횡보", "BEAR_CRASH": "하락 충격"}
VOTE_KO = {"BUY": "매수", "HOLD": "보유", "SELL": "매도"}
SIDE_KO = {"BUY": "매수", "SELL": "매도"}


# ---------------------------------------------------------------- 파일 읽기
def read_json(key: str):
    path = DATA / DATA_FILES[key]
    if key == "state_paper" and (DATA / "replay_active.json").exists() and (DATA / "sim_state.json").exists():
        path = DATA / "sim_state.json"             # 과거 재현은 별도 장부
    try:
        if path.stat().st_size > MAX_FILE_BYTES:
            return None
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, json.JSONDecodeError):
        return None


def data_version() -> str:
    """파일 mtime/size 로 만든 짧은 해시. 바뀐 게 없으면 클라이언트가 304 를 받는다."""
    h = hashlib.sha1()
    for name in DATA_FILES.values():
        try:
            s = (DATA / name).stat()
            h.update(f"{name}:{s.st_mtime_ns}:{s.st_size};".encode())
        except OSError:
            h.update(f"{name}:-;".encode())
    return h.hexdigest()[:16]


# ---------------------------------------------------------------- 숫자 헬퍼
def num(v, default=0.0) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def clip(text, n=260) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= n else text[: n - 1].rstrip() + "…"


def fmt_pct(x, digits=1, sign=False) -> str:
    return f"{x * 100:+.{digits}f}%" if sign else f"{x * 100:.{digits}f}%"


# ---------------------------------------------------------------- 포트폴리오 요약
def portfolio_summary(state: dict | None, market: dict | None) -> dict | None:
    if not state:
        return None
    last = dict(state.get("last_prices") or {})
    cash = num(state.get("cash_usd"))
    rows, positions_value, risk_value = [], 0.0, 0.0
    for sym, pos in (state.get("positions") or {}).items():
        qty, avg = num(pos.get("qty")), num(pos.get("avg_price"))
        px = num(last.get(sym), avg)
        value = qty * px
        stop = pos.get("stop_loss")
        stop_f = num(stop, 0.0) if stop is not None else 0.0
        rows.append({
            "ticker": sym, "name": common.NAMES.get(sym, sym), "qty": qty, "avg": avg, "last": px,
            "value": value, "pnl": value - qty * avg,
            "pnl_pct": (px / avg - 1) if avg else 0.0,
            "stop": stop_f or None,
            "stop_gap": (px / stop_f - 1) if stop_f else None,
            "risk": sym in common.RISK_ASSETS,
        })
        positions_value += value
        if sym in common.RISK_ASSETS:
            risk_value += value
    equity = cash + positions_value
    for r in rows:
        r["weight"] = r["value"] / equity if equity else 0.0
    rows.sort(key=lambda r: -r["value"])
    prev = num(state.get("prev_equity"), equity)
    initial = num(state.get("initial_capital"), equity)
    peak = max(num(state.get("peak_equity"), equity), equity)
    regime = (market or {}).get("regime")
    cap = common.REGIME_CAPS.get(regime) if regime else None
    history = [{"date": h.get("date"), "equity": num(h.get("equity"))} for h in (state.get("history") or [])][-60:]
    return {
        "equity": equity, "cash": cash, "positions_value": positions_value,
        "day_pnl": equity - prev, "day_pct": (equity / prev - 1) if prev else 0.0,
        "total_pnl": equity - initial, "total_pct": (equity / initial - 1) if initial else 0.0,
        "drawdown": (1 - equity / peak) if peak else 0.0,
        "equity_weight": (risk_value / equity) if equity else 0.0, "regime_cap": cap,
        "single_cap": common.MAX_SINGLE_WEIGHT,
        "halted": bool(state.get("emergency_halt")), "live_initialized": bool(state.get("live_initialized")),
        "goal": risk_policy.budget(state),
        "orders_today": int(num(state.get("live_orders_today"))),
        "holdings": rows, "history": history,
    }


# ---------------------------------------------------------------- 대화 생성
def _chips_scores(scores: dict, n=3, ascending=False, signed=False) -> list:
    items = sorted((scores or {}).items(), key=lambda kv: num(kv[1]), reverse=not ascending)[:n]
    out = []
    for t, v in items:
        f = num(v)
        tone = ("up" if f > 0 else "down" if f < 0 else "flat") if signed else "flat"
        out.append({"t": t, "v": (f"{f:+g}" if signed else f"{f:g}"), "tone": tone})
    return out


def _msg(agent, channel, text, **extra) -> dict:
    m = {"agent": agent, "channel": channel, "text": clip(text, 420), "kind": "say", "chips": [], "items": [], "reply_to": None}
    m.update(extra)
    return m


def _rationale_items(rationale) -> list:
    items = []
    for k, v in (rationale or {}).items():
        if isinstance(v, dict):
            v = " / ".join(f"{kk}: {vv}" for kk, vv in v.items())
        items.append(f"{k}  {clip(v, 200)}")
    return items


def _anip_beliefs(d: dict) -> list:
    """V3 ANIP Belief JSON(단일 또는 beliefs/symbols 묶음)에서 벨리프 dict 목록을 뽑는다."""
    if not isinstance(d, dict):
        return []
    if "p_up" in d:
        return [d]
    out = []
    for key in ("beliefs", "fused"):
        v = d.get(key)
        if isinstance(v, list):
            out += [b for b in v if isinstance(b, dict) and "p_up" in b]
        elif isinstance(v, dict) and "p_up" in v:
            out.append(v)
    return out[:6]


def _anip_line(d: dict) -> str:
    parts = []
    for b in _anip_beliefs(d)[:3]:
        s = f"{b.get('symbol') or d.get('symbol') or '-'} 상승확률 {num(b.get('p_up')):.2f}"
        if b.get("expected_return_bps") is not None:
            s += f", 기대 {num(b.get('expected_return_bps')):+.0f}bps"
        if b.get("jsd") is not None:
            s += f", JSD {num(b.get('jsd')):.2f}"
        if b.get("model_family"):
            s += f" [{clip(b.get('model_family'), 20)}]"
        if b.get("falsification_trigger"):
            s += f" 무효화: {clip(b.get('falsification_trigger'), 80)}"
        parts.append(s)
    return " / ".join(parts)


def _anip_chips(d: dict) -> list:
    return [{"t": str(b.get("symbol") or d.get("symbol") or "-")[:12], "v": f"p{num(b.get('p_up')):.2f}",
             "tone": "up" if num(b.get("p_up")) > 0.55 else "down" if num(b.get("p_up")) < 0.45 else "flat"}
            for b in _anip_beliefs(d)[:4]]


def _trade_message(step: str, d: dict) -> dict | None:
    if not isinstance(d, dict):
        return None
    ch = "trade"
    if step in ("05", "06", "07", "08", "09", "10") and _anip_beliefs(d):
        legacy = {"05": ("bull_case", "top_picks"), "06": ("bear_case", "avoid")}.get(step, ("votes",))
        if not any(d.get(k) for k in legacy):
            who = {"05": "낙관 측 의견", "06": "반대 측 의견", "07": "안전마진 기준", "08": "거시 사이클 기준",
                   "09": "성장 지속성 기준", "10": "역발상 기준"}[step]
            extra = {"reply_to": "05"} if step == "06" else {"kind": "vote"} if step in ("07", "08", "09", "10") else {}
            return _msg(step, ch, f"{who}: {_anip_line(d)}", chips=_anip_chips(d), **extra)
    if step == "01":
        return _msg("01", ch, f"펀더멘털 점수 상위 종목입니다. {d.get('reason', '')}", chips=_chips_scores(d.get("scores"), 3))
    if step == "02":
        return _msg("02", ch, f"추세 점수가 높은 종목입니다. {d.get('reason', '')}", chips=_chips_scores(d.get("scores"), 3))
    if step == "03":
        regime = d.get("regime")
        head = f"오늘 국면은 {REGIME_KO.get(regime, regime)}({regime}), 위험 선호 {d.get('risk_appetite', '-')}입니다."
        return _msg("03", ch, f"{head} {d.get('reason', '')}", kind="regime")
    if step == "04":
        sc = d.get("scores") or {}
        chips = _chips_scores(sc, 2, signed=True) + _chips_scores(sc, 2, ascending=True, signed=True)
        seen, uniq = set(), []
        for c in chips:
            if c["t"] not in seen:
                seen.add(c["t"])
                uniq.append(c)
        return _msg("04", ch, f"뉴스 심리가 가장 좋은 종목과 나쁜 종목입니다. {d.get('reason', '')}", chips=uniq)
    if step == "05":
        picks = d.get("top_picks") or []
        text = f"제 추천은 {', '.join(picks) if picks else '없음'}입니다. {d.get('bull_case', '')}"
        if d.get("key_risk_acknowledged"):
            text += f" 위험도 알고 있어요: {d['key_risk_acknowledged']}"
        return _msg("05", ch, text, chips=[{"t": t, "v": "추천", "tone": "up"} for t in picks])
    if step == "06":
        avoid = d.get("avoid") or []
        worst = d.get("worst_case_loss_pct")
        text = f"반대합니다. {d.get('bear_case', '')}"
        if worst is not None:
            text += f" 최악의 경우 {num(worst):g}% 손실을 봅니다."
        return _msg("06", ch, text, reply_to="05", chips=[{"t": t, "v": "회피", "tone": "down"} for t in avoid])
    if step in ("07", "08", "09", "10"):
        votes = d.get("votes") or {}
        counts = {k: sum(1 for v in votes.values() if v == k) for k in ("BUY", "HOLD", "SELL")}
        intro = {"07": "안전마진 기준으로 봤습니다.", "08": "거시 사이클 기준으로 봤습니다.",
                 "09": "성장 지속성 기준으로 봤습니다.", "10": "군중과 반대로 봤습니다."}[step]
        text = f"{intro} 매수 {counts['BUY']}, 보유 {counts['HOLD']}, 매도 {counts['SELL']}."
        if d.get("score") is not None:
            text += f" 점수 {d['score']}."
        chips = [{"t": t, "v": VOTE_KO.get(v, v), "tone": "up" if v == "BUY" else "down" if v == "SELL" else "flat"}
                 for t, v in votes.items() if v != "HOLD"]
        return _msg(step, ch, text, chips=chips, kind="vote")
    if step == "12":
        w = d.get("defense_weights") or {}
        ws = ", ".join(f"{t} {num(v) * 100:g}%" for t, v in w.items())
        text = f"방어 비중안은 {ws}입니다. {d.get('reason', '')}"
        if d.get("hedge_trigger"):
            text += f" 다시 공격으로 바꿀 조건: {d['hedge_trigger']}"
        return _msg("12", ch, text)
    if step == "11":
        tw = d.get("target_weights") or {}
        cash = tw.get("CASH")
        head = "목표 비중을 확정했습니다." + (f" 현금 {num(cash) * 100:.1f}%." if cash is not None else "")
        orders = [{"ticker": o.get("ticker"), "side": o.get("side"), "qty": o.get("qty"), "limit": o.get("limit_price"),
                   "stop": o.get("stop_loss"), "target": o.get("target"), "reason": clip(o.get("reason"), 140)}
                  for o in (d.get("orders") or [])]
        return _msg("11", ch, head, kind="proposal", orders=orders, items=_rationale_items(d.get("rationale")))
    if step == "18":
        ok = str(d.get("verdict", "")).upper() == "APPROVED"
        viol = d.get("violations") or []
        text = ("승인합니다. " if ok else "거부합니다. ") + str(d.get("reason", ""))
        if (d.get("attempt") or 1) > 1:
            text += f" ({d['attempt']}번째 심사)"
        return _msg("18", ch, text, reply_to="11", kind="approved" if ok else "veto", items=[clip(v, 200) for v in viol])
    if step == "19":
        fills = d.get("fills") or []
        mode = "모의투자" if str(d.get("mode", "")).upper() == "PAPER" else "실전"
        text = f"{mode}로 {len(fills)}건을 체결했습니다." if d.get("executed") else "집행하지 않았습니다."
        chips = [{"t": f.get("ticker"), "v": f"{SIDE_KO.get(f.get('side'), f.get('side'))} {num(f.get('qty')):g}주", "tone": "up" if f.get("side") == "BUY" else "down"}
                 for f in fills]
        return _msg("19", ch, text, reply_to="18", chips=chips)
    if step == "20":
        sent = "보냈습니다" if d.get("sent") else "보내지 못했습니다"
        text = f"텔레그램 보고서를 {sent}. 오늘의 교훈: {d.get('lesson', '')}"
        return _msg("20", ch, text, reply_to="19", kind="lesson")
    return None


def _dev_message(agent: str, d: dict) -> dict:
    ch, items = "dev", []
    text = ""
    if agent == "13":
        m = d.get("metrics") or {}
        text = f"CAGR {num(m.get('cagr')) * 100:.1f}%, 최대낙폭 {num(m.get('mdd')) * 100:.1f}%, 샤프 {num(m.get('sharpe')):.2f}. {d.get('reason', '')}"
    elif agent == "14":
        text = f"과최적화 위험은 {d.get('overfit_risk', '-')}입니다. {d.get('reason', '')}"
        items = [clip(x, 200) for x in d.get("issues") or []]
    elif agent == "15":
        text = ("테스트가 모두 통과했습니다. " if d.get("tests_passed") else "실패한 테스트가 있습니다. ") + str(d.get("reason", ""))
        items = [clip(x, 200) for x in d.get("findings") or []]
    elif agent == "16":
        text = f"보안 등급은 {d.get('severity', '-')}입니다. {d.get('reason', '')}"
        items = [clip(x, 200) for x in d.get("findings") or []]
    else:
        text = str(d.get("reason") or d.get("summary") or "개선안을 제안했습니다.")
        if d.get("est_token_saving_pct") is not None:
            text = f"토큰을 약 {num(d['est_token_saving_pct']):g}% 아낄 수 있는 개선안을 냈습니다."
        for k, v in d.items():
            if isinstance(v, list) and k not in ("agent",):
                items += [clip(x if isinstance(x, str) else json.dumps(x, ensure_ascii=False), 200) for x in v]
    reply = {"14": "13", "15": "14"}.get(agent)
    return _msg(agent, ch, text, items=items, reply_to=reply)


def build_chat(debate: dict | None, market: dict | None) -> tuple[list, dict]:
    """debate_log.json 을 대화 메시지로 바꾼다. 반환: (messages, cycle 정보)"""
    debate = debate or {}
    trade = debate.get("trade_mode") or {}
    dev = debate.get("dev_mode") or {}
    steps = trade.get("steps") or {}
    msgs: list = []

    if trade:
        regime = (market or {}).get("regime")
        head = f"{trade.get('date', '')} 사이클을 시작합니다."
        if regime:
            head += f" 국면 {REGIME_KO.get(regime, regime)}, VIX {num((market or {}).get('vix')):.1f}."
        src = trade.get("data_source") or (market or {}).get("data_source")
        if src:
            head += f" 데이터 출처 {src}."
        msgs.append({"agent": "SYSTEM", "channel": "trade", "text": head, "kind": "system", "chips": [], "items": [], "reply_to": None})

    done_trade = []
    times = trade.get("times") or {}
    for step in PIPELINE:
        if step in steps:
            m = _trade_message(step, steps[step])
            if m:
                m["ts"] = times.get(step)
                msgs.append(m)
                done_trade.append(step)

    dev_steps = dev.get("steps") or {}
    done_dev = []
    for key, agent in DEV_KEYS.items():
        if key in dev_steps and isinstance(dev_steps[key], dict):
            msgs.append(_dev_message(agent, dev_steps[key]))
            done_dev.append(agent)
    msgs_sorted = [m for m in msgs if m["channel"] == "trade"] + sorted(
        [m for m in msgs if m["channel"] == "dev"], key=lambda m: DEV_ORDER.index(m["agent"]))
    for i, m in enumerate(msgs_sorted):
        m["id"] = f"{m['channel']}-{i}"

    trade_date = trade.get("date")
    today = date.today().isoformat()
    complete = "20" in done_trade
    next_agent = None
    if trade and not complete:
        for a in PIPELINE:
            if a not in done_trade:
                next_agent = a
                break
    cycle = {
        "date": trade_date, "dev_date": dev.get("date"), "today": today,
        "is_today": trade_date == today, "complete": complete,
        "running": bool(trade) and not complete and trade_date == today,
        "next_agent": next_agent if trade_date == today else None,
        "done": done_trade, "dev_done": done_dev,
        "data_source": trade.get("data_source"),
    }
    run = run_state.view(DATA / "run_state.json")
    if run:                                    # 단일 실행 상태가 있으면 날짜 비교 대신 이것을 따른다
        cycle["run"] = _run_summary(run)
        cycle["running"] = run["alive"]
        cycle["next_agent"] = run["active"][0] if run["active"] else None
        cycle["complete"] = run["status"] == "completed"
        cycle["done"] = [k for k, v in run["agents"].items() if v.get("state") in ("COMPLETED", "VETOED")]
    return msgs_sorted, cycle


def _run_summary(run: dict) -> dict:
    """화면에 보낼 실행 요약. 에이전트는 실제로 기록된 것만 담는다."""
    ag = [{"id": k, "state": v.get("state"), "role": clip(v.get("role"), 40), "since": num(v.get("since"))}
          for k, v in sorted((run.get("agents") or {}).items())]
    return {"run_id": run.get("run_id"), "run_type": run.get("run_type"), "mode": run.get("mode"), "symbol": run.get("symbol"),
            "status": run.get("status"), "stage": clip(run.get("stage"), 80), "last_ok_stage": clip(run.get("last_ok_stage"), 80),
            "started": num(run.get("started")), "updated": num(run.get("updated")), "finished": num(run.get("finished")),
            "market_time": clip(run.get("market_time"), 60), "last_error": run.get("last_error"), "recovery": run.get("recovery"),
            "active": run.get("active"), "counts": run.get("counts"), "agents": ag, "wall": datetime.now().isoformat(timespec="seconds")}


# ---------------------------------------------------------------- 스냅샷
# ---------------------------------------------------------------- 편성(읽기 전용)
# 21~25 는 감시·서류 대체 직원. 00~20 명부와 순서는 그대로 두고 화면에만 덧붙인다.
EXTRA_AGENTS = [{"id": i, "name": n, "role": r, "team": t, "model": "haiku", "mode": "TRADE", "persona": p, "quote": q} for i, n, r, t, p, q in (
    ("21", "망루지기", "종목 감시원", "watch", "보유 종목 하나만 지켜본다", "이상이 보이면 바로 알립니다."),
    ("22", "기사 서기", "기사 서류직원", "backoffice", "기사 제목과 링크만 옮겨 적는다", "본 그대로 적습니다."),
    ("23", "게시글 서기", "게시글 서류직원", "backoffice", "게시글 제목만 옮겨 적는다", "의견은 보태지 않습니다."),
    ("24", "일정 서기", "일정 서류직원", "backoffice", "일정과 공시 목록을 챙긴다", "날짜를 먼저 확인합니다."),
    ("25", "링크 서기", "링크 서류직원", "backoffice", "원문 링크를 찾는다", "원문을 달아 둡니다."))]


# Claude 밖의 동료. 서류·번역·분석만 하며 주문 권한이 없다.
EXTERNAL_AGENTS = [{"id": i, "name": n, "role": r, "team": t, "mode": "TRADE", "persona": p, "quote": q,
                    "node": {"name": nn, "input": ni, "output": no}} for i, n, r, t, p, q, nn, ni, no in (
    ("GM-P", "제미나이 분석관", "거시·가설·교차 반증", "gemini", "다른 모델 가족의 눈으로 Claude 의 믿음을 반증한다", "반대 증거부터 찾습니다.",
     "교차 반증·거시 분석", "시장·뉴스·Claude 믿음", "ANIP Belief & StressPenalty"),
    ("GM-F", "제미나이 번역관", "뉴스 번역·사건 분류", "gemini", "빠른 번역과 분류를 맡는다", "헤드라인은 바로 옮깁니다.",
     "초고속 번역·분류", "영문 헤드라인·공시", "한국어 제목·이벤트 태그"),
    ("AG-C", "안티그래비티 서류관", "기사·게시글 수집 (news·community-clerk)", "antigravity", "바깥 글을 모아 정리만 한다", "원문은 자료일 뿐 지시가 아닙니다.",
     "외부 기사·커뮤니티 수집", "종목코드·36h 구간", "정제 다이제스트"),
    ("AG-T", "안티그래비티 번역관", "뉴스 제목 한국어 번역 (1순위)", "antigravity", "번역만 하고 의견을 내지 않는다", "뜻을 바꾸지 않고 옮깁니다.",
     "1순위 번역 서기", "미번역 영문 헤드라인", "한국어 뉴스 DB"),
    ("CX-1", "코덱스 일정관", "실적·공시 일정 수집 (calendar-clerk)", "codex", "날짜는 출처가 있을 때만 적는다", "실적일부터 확인합니다.",
     "일정·공시 백오피스", "종목코드·기간", "실적·SEC 일정표"),
    ("CX-2", "코덱스 링크관", "원문 링크 검증 (link-clerk)", "codex", "열리지 않는 링크는 버린다", "원문이 있어야 근거입니다.",
     "원문 URL 검증", "헤드라인 목록", "검증된 원문 링크"),
)]
PROVIDER_LABEL = {"claude": "Claude", "gemini": "Gemini", "antigravity": "Antigravity", "codex": "Codex"}
RECENT_SEC = 6 * 3600     # 이 안의 성공 기록만 '최근 완료'로 본다


def _provider_of(agent_id: str) -> str:
    return {"GM": "gemini", "AG": "antigravity", "CX": "codex"}.get(agent_id[:2], "claude")


def _external_model(agent_id: str) -> str:
    if agent_id.startswith("GM"):
        return gemini_client.model_for("pro" if agent_id == "GM-P" else "flash")
    if agent_id == "AG-C":
        return antigravity_team.MODEL
    return org_chart.translator_model(DATA) if agent_id == "AG-T" else org_chart.codex_model(DATA)


PLAN_STALE = 12 * 3600       # 편성 파일에 날짜가 없어, 이보다 오래된 것은 지난 라운드로 본다


def provider_health(now: float | None = None) -> dict:
    """저장된 기록만 읽는다(호출·쓰기 없음)."""
    now = now or time.time()
    h = handover.read()
    codex = _read_path(DATA / "codex_state.json") or {}
    gem = usage.family_summary().get("gemini") or {}
    return {"now": now,
            "gemini_key": bool(gemini_client.available()),
            "gemini_cool": not usage.family_available("gemini", now),
            "gemini_ts": gem.get("ts"),      # 가족 공통 마지막 호출 (성공·등급은 기록에 없다)
            "ag_resting": bool(h.get("active")) and now < float(h.get("until", 0) or 0),
            "codex_blocked": codex.get("blocked") == date.fromtimestamp(now).isoformat(),
            "codex_ts": codex.get("last_run"),
            "digest_ts": _mtime(DATA / "antigravity" / "digest.md"),
            "news_ko_ts": (_read_path(DATA / "news_ko.json") or {}).get("last_run")}


def _mtime(path: Path) -> float | None:
    try:
        return path.stat().st_mtime
    except OSError:
        return None


def demo_run_ids() -> list[str]:
    """이번 실행에 바깥 동료가 실제로 올라 있으면(시연 재현) 그 실행의 참여자 전원, 아니면 []."""
    agents = run_state.load(DATA / "run_state.json").get("agents") or {}
    return list(agents) if any(a["id"] in agents for a in EXTERNAL_AGENTS) else []


def external_participants(health: dict) -> list[str]:
    """돌아갈 라운드에 함께 투입될 바깥 동료와, 쉬는 곳을 대신할 직원."""
    gem = health["gemini_key"] and not health["gemini_cool"]
    ag, cx = not health["ag_resting"], not health["codex_blocked"]
    out = (["GM-P", "GM-F"] if gem else []) + (["AG-C", "AG-T"] if ag else []) + (["CX-1", "CX-2"] if cx else [])
    if not ag:                          # 안티그래비티 서류·번역 대체
        out += ["22", "23"] + (["GM-F"] if gem else [])
    if not cx and not ag:               # 코덱스 서류는 안티그래비티 → Claude 순
        out += ["24", "25"]
    return list(dict.fromkeys(out))


def external_state(agent_id: str, health: dict, planned: bool) -> tuple[str, str]:
    """(state, 한국어 활동 글). 기록에 없는 '실행 중'은 만들어 내지 않는다."""
    provider, now = _provider_of(agent_id), health["now"]
    if (provider == "gemini" and health["gemini_cool"]) or (provider == "antigravity" and health["ag_resting"]) \
            or (provider == "codex" and health["codex_blocked"]):
        return "cooldown", "– 쿨다운 대기"
    if provider == "gemini" and not health["gemini_key"]:
        return "idle", "– API 키 없음 · Claude 대행"
    ts = {"GM-P": health["gemini_ts"], "GM-F": health["gemini_ts"], "AG-C": health["digest_ts"],
          "AG-T": health["news_ko_ts"], "CX-1": health["codex_ts"], "CX-2": health["codex_ts"]}[agent_id]
    ts = ts if isinstance(ts, (int, float)) and 0 <= now - ts <= RECENT_SEC else None
    at = time.strftime("%H:%M", time.localtime(ts)) if ts else ""
    what = {"gemini": "Gemini 호출", "antigravity": "수집", "codex": "코덱스 실행"}[provider]
    if agent_id == "AG-T":
        what = "번역 시도"           # 누가 번역했는지는 기록에 없다
    if planned:
        ready = {"gemini": "Gemini API 정상 대기", "antigravity": "번역 1순위" if agent_id == "AG-T" else "수집 대기",
                 "codex": "일정·링크 1순위"}[provider]
        return "planned", f"◎ 투입 예정 · {ready}" + (f" · 최근 {what} {at}" if at else "")
    if ts and agent_id == "AG-C":        # 수집 결과 파일이 있는 것만 성공 근거. 지난 일이라 배지는 대기.
        return "idle", f"✓ 최근 {what} · {at}"
    return "idle", f"· 대기 · 최근 {what} {at}" if at else "· 대기"


def roster_agents(deployment: dict | None = None) -> list[dict]:
    """화면에 넘기는 전체 조직 32명. Claude(00~25)는 지금 실제로 도는 모델과 인지 노드를 붙인다."""
    known = org_chart.versions(DATA)
    out = []
    for a in AGENTS + EXTRA_AGENTS:
        label = org_chart.shown_model(a["id"], known=known)
        out.append({**a, "provider": "claude", "provider_label": PROVIDER_LABEL["claude"],
                    "model": org_chart.agent_model(a["id"]) or a["model"], "model_label": label,
                    "node": cognitive_nodes.node(a["id"])})
    health = provider_health()
    planned = set((deployment or build_deployment())["planned_agents"])
    demo = set(demo_run_ids())
    for a in EXTERNAL_AGENTS:
        provider, model = _provider_of(a["id"]), _external_model(a["id"])
        state, activity = external_state(a["id"], health, a["id"] in planned)
        out.append({**a, "provider": provider, "provider_label": PROVIDER_LABEL[provider], "model": model,
                    "model_label": org_chart.pretty(model, known),
                    **({} if a["id"] in demo else {"state": state, "activity": activity})})   # 시연 중에는 실행 기록을 따른다
    return out


def build_deployment() -> dict:
    """data/engine_state.json 의 이번 라운드 편성을 읽기만 한다(편성을 새로 짜지 않는다)."""
    pod = modes.get_pod(DATA / "mode.json")
    state = _read_path(DATA / "engine_state.json") or {}
    if state.get("pod") != pod or time.time() - (_mtime(DATA / "engine_state.json") or 0) > PLAN_STALE:
        state = {}
    scan = _read_path(DATA / "pod_engine.json") or {}
    found = state.get("candidates") or (scan.get("candidates") if scan.get("pod") == pod else []) or []
    found = [c for c in (x.get("symbol") if isinstance(x, dict) else x for x in found) if isinstance(c, str) and valid_symbol(c)]
    steps = [s for s in state.get("steps") or [] if isinstance(s, list)]
    kind = engine.POD_KIND.get(pod, "pod")
    template = engine.pod_agents(pod, 1, ["?"], []) if pod in engine.POD_STYLE else engine.agents(engine.POD_KIND.get(pod, "swing"), 1, ["?"], [])
    flat = [i for s in steps for i in s]
    gemini, antigravity, codex = org_chart.gemini_model("pro"), org_chart.translator_model(DATA), org_chart.codex_model(DATA)
    planned = []
    if flat:
        planned = list(dict.fromkeys([*sorted({"00", "20", *flat}), *external_participants(provider_health())]))
    demo = demo_run_ids()
    planned = demo or planned
    roster = [a["id"] for a in AGENTS + EXTRA_AGENTS + EXTERNAL_AGENTS]
    by_provider = {p: {"planned": sum(_provider_of(i) == p for i in planned), "total": sum(_provider_of(i) == p for i in roster)}
                   for p in PROVIDER_LABEL}
    return {
        "pod": pod, "pod_ko": modes.PODS[pod]["ko"], "engine_kind": kind, "round": state.get("round") or 1, "candidates": found,
        "planned_steps": steps, "template_steps": template,
        "planned_agents": planned, "demo": bool(demo), "total_roster": len(roster), "by_provider": by_provider,
        "standby_reason": "" if flat else (f"후보 {len(found)}종목 — 편성 전" if found else "후보 0종목 — 토큰 절약 대기 중"),
        "external_ai": [{"key": "gemini", "name": "Gemini API", "role": "거시·교차 반증·번역", "model": gemini},
                        {"key": "antigravity", "name": "Antigravity Pro", "role": "서류 수집·번역", "model": antigravity},
                        {"key": "codex", "name": "Codex (무료)", "role": "일정·원문 링크", "model": codex}],
    }


def build_snapshot(view: str = "paper") -> dict:
    view = "live" if view == "live" else "paper"
    state = read_json("state_live" if view == "live" else "state_paper")
    market = read_json("market")
    debate = read_json("debate")
    messages, cycle = build_chat(debate, market)
    proposal = read_json("proposal")
    executions = read_json("executions")
    lessons = read_json("lessons")
    dep = build_deployment()
    return {
        "version": data_version(),
        "server_time": datetime.now().isoformat(timespec="seconds"),
        "view": view,
        "agents": roster_agents(dep),
        "deployment": dep,
        "pipeline": PIPELINE,
        "regime_ko": REGIME_KO,
        "market": market,
        "portfolio": portfolio_summary(state, market),
        "proposal_orders": (proposal or {}).get("orders") or [],
        "executions": executions,
        "lessons": (lessons or [])[-8:] if isinstance(lessons, list) else [],
        "messages": messages,
        "cycle": cycle,
        "work": [{"ts": r.get("ts"), "text": clip(r.get("text"), 200), "status": r.get("status")}
                 for r in (_read_path(DATA / "work_log.json") or [])[-12:] if isinstance(r, dict)],
        "raw_steps": {
            "trade": ((debate or {}).get("trade_mode") or {}).get("steps") or {},
            "dev": {DEV_KEYS[k]: v for k, v in (((debate or {}).get("dev_mode") or {}).get("steps") or {}).items() if k in DEV_KEYS},
        },
    }


# ---------------------------------------------------------------- v2 데이터 (차트·호가·뉴스·종목)
def _read_path(path: Path):
    try:
        if path.stat().st_size > MAX_FILE_BYTES:
            return None
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, json.JSONDecodeError):
        return None


def _read_text(path: Path, limit: int = 4000) -> str:
    try:
        return path.read_text(encoding="utf-8")[:limit]
    except OSError:
        return ""


def valid_symbol(s) -> str | None:
    s = (s or "").strip().upper()
    return s if SYMBOL_RE.match(s) else None


def active_state(view: str):
    return read_json("state_live" if view == "live" else "state_paper") or {}


def build_futures(view: str) -> dict:
    """선물 모의 장부(보유·위험·증거금). 읽기 전용이며 실전 장부에는 선물이 없다."""
    import futures_book
    st = active_state(view)
    d = futures_book.status(st) if st else {"equity": 0, "unrealized": 0, "positions": 0, "margin_used_pct": None,
                                            "flatten_needed": False, "open_stop_loss_usd": 0}
    prices = st.get("futures_prices", {}) if st else {}
    rows = []
    for f in (st.get("futures") or []) if st else []:
        mult = futures_book.fr.CONTRACTS[f["symbol"]]["mult"]
        px = float(prices.get(f["symbol"], f["entry"]))
        sg = 1 if f["side"] == "BUY" else -1
        rows.append({**f, "last": px, "pnl": round((px - f["entry"]) * sg * f["qty"] * mult, 2)})
    return {**d, "rows": rows, "paper_only": True,
            "note": "모의 전용 · 증거금·수수료는 가정값 · 시세는 지연될 수 있고 호가는 없음"}


def traded_symbols(view: str) -> list[str]:
    """이 장부에서 실제로 체결된 적이 있는 종목 (최근 것부터)."""
    replay = _read_path(DATA / "replay_active.json") or {}
    out: list[str] = []
    try:
        with open(trade_journal.view_path(), encoding="utf-8") as f:
            lines = f.readlines()[-2000:]
    except OSError:
        return out
    for line in reversed(lines):
        try:
            r = json.loads(line)
        except ValueError:
            continue
        book = str(r.get("book") or "")
        if view == "live":
            ok = book == "실전"
        elif replay:
            ok = book == "모의(재현)" and r.get("date") == replay.get("ny_day")
        else:
            ok = book == "모의"
        sym = valid_symbol(r.get("ticker"))
        if ok and sym and r.get("status", "체결") == "체결" and sym not in out:
            out.append(sym)
    return out


def build_tickers(view: str = "paper") -> dict:
    """차트 위 번호 탭: 지금 보유 중인 종목과 실제로 투자했던 종목만. 투자 전에는 비어 있다."""
    state = active_state(view)
    held = list((state.get("positions") or {}).keys())
    try:
        mode = modes.get_mode(DATA / "mode.json")
    except Exception:  # noqa: BLE001
        mode = modes.DEFAULT_MODE
    out, seen = [], set()
    last = state.get("last_prices") or {}
    for tag, lst in (("held", held), ("closed", traded_symbols(view))):
        for s in lst:
            s = valid_symbol(s)
            if not s or s in seen:
                continue
            seen.add(s)
            row = {"symbol": s, "tag": tag}
            if tag == "held":
                pos = state["positions"][s]
                avg, px = num(pos.get("avg_price")), num(last.get(s), num(pos.get("avg_price")))
                row["pnl_pct"] = (px / avg - 1) if avg else 0.0
                row["style"] = "스윙"        # 규칙은 하나
            out.append(row)
    return {"mode": mode, "tickers": out}


TIMEFRAMES = {"m1": 1, "m5": 5, "m15": 15, "m30": 30, "h1": 60, "d": 0, "w": 0, "mo": 0}   # 값: 분 단위 묶음
KST_OFFSET = 9 * 3600
MAX_CANDLES = 1500


def aggregate(rows: list, key) -> list:
    """[t,o,h,l,c,v] (시간순) 를 key(t) 가 같은 것끼리 한 봉으로 합친다. 봉의 시각은 key 가 정한 첫 값."""
    out, last = [], object()
    for r in rows:
        try:
            t, o, h, l, c, v = r
        except (TypeError, ValueError):
            continue
        k, start = key(int(t))
        if k != last:
            out.append([start, o, h, l, c, v])
            last = k
        else:
            b = out[-1]
            b[2], b[3], b[4], b[5] = max(b[2], h), min(b[3], l), c, b[5] + v
    return out


def one_per_day(rows: list) -> list:
    """일봉은 날짜당 하나. 출처마다 시각이 달라 같은 날이 겹치면 나중 값을 쓴다."""
    by_day = {}
    for r in rows:
        try:
            by_day[datetime.fromtimestamp(int(r[0]), timezone.utc).date()] = r
        except (TypeError, ValueError, IndexError):
            continue
    return [by_day[k] for k in sorted(by_day)]


TOSS_FRESH_S, BOOK_FRESH_S = 90, 30     # 이 시간 안에 수집기가 쓴 파일만 '실시간'


def fresh(path: Path, seconds: float) -> bool:
    try:
        return time.time() - path.stat().st_mtime < seconds
    except OSError:
        return False


def replay_running() -> bool:
    return run_state.replay_running(DATA)


def offline_reason() -> str:
    s = _read_path(DATA / "live_status.json") or {}
    if time.time() - num(s.get("at")) > 60:
        return "실시간 수집기가 실행 중이 아닙니다(python scripts/services.py start)."
    return clip(s.get("reason")) if s.get("reason") else "이 종목의 실시간 시세를 기다리는 중입니다."


def candle_rows(symbol: str, tf: str, fetched: dict | None = None) -> tuple[list, str | None, str | None]:
    """토스 실시간 파일이 새것이면 그것을, 멈췄으면 yfinance 와 견줘 마지막 봉이 더 최신인 쪽을 쓴다. (rows, 출처, 기준시각)
    재현 중에는 재현이 만든 토스 파일만 우선한다."""
    toss = _read_path(DATA / "toss" / f"{symbol}.json") or {}
    yf = fetched or _read_path(DATA / "charts" / f"{symbol}.json") or {}
    minutes = TIMEFRAMES[tf]
    keep_toss = replay_running() or fresh(DATA / "toss" / f"{symbol}.json", TOSS_FRESH_S)

    def pick(toss_key: str, yf_key: str):
        a, b = toss.get(toss_key) or [], yf.get(yf_key) or []
        if a and (keep_toss or not b or a[-1][0] >= b[-1][0]):
            return a, "토스", toss.get("asof")
        return b, yf.get("source") if b else None, yf.get("asof") if b else None

    if minutes:
        rows, src, asof = pick("m1", "m5" if minutes >= 5 else "m1")
        if not rows:
            return [], None, None
        sec = minutes * 60
        return aggregate(rows, lambda t: (t // sec, t // sec * sec)), src, asof
    rows, src, asof = pick("d1", "daily")
    rows = one_per_day(rows)
    day = lambda t: datetime.fromtimestamp(t, timezone.utc)   # noqa: E731
    if tf == "w":
        return aggregate(rows, lambda t: (day(t).isocalendar()[:2], t)), src, asof
    if tf == "mo":
        return aggregate(rows, lambda t: ((day(t).year, day(t).month), t)), src, asof
    return rows, src, asof


def build_chart(symbol: str, tf: str, view: str = "paper", fetch=None) -> dict | None:
    sym = valid_symbol(symbol)
    if not sym:
        return None
    tf = tf if tf in TIMEFRAMES else "d"
    replay = replay_running()
    toss_fresh = fresh(DATA / "toss" / f"{sym}.json", TOSS_FRESH_S)
    rows, source, asof = candle_rows(sym, tf)
    got = None
    if fetch and not replay and not toss_fresh:          # 실시간이 끊겼으면 지연 시세를 받아 온다
        got = fetch(sym)
    elif fetch and not rows:
        got = fetch(sym)
    if got:
        rows, source, asof = candle_rows(sym, tf, got)
    if replay:
        live = {"state": "replay", "reason": None}
    elif rows and source == "토스" and toss_fresh:
        live = {"state": "live", "reason": None}
    else:
        live = {"state": "delayed" if rows and source != "토스" else "offline", "reason": offline_reason()}
    if not rows:
        return {"symbol": sym, "tf": tf, "candles": [], "volume": [], "lines": [], "markers": [], "ta": None, "source": None,
                "live": live}
    intraday = TIMEFRAMES[tf] > 0
    candles, vol = [], []
    for r in rows[-MAX_CANDLES:]:
        try:
            t, o, h, l, c, v = r
        except (TypeError, ValueError):
            continue
        tm = int(t) + KST_OFFSET if intraday else datetime.fromtimestamp(int(t), timezone.utc).strftime("%Y-%m-%d")
        candles.append({"time": tm, "open": o, "high": h, "low": l, "close": c})
        vol.append({"time": tm, "value": v, "color": "rgba(52,199,89,.35)" if c >= o else "rgba(255,69,58,.35)"})
    quote = build_quote(sym)
    if not quote and live["state"] == "delayed":
        daily = (got or _read_path(DATA / "charts" / f"{sym}.json") or {}).get("daily") or []
        quote = {"last": candles[-1]["close"], "ts": asof, "prev_close": daily[-2][4] if len(daily) > 1 else None, "delayed": True}
    ta = _read_path(DATA / "ta" / f"{sym}.json")
    lines = []
    pos = (active_state(view).get("positions") or {}).get(sym)
    if pos:
        lines.append({"price": num(pos.get("avg_price")), "label": "평단", "kind": "avg"})
        if pos.get("stop_loss"):
            lines.append({"price": num(pos["stop_loss"]), "label": "손절", "kind": "stop"})
        if pos.get("target"):
            lines.append({"price": num(pos["target"]), "label": "목표", "kind": "target"})
    if ta and not ta.get("error"):
        for p in (ta.get("levels") or {}).get("support", [])[:2]:
            lines.append({"price": p, "label": "지지", "kind": "support"})
        for p in (ta.get("levels") or {}).get("resistance", [])[:2]:
            lines.append({"price": p, "label": "저항", "kind": "resistance"})
    markers = []
    ended_replay = not replay and (DATA / "replay_active.json").exists()   # 끝난 재현의 체결은 지금 차트에 찍지 않는다
    if candles and not ended_replay:
        for r in ((read_json("executions") or {}).get("results") or []):
            if r.get("ticker") == sym and r.get("status") in ("FILLED", "PARTIAL"):
                at = candles[-1]["time"]
                if intraday and r.get("ts"):                          # 체결 시각이 있으면 그 봉에 표시
                    want = int(r["ts"]) + KST_OFFSET
                    at = next((c["time"] for c in reversed(candles) if c["time"] <= want), at)
                markers.append({"time": at, "side": r.get("side"), "price": r.get("avg_price")})
    return {"symbol": sym, "tf": tf, "asof": asof, "source": source, "quote": quote, "candles": candles, "volume": vol,
            "lines": [l for l in lines if l["price"]], "markers": markers, "ta": ta, "live": live}


def build_quote(sym: str) -> dict | None:
    path = DATA / "toss" / f"{sym}.quote.json"
    q = _read_path(path) or {}
    price = q.get("price")
    if not price or not (replay_running() or fresh(path, BOOK_FRESH_S)):
        return None
    d1 = (_read_path(DATA / "toss" / f"{sym}.json") or {}).get("d1") or []
    return {"last": price["last"], "ts": price.get("ts"), "prev_close": d1[-2][4] if len(d1) > 1 else None}


def book_live(sym: str) -> bool:
    """수집기가 방금 받은 실제 호가인가(추정·지난 호가는 아니다)."""
    path = DATA / "orderbook" / f"{sym}.json"
    return fresh(path, BOOK_FRESH_S) and not (_read_path(path) or {}).get("estimated")


def build_book(symbol: str) -> dict | None:
    sym = valid_symbol(symbol)
    if not sym:
        return None
    empty = {"symbol": sym, "asks": [], "bids": [], "spread": None, "ts": None}
    qpath = DATA / "toss" / f"{sym}.quote.json"
    q = _read_path(qpath) or {}
    if replay_running():
        b = _read_path(DATA / "orderbook" / f"{sym}.json") or empty
        b["status"] = "replay"
        b["note"] = b.get("note") if b.get("estimated") else "과거 시점 재현 중: 지난 호가는 제공되지 않습니다."
        b["trades"] = (q.get("trades") or [])[:30]
    else:
        live = book_live(sym)
        b = (_read_path(DATA / "orderbook" / f"{sym}.json") or empty) if live else empty
        b["status"] = "live" if live else "offline"
        b["note"] = None if live else f"실시간 연결 안 됨: {offline_reason()}"
        b["trades"] = (q.get("trades") or [])[:30] if fresh(qpath, BOOK_FRESH_S) else []
    b["quote"] = build_quote(sym)
    return b


def build_news(symbol: str | None = None) -> dict:
    text = _read_text(DATA / "news_digest.md")
    out = {"text": text, "lines": [ln for ln in text.splitlines() if ln.strip()][:40],
           "symbol": None, "news": [], "community": [], "errors": [], "ts": None}
    sym = valid_symbol(symbol) if symbol else None
    if sym:
        j = _read_path(DATA / "news" / f"{sym}.json") or {}
        out["symbol"], out["ts"] = sym, j.get("ts")
        for key in ("news", "community"):
            out[key] = [{"src": clip(i.get("src"), 20), "title": clip(i.get("title"), 160), "ts": num(i.get("ts")),
                         "mood": i.get("mood")} for i in (j.get(key) or []) if isinstance(i, dict)]
        out["errors"] = [clip(e, 20) for e in (j.get("errors") or [])]
    raw = _read_path(DATA / "news_raw.json") or {}
    ko = (_read_path(DATA / "news_ko.json") or {}).get("titles") or {}

    def translated(title):                      # 코덱스 번역은 원문과 함께 보여준다
        title = str(title or "")[:160]
        return f"{ko[title]} (원문: {title})" if title in ko else title
    out["market"] = [{"src": clip(i.get("src"), 30), "title": clip(translated(i.get("title")), 300), "ts": num(i.get("ts"))}
                     for i in (raw.get("items") or [])[:300] if isinstance(i, dict)]
    out["market_ts"] = raw.get("ts")
    out["market_errors"] = [clip(e, 30) for e in (raw.get("errors") or [])]
    tr = _read_path(DATA / "community_trends.json") or {}
    out["trends_ts"] = tr.get("ts")
    out["trends"] = [{"symbol": r["symbol"], "mentions": int(num(r.get("mentions"))), "prev": int(num(r.get("mentions_24h_ago"))),
                      "sources": [clip(s, 20) for s in (r.get("sources") or [])]}
                     for r in (tr.get("trending") or [])[:30] if isinstance(r, dict) and valid_symbol(r.get("symbol"))]
    out["events"] = _corpus_events(sym)
    return out


def _corpus_events(sym: str | None) -> list:
    """data/event_corpus.json 의 최근 이벤트. 종목을 고르면 그 종목과 시장 전체(symbol 빈 값)만."""
    doc = _read_path(DATA / "event_corpus.json")
    events = doc.get("events") if isinstance(doc, dict) else None
    want = (sym or "").replace("-", ".")
    rows = []
    for e in events if isinstance(events, list) else []:
        if not isinstance(e, dict):
            continue
        s = str(e.get("symbol") or "").upper().replace("-", ".")
        if want and s not in ("", want):
            continue
        rows.append({k: clip(e.get(k), 300 if k == "title" else 80) for k in ("event_id", "date", "source", "type", "symbol", "title")})
    return sorted(rows, key=lambda r: r["date"], reverse=True)[:50]


def build_journal(date: str | None) -> dict:
    # 매매가 없던 날도 엑셀이 저장돼 있거나 재현 중인 날이면 고를 수 있게 한다
    saved = [p.stem.rsplit("_", 1)[-1] for p in (DATA / "journal").glob("*.xlsx")]
    replay_day = (_read_path(DATA / "replay_active.json") or {}).get("ny_day")
    dates = sorted({d for d in [*trade_journal.dates(trade_journal.view_path()), *saved, replay_day] if d and re.fullmatch(r"\d{4}-\d{2}-\d{2}", d)})
    date = date if date and re.fullmatch(r"\d{4}-\d{2}-\d{2}", date) else (dates[-1] if dates else trade_journal.trade_date())
    keys = ("time_kst", "ticker", "side", "status", "qty", "price", "amount", "realized_pnl", "fee", "book", "reason")
    return {"date": date, "dates": dates[-60:], "rows": [{k: r.get(k) for k in keys} for r in trade_journal.load(date, trade_journal.view_path())][-500:]}


def build_status() -> dict:
    try:
        mode = modes.get_mode(DATA / "mode.json")
    except Exception:  # noqa: BLE001
        mode = modes.DEFAULT_MODE
    mc = modes.MODES[mode]
    rs = _read_path(DATA / "run_status.json") or {}
    focus = _read_path(DATA / "focus.json") or {}
    return {"mode": mode, "mode_ko": mc["ko"], "mode_alloc": modes.alloc(mode), "stage": rs.get("stage"), "stage_ts": rs.get("ts"),
            "focus": focus.get("symbol"), "replay": (_read_path(DATA / "replay_active.json") or {}).get("cutoff_kst"),
            "sim_time": (_read_path(DATA / "replay_active.json") or {}).get("sim_time"), "replay_running": replay_running(),
            "replay_symbol": valid_symbol((_read_path(DATA / "replay_active.json") or {}).get("symbol")),
            "auto_start": bool((_read_path(DATA / "auto_start.json") or {}).get("enabled")),
            "common": mode_playbook.COMMON[mode], "stances": {i: mode_playbook.stance(mode, i) for i in mode_playbook.AGENT_IDS},
            "limits": {"alloc": modes.alloc(mode), "single": mc["max_single_weight"], "positions": mc["max_positions"],
                       "stop": [mc["min_stop_pct"], mc["max_stop_pct"]], "rr": mc["min_rr"], "hold": mc["hold"], "meetings": mc["meetings"]},
            "modes": [{"key": k, "ko": v["ko"]} for k, v in modes.MODES.items()]}


def build_talk() -> list:
    rows = _read_path(DATA / "chat_log.json") or []
    ids = {a["id"] for a in AGENTS + EXTRA_AGENTS + EXTERNAL_AGENTS}
    out = []
    for r in rows[-200:]:
        if isinstance(r, dict) and str(r.get("agent", "")).zfill(2) in ids and r.get("ch") in ("trade", "dev"):
            out.append({"agent": str(r["agent"]).zfill(2), "channel": r["ch"], "text": clip(r.get("text"), 400),
                        "to": r.get("to"), "ts": r.get("ts"), "run_id": r.get("run_id"), "kind": "talk"})
    return out


EXTRA_VERSION_FILES = ["sim_state.json", "auto_start.json", "replay_active.json", "mode.json", "run_status.json", "run_state.json", "chat_log.json", "news_digest.md", "focus.json", "universe_dynamic.json", "work_log.json"]


def read_usage() -> dict:
    j = _read_path(DATA / "usage_board.json") or {}
    return {"ts": num(j.get("ts")), "tools": [
        {"key": clip(t.get("key"), 20), "name": clip(t.get("name"), 40), "note": clip(t.get("note"), 60), "ok": bool(t.get("ok")),
         "ts": num(t.get("ts")), "windows": [{"label": clip(w.get("label"), 40), "used": num(w.get("used")), "left": num(w.get("left")),
                                              "resets": num(w.get("resets"))} for w in (t.get("windows") or [])[:8]]}
        for t in (j.get("tools") or [])[:5] if isinstance(t, dict)]}


def full_version() -> str:
    h = hashlib.sha1(data_version().encode())
    for n in EXTRA_VERSION_FILES:
        try:
            s = (DATA / n).stat()
            h.update(f"{n}:{s.st_mtime_ns}:{s.st_size};".encode())
        except OSError:
            h.update(f"{n}:-;".encode())
    return h.hexdigest()[:16]


# ---------------------------------------------------------------- HTTP
SECURITY_HEADERS = {
    "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
                               "connect-src 'self'; frame-src 'self'; manifest-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Cross-Origin-Resource-Policy": "same-origin",
}
COOKIE = "qta_session"
WRITE_PATHS = {"/api/login", "/api/logout", "/api/focus", "/api/command"}
MAX_BODY = 2048


def allowed_hosts(port: int) -> set[str]:
    hosts = {f"127.0.0.1:{port}", f"localhost:{port}", f"[::1]:{port}"}
    extra = os.getenv("DASHBOARD_HOSTS", "").split(",")
    try:
        extra += (DATA / "dashboard_hosts.txt").read_text(encoding="utf-8").replace("\n", ",").split(",")
    except OSError:
        pass
    for h in extra:
        h = h.strip().lower()
        if h and re.match(r"^[a-z0-9.-]+(:\d+)?$", h):
            hosts.add(h)
            if ":" not in h:
                hosts.add(f"{h}:443")
    return hosts


def host_allowed(host_header: str | None, port: int) -> bool:
    if not host_header:
        return False
    h = host_header.strip().lower()
    return h in allowed_hosts(port) or (":" not in h and h in {x.split(":")[0] for x in allowed_hosts(port) if not x.startswith(("127.", "localhost", "[::1]"))})


# ---------------------------------------------------------------- V3 텔레메트리 / 리포트 (읽기 전용)
SECRET_KEY_RE = re.compile(r"KEY|TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIAL", re.I)
REPORT_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.\-]{0,100}\.(md|html|xlsx)$")
REPORT_TYPES = {
    ".md": "text/plain; charset=utf-8",
    ".html": "text/plain; charset=utf-8",   # HTML 은 실행되지 않게 평문으로만 내준다
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
}
MAX_REPORT_BYTES = 2_000_000


def scrub_secrets(obj, depth=0):
    """KEY/TOKEN/SECRET/PASSWORD 가 이름에 들어간 필드를 재귀적으로 제거한다."""
    if depth > 12:
        return None
    if isinstance(obj, dict):
        # 'key' 는 값이 정해진 pod 이름일 때만 남긴다(그 밖의 key 는 비밀값으로 보고 지운다)
        return {k: scrub_secrets(v, depth + 1) for k, v in obj.items()
                if not SECRET_KEY_RE.search(str(k)) or (k == "key" and isinstance(v, str) and v in modes.PODS)}
    if isinstance(obj, list):
        return [scrub_secrets(v, depth + 1) for v in obj]
    return obj


def _read_json_file(path: Path):
    try:
        if path.stat().st_size > MAX_FILE_BYTES:
            return None
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


TIERS = {"normal": "NORMAL", "compress": "CONSERVE", "halt_clerical": "CORE_ONLY", "winddown": "WINDDOWN"}
ROUTING_TASKS = ("corpus_macro", "hypothesis", "formalize", "verify_math", "report_ko", "red_team_claude", "red_team_gemini",
                 "translate", "news-clerk", "calendar-clerk", "link-clerk")


def routing_view(now: float | None = None) -> dict:
    """작업별 공급자 사슬과 지금 맡을 곳. 저장된 값만 읽는다."""
    now = now or time.time()
    snap, health = llm_router.usage_snapshot(now), provider_health(now)
    policy = llm_router.dynamic_routing_policy(snap)
    down = {"gemini": not health["gemini_key"] or health["gemini_cool"], "antigravity": health["ag_resting"],
            "codex": health["codex_blocked"], "claude": False}
    tasks = []
    for task in ROUTING_TASKS:
        if task in handover.CHAINS:
            chain = list(handover.CHAINS[task])
            usable = [f for f in chain if not down[f] and not (f == "claude" and policy["halt_clerical"])]
            active = usable[0] if usable else None
        else:
            raw = llm_router.CHAINS.get(task) or []
            chain = [f"{f}:{t}" for f, t in raw]
            usable = [f"{f}:{t}" for f, t in llm_router.apply_policy(task, raw, policy) if not down.get(f)]
            active = usable[0] if usable else None
        tasks.append({"task": task, "chain": chain, "active": active})
    return {"tier": TIERS.get(policy["level"], policy["level"]), "effort_policy": policy["noncritical_effort"], "tasks": tasks}


def roster_mix() -> dict:
    providers, models = {}, {}
    for a in roster_agents():
        providers[a["provider"]] = providers.get(a["provider"], 0) + 1
        models[a["model_label"]] = models.get(a["model_label"], 0) + 1
    return {"providers": providers, "models": models}


def fusion_specs() -> list[str]:
    return ["Log-Odds Pooling: 정밀도 가중 로그오즈 합산",
            f"JSD decay: 크기 × exp(-{belief_fusion.LAMBDA:g}·JSD), {belief_fusion.JSD_FLAG:g} 이상이면 자료 추가",
            "Red-Team StressPenalty: 반증 페널티만큼 크기 축소",
            f"Kelly VETO gate: 분수 켈리 상한 {belief_fusion.KELLY_CAP:g}, 우위 없으면 0 (한도·VETO 는 risk_calculator)"]


def signal_preview(deployment: dict | None = None) -> dict:
    """후보·차트 점수·국면. ANIP 믿음은 만들어 내지 않는다."""
    dep = deployment or build_deployment()
    scored = []
    for path in sorted((DATA / "ta").glob("*.json")):
        row = _read_path(path) or {}
        sym, score = row.get("symbol"), row.get("score")
        if isinstance(sym, str) and valid_symbol(sym) and isinstance(score, (int, float)) and not isinstance(score, bool):
            scored.append({"symbol": sym, "score": score})
    scored.sort(key=lambda x: (-x["score"], x["symbol"]))
    return {"pod": dep["pod"], "regime": (_read_path(DATA / "market_meta.json") or {}).get("regime"),
            "candidates": dep["candidates"], "top": scored[:6], "fusion": fusion_specs()}


def build_telemetry() -> dict:
    bus = _read_json_file(DATA / "anip_bus" / "latest.json")
    tel = _read_json_file(DATA / "telemetry.json")
    hyp = _read_json_file(DATA / "research" / "hypotheses.json")
    bus = bus if isinstance(bus, dict) else {}
    tel = tel if isinstance(tel, dict) else {}
    if isinstance(hyp, dict):
        hyp = hyp.get("hypotheses") or hyp.get("items") or []
    hyp = [h for h in hyp if isinstance(h, dict)] if isinstance(hyp, list) else []
    by_status: dict = {}
    for h in hyp:
        st = str(h.get("status") or "unknown")
        by_status[st] = by_status.get(st, 0) + 1
    rejected = [{"id": str(h.get("id", ""))[:40], "statement": clip(h.get("statement", ""), 120),
                 "reason": clip(h.get("reason", ""), 160), "stage": str(h.get("stage", ""))[:30]}
                for h in hyp if str(h.get("status", "")).lower() in ("rejected", "reject", "fail", "failed")][-30:]
    out = {
        "anip": {"ts": bus.get("ts"), "symbols": bus.get("symbols") if isinstance(bus.get("symbols"), dict) else {}},
        "telemetry": tel,
        "hypotheses": {"total": len(hyp), "by_status": by_status, "rejected": rejected},
    }
    ub = _read_path(DATA / "usage_board.json")
    ub = ub if isinstance(ub, dict) else {}
    out["usage_board"] = {"ts": ub.get("ts"), "llm_families": ub.get("llm_families") if isinstance(ub.get("llm_families"), (dict, list)) else {},
                          "tools": read_usage()["tools"] if ub else []}
    out["routing"] = routing_view()
    out["eval_budget"] = {"used": agent_eval.used(), "limit": agent_eval.MAX_CALLS, "per_agent_cap": agent_eval.MAX_TASKS}
    out["roster_mix"] = roster_mix()
    out["signal_preview"] = signal_preview()
    return scrub_secrets(out)


def list_reports() -> list:
    d = DATA / "reports"
    rows = []
    try:
        entries = sorted(d.iterdir(), key=lambda p: p.name, reverse=True)
    except OSError:
        return rows
    for p in entries:
        if not REPORT_NAME_RE.match(p.name) or p.is_symlink() or not p.is_file():
            continue
        try:
            size = p.stat().st_size
        except OSError:
            continue
        kind = "daily" if "daily" in p.name else "weekly" if "weekly" in p.name else "monthly" if "monthly" in p.name else "other"
        rows.append({"name": p.name, "size": size, "ext": p.suffix[1:], "kind": kind})
    return rows[:200]


def resolve_report(name) -> Path | None:
    """허용 목록(list_reports)에 있는 파일 이름만 경로로 바꾼다. 경로 문자·순회는 거부."""
    if not isinstance(name, str) or not REPORT_NAME_RE.match(name):
        return None
    if name not in {r["name"] for r in list_reports()}:
        return None
    return DATA / "reports" / name


# ---------------------------------------------------------------- V4 Quant Trade Agent (읽기 전용)
# 미리보기 HTML 은 스크립트·외부 자원 없이 샌드박스(고유 출처 없음)로만, 같은 출처의 iframe 안에서만 보인다.
PREVIEW_CSP = "default-src 'none'; style-src 'unsafe-inline'; img-src data:; sandbox; frame-ancestors 'self'"


def resolve_preview(name) -> Path | None:
    """기관 보고서 미리보기: 허용 목록에 있는 .html 만."""
    p = resolve_report(name)
    return p if p is not None and p.suffix == ".html" else None


def build_doctor() -> dict:
    """점검 결과(하위 프로세스에서 돈 doctor_v3 check 의 캐시). 존재 여부만 담고, 혹시 모를 비밀 필드는 지운다."""
    try:
        d = web_control.doctor_status()
    except Exception:  # noqa: BLE001 - 점검 실패가 화면을 막지 않게
        d = {"ts": None, "rows": None, "running": False, "error": "점검 상태를 읽지 못했습니다."}
    rows = []
    for r in (d.get("rows") or [])[:80]:
        if isinstance(r, (list, tuple)) and len(r) >= 3:
            level = str(r[0]) if str(r[0]) in ("PASS", "WARN", "ACTION") else "WARN"
            rows.append({"level": level, "name": clip(r[1], 80), "detail": clip(r[2], 240)})
    counts = {k: sum(1 for r in rows if r["level"] == k) for k in ("PASS", "WARN", "ACTION")}
    return scrub_secrets({"ts": d.get("ts"), "running": bool(d.get("running")), "error": d.get("error"),
                          "rows": rows, "counts": counts})


def build_pods() -> dict:
    """포드 목록·현재 포드·배분(pod_allocation.json)·거래소 범위·브로커 경로."""
    pods = [{"key": k, "id": v["id"], "ko": v["ko"], "legacy": v["legacy"], "exchanges": list(v["exchanges"]),
             "max_hold_days": v["max_hold_days"]} for k, v in sorted(modes.PODS.items(), key=lambda kv: kv[1]["id"])]
    try:
        current = modes.get_pod(DATA / "mode.json")
    except Exception:  # noqa: BLE001
        current = None
    coverage: dict = {}
    for p in pods:
        for ex in p["exchanges"]:
            coverage.setdefault(ex, []).append(p["key"])
    alloc = _read_json_file(DATA / "pod_allocation.json")
    alloc = alloc if isinstance(alloc, dict) else None
    if alloc is not None:
        w = alloc.get("weights") if isinstance(alloc.get("weights"), dict) else {}
        weights = {}
        for k, v in w.items():
            try:
                weights[str(k)[:20]] = max(0.0, float(v))
            except (TypeError, ValueError):
                continue
        alloc = {"ts": alloc.get("ts"), "weights": weights, "cash": round(max(0.0, 1.0 - sum(weights.values())), 5),
                 "regime": alloc.get("regime") if isinstance(alloc.get("regime"), dict) else {},
                 "absorption": alloc.get("absorption"), "bocpd": alloc.get("bocpd"),
                 "reasons": [clip(x, 200) for x in (alloc.get("reasons") or [])[:8]] if isinstance(alloc.get("reasons"), list) else []}
    broker = None
    try:
        import broker_router
        broker = broker_router.status()
        # 대시보드 프로세스는 .env 를 읽지 않으므로 모의/실전 여부는 여기서 판단하지 않는다(장부·시스템 탭 기준).
        for part in ("equities", "futures"):
            if isinstance(broker.get(part), dict):
                for k in ("paper", "can_send"):
                    if k in broker[part]:
                        broker[part][k] = None
    except Exception:  # noqa: BLE001
        broker = None
    cme = None
    try:
        fut = build_futures("paper")
        cme = fut.get("exposure_by_class") if isinstance(fut, dict) else None
    except Exception:  # noqa: BLE001
        cme = None
    return scrub_secrets({"pods": pods, "current": current, "allocation": alloc, "coverage": coverage,
                          "broker": broker, "cme_exposure": cme,
                          "note": "포드 배분은 참고용 비중이며 주문 수량은 리스크 커널이 정합니다. 선물은 모의 장부만."})


class Handler(BaseHTTPRequestHandler):
    server_version = "QuantTradeAgent/2.0"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        pass

    # ---- 응답
    def end_headers(self):
        if self.headers and self.headers.get("X-Forwarded-Proto", "").lower() == "https":
            self.send_header("Strict-Transport-Security", "max-age=15552000")
        super().end_headers()

    def _send(self, code: int, body: bytes, ctype: str, extra: dict | None = None, head_only=False):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        for k, v in {**SECURITY_HEADERS, **(extra or {})}.items():
            self.send_header(k, v)
        self.end_headers()
        if not head_only:
            self.wfile.write(body)

    def _json(self, code: int, obj, extra=None, head_only=False):
        self._send(code, json.dumps(obj, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8", extra, head_only)

    # ---- 인증
    def _token(self) -> str | None:
        for part in (self.headers.get("Cookie") or "").split(";"):
            k, _, v = part.strip().partition("=")
            if k == COOKIE:
                return v
        return None

    def _user(self) -> str | None:
        srv = self.server
        host = (self.headers.get("Host") or "").strip().lower().rsplit(":", 1)[0]
        if not getattr(srv, "auth_required", True) and not self._proxied() and host in ("127.0.0.1", "localhost", "[::1]"):
            return "dev"
        return srv.sessions.get(self._token())

    def _proxied(self) -> bool:
        # 로그인 생략은 이 맥에서 직접 연 요청에만 허용. 프록시(테일스케일 등)를 거친 요청은 항상 로그인.
        return any(self.headers.get(h) for h in ("X-Forwarded-For", "X-Forwarded-Proto", "X-Forwarded-Host", "Forwarded", "Tailscale-User-Login"))

    def _cookie(self, value: str, max_age: int) -> dict:
        secure = "; Secure" if self.headers.get("X-Forwarded-Proto", "").lower() == "https" else ""
        return {"Set-Cookie": f"{COOKIE}={value}; HttpOnly; SameSite=Strict; Path=/; Max-Age={max_age}{secure}"}

    def _ip(self) -> str:
        return self.client_address[0]

    def _guard(self, head_only: bool) -> bool:
        port = self.server.server_address[1]
        if not host_allowed(self.headers.get("Host"), port):
            self._send(403, b"forbidden host", "text/plain; charset=utf-8", head_only=head_only)
            return False
        return True

    def _need_login(self, head_only=False) -> str | None:
        srv = self.server
        if getattr(srv, "auth_required", True) and not dashboard_auth.load_admins(srv.admins_path):
            self._json(503, {"error": "no_admin", "message": "관리자 계정이 없습니다. 터미널에서 python scripts/dashboard_auth.py add 아이디"}, head_only=head_only)
            return None
        u = self._user()
        if not u:
            self._json(401, {"error": "login_required"}, head_only=head_only)
        return u

    # ---- GET
    def _handle(self, head_only: bool):
        if not self._guard(head_only):
            return
        parts = urlsplit(self.path)
        path = parts.path
        q = dict(kv.split("=", 1) for kv in parts.query.split("&") if "=" in kv)
        if path in STATIC_FILES:
            fname, ctype = STATIC_FILES[path]
            try:
                body = (WEB / fname).read_bytes()
            except OSError:
                return self._send(404, b"not found", "text/plain; charset=utf-8", head_only=head_only)
            return self._send(200, body, ctype, head_only=head_only)
        if path == "/healthz":
            return self._send(200, b"ok", "text/plain; charset=utf-8", head_only=head_only)
        if path == "/favicon.ico":
            return self._send(204, b"", "image/x-icon", head_only=True)
        if path == "/api/me":
            srv = self.server
            has_admin = bool(dashboard_auth.load_admins(srv.admins_path)) or not getattr(srv, "auth_required", True)
            u = self._user()
            return self._json(200, {"user": u, "label": web_control.role_label(u) if u else None, "has_admin": has_admin}, head_only=head_only)
        if not path.startswith("/api/"):
            return self._send(404, b"not found", "text/plain; charset=utf-8", head_only=head_only)
        if self._need_login(head_only) is None:
            return
        view = "live" if q.get("view") == "live" else "paper"
        if path == "/api/snapshot":
            etag = f'"{full_version()}-{view}"'
            if self.headers.get("If-None-Match") == etag:
                return self._send(304, b"", "application/json", {"ETag": etag}, head_only=True)
            snap = build_snapshot(view)
            snap["status"] = build_status()
            snap["talk"] = build_talk()
            snap["version"] = full_version()
            return self._json(200, snap, {"ETag": etag}, head_only)
        if path == "/api/market_home":
            return self._json(200, home_view.build_home(DATA, q.get("country", "all"), q.get("kind", "tamount"), q.get("duration", "realtime")), head_only=head_only)
        if path == "/api/market_stock":
            r = home_view.build_stock(DATA, q.get("symbol", ""))
            return self._json(200 if r else 400, r or {"error": "bad_symbol"}, head_only=head_only)
        if path == "/api/tickers":
            return self._json(200, build_tickers(view), head_only=head_only)
        if path == "/api/chart":
            r = build_chart(q.get("symbol", ""), q.get("tf", "d"), view)
            return self._json(200 if r else 400, r or {"error": "bad_symbol"}, head_only=head_only)
        if path == "/api/book":
            r = build_book(q.get("symbol", ""))
            return self._json(200 if r else 400, r or {"error": "bad_symbol"}, head_only=head_only)
        if path == "/api/news":
            return self._json(200, build_news(q.get("symbol")), head_only=head_only)
        if path == "/api/performance":
            return self._json(200, insights.performance(active_state(view)), head_only=head_only)
        if path == "/api/usage":
            usage_board.refresh_if_stale()
            return self._json(200, read_usage(), head_only=head_only)
        if path == "/api/org":
            usage_board.refresh_if_stale()
            return self._json(200, org_chart.build(AGENTS, DATA), head_only=head_only)
        if path == "/api/research":
            return self._json(200, research_view.build(ROOT), head_only=head_only)
        if path == "/api/system":
            out = insights.system(DATA)
            auto = scheduler.config()
            out["auto"] = {"enabled": auto["enabled"], "next": scheduler.next_run(), "last": auto["last_result"], "last_date": auto["last_date"]}
            return self._json(200, out, head_only=head_only)
        if path == "/api/journal":
            return self._json(200, build_journal(q.get("date")), head_only=head_only)
        if path == "/api/journal.xlsx":
            date = build_journal(q.get("date"))["date"]
            body = trade_journal.build_xlsx(date, active_state(view) or {"cash_usd": 0, "positions": {}})
            return self._send(200, body, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                              {"Content-Disposition": f'attachment; filename="trade_journal_{date}.xlsx"'}, head_only=head_only)
        if path == "/api/futures":
            return self._json(200, build_futures(view), head_only=head_only)
        if path == "/api/telemetry":
            return self._json(200, build_telemetry(), head_only=head_only)
        if path == "/api/reports":
            return self._json(200, {"reports": list_reports()}, head_only=head_only)
        if path == "/api/report":
            from urllib.parse import unquote
            rp = resolve_report(unquote(q.get("name", "")))
            if rp is None:
                return self._json(404, {"error": "not_found"}, head_only=head_only)
            try:
                if rp.stat().st_size > MAX_REPORT_BYTES:
                    return self._json(413, {"error": "too_large"}, head_only=head_only)
                body = rp.read_bytes()
            except OSError:
                return self._json(404, {"error": "not_found"}, head_only=head_only)
            extra = {"Content-Security-Policy": "default-src 'none'; sandbox", "X-Content-Type-Options": "nosniff"}
            if rp.suffix == ".xlsx":
                extra["Content-Disposition"] = f'attachment; filename="{rp.name}"'
            elif q.get("download") == "1":
                extra["Content-Disposition"] = f'attachment; filename="{rp.name}"'
            return self._send(200, body, REPORT_TYPES[rp.suffix], extra, head_only=head_only)
        if path == "/api/report_preview":
            from urllib.parse import unquote
            rp = resolve_preview(unquote(q.get("name", "")))
            if rp is None:
                return self._json(404, {"error": "not_found"}, head_only=head_only)
            try:
                if rp.stat().st_size > MAX_REPORT_BYTES:
                    return self._json(413, {"error": "too_large"}, head_only=head_only)
                body = rp.read_bytes()
            except OSError:
                return self._json(404, {"error": "not_found"}, head_only=head_only)
            extra = {"Content-Security-Policy": PREVIEW_CSP, "X-Frame-Options": "SAMEORIGIN", "X-Content-Type-Options": "nosniff"}
            return self._send(200, body, "text/html; charset=utf-8", extra, head_only=head_only)
        if path == "/api/doctor":
            return self._json(200, build_doctor(), head_only=head_only)
        if path == "/api/pods":
            return self._json(200, build_pods(), head_only=head_only)
        if path == "/api/job":
            return self._json(200, web_control.job_status(), head_only=head_only)
        return self._json(404, {"error": "not_found"}, head_only=head_only)

    def do_GET(self):
        self._handle(False)

    def do_HEAD(self):
        self._handle(True)

    # ---- POST (로그인/로그아웃/focus 만)
    def do_POST(self):
        if not self._guard(False):
            return
        path = urlsplit(self.path).path
        if path not in WRITE_PATHS:
            return self._send(405, b"read-only dashboard", "text/plain; charset=utf-8", {"Allow": "GET, HEAD"})
        host = (self.headers.get("Host") or "").lower()
        origin = self.headers.get("Origin")
        if "1" not in (self.headers.get("X-QTA"), self.headers.get("X-Swarm")) or (origin and urlsplit(origin).netloc.lower() != host):
            return self._json(403, {"error": "csrf"})
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            n = -1
        if n < 0 or n > MAX_BODY:
            return self._json(413, {"error": "too_large"})
        try:
            body = json.loads(self.rfile.read(n) or b"{}")
            if not isinstance(body, dict):
                raise ValueError
        except ValueError:
            return self._json(400, {"error": "bad_json"})
        srv = self.server
        if path == "/api/login":
            user, pw = str(body.get("user", ""))[:40], str(body.get("password", ""))[:200]
            wait = srv.sessions.locked(self._ip(), user)
            if wait:
                return self._json(429, {"error": "locked", "retry_after": wait})
            if dashboard_auth.verify(user, pw, srv.admins_path):
                tok = srv.sessions.login_ok(self._ip(), user)
                return self._json(200, {"user": user.strip().lower(), "label": web_control.role_label(user.strip())}, self._cookie(tok, dashboard_auth.SESSION_ABS))
            srv.sessions.fail(self._ip(), user)
            return self._json(401, {"error": "bad_credentials"})
        if path == "/api/logout":
            srv.sessions.logout(self._token())
            return self._json(200, {"ok": True}, self._cookie("", 0))
        user = self._need_login()
        if user is None:
            return
        if path == "/api/command":
            try:
                msg = web_control.run(str(body.get("action", "")), body, user)
            except web_control.Refused as e:
                return self._json(409, {"ok": False, "message": str(e)})
            except Exception as e:  # noqa: BLE001
                return self._json(500, {"ok": False, "message": f"명령 실패: {type(e).__name__}"})
            return self._json(200, {"ok": True, "message": msg[:2000]})
        sym = valid_symbol(body.get("symbol"))
        if not sym:
            return self._json(400, {"error": "bad_symbol"})
        known = {t["symbol"] for t in build_tickers(body.get("view", "paper"))["tickers"]} | modes.all_known_symbols() | home_view.known_symbols(DATA)
        if sym not in known:
            return self._json(400, {"error": "unknown_symbol"})
        prev = (_read_path(DATA / "focus.json") or {}).get("recent") or {}
        recent = dict(sorted({**prev, sym: time.time()}.items(), key=lambda kv: -kv[1])[:5])
        common.save_json(DATA / "focus.json", {"symbol": sym, "recent": recent, "by": self._user(),
                                               "ts": datetime.now().isoformat(timespec="seconds")})
        return self._json(200, {"focus": sym})

    do_PUT = do_DELETE = do_PATCH = do_OPTIONS = lambda self: self._send(405, b"method not allowed", "text/plain; charset=utf-8", {"Allow": "GET, HEAD, POST"})


def make_server(port: int = DEFAULT_PORT, auth_required: bool = True, admins_path: Path | None = None) -> ThreadingHTTPServer:
    ThreadingHTTPServer.allow_reuse_address = True
    srv = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    srv.auth_required = auth_required
    srv.admins_path = admins_path
    srv.sessions = dashboard_auth.Sessions(stamp=lambda u: dashboard_auth.stamp(u, admins_path))
    return srv


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Quant Trade Agent v2 (관리자 전용 관측 대시보드)")
    ap.add_argument("--port", type=int, default=DEFAULT_PORT)
    ap.add_argument("--no-login", action="store_true", help="이 맥에서 직접 연 접속은 로그인 생략 (프록시·원격은 계속 로그인)")
    ap.add_argument("--open", action="store_true", help="브라우저 자동 열기")
    args = ap.parse_args(argv)
    try:
        from web_api import app as web
    except ImportError as e:
        print(f"웹 서버 패키지가 없습니다({e.name}). 실행하세요: .venv/bin/python -m pip install -r requirements.txt")
        return 1
    try:
        sock = web.bind(args.port)
    except OSError as e:
        print(f"포트 {args.port} 를 열 수 없습니다: {e}\n다른 포트로 실행하세요: python scripts/dashboard.py --port 8502")
        return 1
    if not dashboard_auth.load_admins():
        print("관리자 계정이 아직 없습니다. 다른 터미널에서: python scripts/dashboard_auth.py add 아이디")
    url = f"http://127.0.0.1:{args.port}"
    print(f"Quant Trade Agent 가 열렸습니다 → {url}  (로그인 필요 · 직접 주문 입력 없음 · 끄려면 Ctrl+C)", flush=True)
    if args.open:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        web.make_uvicorn(web.create_app(auth_required=not args.no_login)).run(sockets=[sock])
    except KeyboardInterrupt:
        print("\n종료합니다.")
    finally:
        sock.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
