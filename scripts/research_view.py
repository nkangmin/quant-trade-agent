"""연구 현황 화면용 읽기 전용 요약. 파일이 없으면 '미작성'·증거 부족(HOLD)으로 정직하게 돌려준다.

읽는 곳: docs/quant_research/ (문서), docs/quant_research/verdict.json (판정·게이트),
data/research/hypotheses.json (가설 레지스트리), data/experiments.jsonl (시험 기록).
쓰기·주문·외부 호출은 하지 않는다.
"""
from __future__ import annotations

import json
from pathlib import Path

VERDICTS = ("READY_FOR_PAPER_RESEARCH", "HOLD", "REJECTED")
STATUSES = ("PASS", "HOLD", "REJECTED", "INSUFFICIENT_EVIDENCE", "UNVERIFIED")

DOCS = [
    ("system_map", "시스템 지도", "시스템·데이터·주문 경로, 신뢰 경계"),
    ("audit_findings", "감사 결과", "누수·체결·안전 우회 등 발견 사항"),
    ("literature_map", "문헌 지도", "논문별 수식·가정·채택 여부"),
    ("research_protocol", "연구 규약", "사전 등록·분할·비용·통계 게이트"),
    ("validation_report", "검증 보고서", "재현 명령·음성 결과·비용 민감도"),
    ("operations_runbook", "운영 지침서", "모의 운영·정지·복구·롤백"),
]

GATES = [
    ("lineage", "데이터 계보·시점", "feature 가 의사결정 시점에 이용 가능했는가, 상장폐지·기업행위 포함"),
    ("holdout", "홀드아웃 봉인", "마지막 구간을 개발 중 보지 않았는가, 무작위 분할 없음"),
    ("multitest", "다중검정 보정", "시도 전체 기록, DSR·PBO·SPA 등 목적 분리"),
    ("cost", "비용·체결 현실성", "수수료·스프레드·슬리피지·용량, 낙관/불리 범위"),
    ("repro", "독립 재현", "동결 코드·설정·데이터 해시로 검증관이 재실행"),
    ("risk", "위험 한도 불변", "결정론적 한도(-3%, CVaR 등)는 그대로, 에이전트가 번복 불가"),
]

ROLES = [
    ("연구 디렉터", "가설 레지스트리·게이트 기록. 다수결로 진실을 정하지 않음"),
    ("데이터 계보 감사관", "수집·가용 시점, 상장폐지·기업행위 점검"),
    ("알파 가설 연구자", "경제적 메커니즘별 가설 사전 등록"),
    ("문헌·수학 검증관", "원문과 수식·가정 대조, 단위 테스트 제시"),
    ("백테스트 엔지니어", "신호와 체결 분리, 지연·부분체결·비용 모델"),
    ("통계 검증관", "동결본으로 재현, 선택 편향·자기상관 감사"),
    ("포트폴리오·팩터", "노출·상관·회전율, 단순 기준선과 비교"),
    ("리스크 통제", "불변 한도 테스트. 수치 변경 금지"),
    ("실행·TCA", "실제 수집된 호가·체결로만 비용 평가"),
    ("레드팀", "미래참조·유니버스 편향·중복주문을 공격적으로 재현"),
    ("운영/SRE", "장애·재시작·낡은 시세·휴장 시 안전 상태"),
    ("통합·기록", "승인된 명세만 반영, 해시·실험 ID·실패 기록"),
]

# 조사 시작점(자동 채택 목록이 아님). 전문 대조 전이므로 모두 '미확인'.
LITERATURE = [
    ("Markowitz (1952) Portfolio Selection", "평균-분산 기준선", "https://finance.martinsewell.com/capm/Markowitz1952.pdf"),
    ("Fama & French (1993) Common Risk Factors", "팩터 위험 귀속", "https://r.jordan.im/download/investing/fama1993.pdf"),
    ("Ledoit & Wolf (2004) Shrunk Covariance", "공분산 축소", "https://perso.ens-lyon.fr/patrick.flandrin/LedoitWolf_JMA2004.pdf"),
    ("Moreira & Muir (2017) Volatility Managed Portfolios", "변동성 타게팅", "https://amoreira2.github.io/alan-moreira.github.io/VolPortfolios_published.pdf"),
    ("Kelly (1956) Information Rate", "켈리 기준(분수 적용만)", "https://www.princeton.edu/~wbialek/rome/refs/kelly_56.pdf"),
    ("Rockafellar & Uryasev (2000) CVaR", "꼬리 손실 최적화", "https://sites.math.washington.edu/~rtr/papers/rtr179-CVaR1.pdf"),
    ("Almgren & Chriss (2001) Optimal Execution", "실행 비용-위험", "https://www.math.nyu.edu/~almgren/papers/optliq.pdf"),
    ("Bailey et al. Probability of Backtest Overfitting", "PBO/CSCV", "https://papers.ssrn.com/sol3/papers.cfm?abstract_id=2326253"),
    ("Bailey & López de Prado Deflated Sharpe Ratio", "다중시도 샤프 보정", "https://davidhbailey.com/dhbpapers/deflated-sharpe.pdf"),
    ("Harvey, Liu & Zhu (2016) Cross-Section", "다중검정과 팩터", "https://academic.oup.com/rfs/article/29/1/5/1843824"),
    ("Lo (2002) Statistics of Sharpe Ratios", "자기상관 고려 샤프", "https://www.tandfonline.com/doi/abs/10.2469/faj.v58.n4.2453"),
    ("White (2000) Reality Check", "데이터 스누핑 검정", "https://onlinelibrary.wiley.com/doi/abs/10.1111/1468-0262.00152"),
    ("FINRA Notice 15-09", "알고리즘 거래 통제(참고)", "https://www.finra.org/sites/default/files/notice_doc_file_ref/Notice_Regulatory_15-09.pdf"),
]


def _clip(v, n: int) -> str:
    return str(v if v is not None else "")[:n]


def _read_json(p: Path):
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


_LOWER_STATUS = {"proposed": "HOLD", "specified": "HOLD", "lookahead_tested": "HOLD", "gauntlet": "HOLD", "shadow": "HOLD",
                 "scorecard": "HOLD", "promoted_paper": "PASS", "rejected": "REJECTED"}


def _status(v) -> str:
    if not isinstance(v, str):
        return "HOLD"
    s = v.strip()
    return s.upper() if s.upper() in STATUSES else _LOWER_STATUS.get(s.lower(), "HOLD")


def _gauntlet_text(h: dict) -> str:
    g = h.get("gauntlet")
    if not isinstance(g, dict):
        return ""
    t = "통과" if g.get("passed") else "탈락"
    r = g.get("reasons")
    return t + (": " + ", ".join(str(x) for x in r) if r else "")


def _doc_row(qdir: Path, key: str, title: str, about: str) -> dict:
    hits = sorted(qdir.glob(f"{key}*.md")) if qdir.is_dir() else []
    if not hits:
        return {"key": key, "title": title, "about": about, "exists": False, "mtime": None, "file": None}
    p = hits[-1]   # 날짜·버전이 붙은 새 문서가 뒤에 온다
    return {"key": key, "title": title, "about": about, "exists": True, "mtime": int(p.stat().st_mtime), "file": p.name}


def _num(v):
    """화면용 숫자: 유한한 float 만, 나머지는 None."""
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return round(f, 4) if f == f and abs(f) != float("inf") else None


ALPHA_LAB_FILES = (("v3", "alpha_lab_v3_result.json"),)   # V2 결과(5개 모두 기각)는 과거 기록이라 표에 섞지 않는다


def alpha_lab(root: Path) -> dict:
    """알파 랩 V3 결과 표. 결과 파일이 없으면 '미실행'."""
    for ver, name in ALPHA_LAB_FILES:
        doc = _read_json(root / "data" / "research" / name)
        if isinstance(doc, dict):
            break
    else:
        return {"ran": False, "label": "미실행", "version": None, "ts": None, "rows": [], "limitations": []}
    hs = doc.get("hypotheses")
    items = list(hs.values()) if isinstance(hs, dict) else (hs if isinstance(hs, list) else [])
    rows = []
    for h in items[:60]:
        if not isinstance(h, dict):
            continue
        net = ((h.get("primary_stats") or {}).get("net_1x") or {}) if isinstance(h.get("primary_stats"), dict) else {}
        cp = h.get("cpcv_excess_tbill") or h.get("cpcv")
        cp = cp if isinstance(cp, dict) else {}
        info = h.get("info") if isinstance(h.get("info"), dict) else {}
        g = h.get("gauntlet") if isinstance(h.get("gauntlet"), dict) else {}
        reused = bool(g.get("reused_previous") or h.get("holdout_reused") or h.get("holdout_reuse"))
        reasons = g.get("reasons") if isinstance(g.get("reasons"), list) else []
        rows.append({"id": _clip(h.get("hid") or h.get("id"), 20), "name": _clip(h.get("name") or h.get("statement"), 80),
                     "cagr": _num(net.get("cagr")), "sharpe": _num(net.get("sharpe")), "mdd": _num(net.get("mdd")),
                     "cpcv_sharpe": _num(cp.get("path_sharpe_mean")),
                     "passed": bool(g.get("passed")) if g else None,
                     "reasons": _clip(", ".join(str(x) for x in reasons), 160),
                     "n_trials": int(_num(g.get("n_trials")) or 0), "holdout_reused": reused,
                     "note": _clip(h.get("reason") or info.get("note") or h.get("note"), 120)})
    lim = doc.get("limitations") if isinstance(doc.get("limitations"), list) else []
    return {"ran": True, "label": "실행됨", "version": ver, "ts": _clip(doc.get("ts"), 40) or None, "rows": rows,
            "limitations": [_clip(x, 200) for x in lim[:10]]}


def build(root: Path) -> dict:
    qdir = root / "docs" / "quant_research"
    v = _read_json(qdir / "verdict.json") or {}
    declared = v.get("verdict")
    declared = declared.strip().upper() if isinstance(declared, str) else None
    docs = [_doc_row(qdir, *d) for d in DOCS]
    cards = (qdir / "model_cards")
    n_cards = len(list(cards.glob("*.md"))) if cards.is_dir() else 0
    missing = [d["title"] for d in docs if not d["exists"]]
    # 증거가 부족하면 선언값과 무관하게 HOLD. READY 는 필수 문서가 모두 있을 때만 인정한다.
    if declared in VERDICTS and not (declared == "READY_FOR_PAPER_RESEARCH" and missing):
        verdict, reason = declared, _clip(v.get("reason"), 300)
    else:
        verdict = "HOLD"
        reason = f"검증 문서 {len(missing)}개 미작성 — 증거 부족" if missing else "판정 기록 없음"
    gate_in = v.get("gates") if isinstance(v.get("gates"), dict) else {}
    gates = [{"key": k, "name": n, "about": a, "status": _status(gate_in.get(k) or "UNVERIFIED")} for k, n, a in GATES]

    hyp_raw = _read_json(root / "data" / "research" / "hypotheses.json")
    hyps = []
    for h in (hyp_raw if isinstance(hyp_raw, list) else [])[:50]:
        if isinstance(h, dict):
            hyps.append({"id": _clip(h.get("id"), 40), "name": _clip(h.get("name") or h.get("statement"), 80),
                         "mechanism": _clip(h.get("mechanism") or (f"[{h.get('source')}] {h.get('stage') or h.get('status')}" if h.get("source") else ""), 160),
                         "status": _status(h.get("status")), "net": _clip(h.get("net") or _gauntlet_text(h), 80), "reason": _clip(h.get("reason"), 160)})

    runs = tried = passed = 0
    try:
        for ln in (root / "data" / "experiments.jsonl").read_text(encoding="utf-8").splitlines():
            try:
                r = json.loads(ln)
            except ValueError:
                continue
            runs += 1
            tried += int(r.get("tried") or 0)
            passed += len(r.get("passed") or [])
    except OSError:
        pass
    return {"verdict": verdict, "reason": reason, "declared": declared if declared in VERDICTS else None,
            "verdict_ts": _clip(v.get("ts"), 40) or None, "docs": docs, "model_cards": n_cards, "gates": gates,
            "hypotheses": hyps, "trials": {"runs": runs, "tried": tried, "passed": passed},
            "alpha_lab": alpha_lab(root),
            "roles": [{"name": n, "duty": d} for n, d in ROLES],
            "literature": [{"title": t, "use": u, "url": url, "checked": False} for t, u, url in LITERATURE],
            "notes": ["백테스트 결과는 미래 수익의 증명이 아닙니다.", "AI 에이전트는 주문 권한이 없고, 실전 승인은 터미널·텔레그램에서만 합니다.",
                      "통과·실패 시도 모두 기록해 다중검정 부담을 추적합니다."]}
