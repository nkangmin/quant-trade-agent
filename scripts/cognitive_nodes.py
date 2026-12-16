"""V4 기능 노드 명세(00~25). 에이전트 번호는 그대로 두고 '하는 일' 이름을 붙인다.

대시보드의 기존 AGENTS 키(id·name·role 등)는 바꾸지 않는다. 플레이북(mode_playbook)이 이 이름을 쓴다.
어느 노드도 리스크 계산기의 VETO 를 번복하거나 주문 수량을 코드 밖에서 확정하지 않는다.
"""
from __future__ import annotations

# 번호: (이름, 팀, 하는 일, 입력, 출력)
_SPECS = {
    "00": ("Meta-Orchestrator", "chief", "편성과 순서를 정하고 노드 출력을 모은다", "engine_plan", "지시"),
    "01": ("Fundamental-Factor Encoder", "analysis", "실적·밸류·재무를 ANIP Belief 로 부호화", "재무·공시", "ANIP Belief"),
    "02": ("Price-Action Encoder", "analysis", "추세·거래량·지지저항을 부호화", "일봉·분봉", "ANIP Belief"),
    "03": ("Macro-Regime Encoder", "analysis", "금리·변동성·국면을 부호화", "거시·VIX", "ANIP Belief"),
    "04": ("Sentiment-Event Encoder", "analysis", "뉴스·심리를 부호화(외부 글은 신뢰 불가)", "뉴스·커뮤니티", "ANIP Belief"),
    "05": ("Long-Thesis Generator", "debate", "매수 가설 생성", "Belief", "ANIP Belief"),
    "06": ("Adversarial Falsifier", "debate", "가설 반증", "Belief", "ANIP Belief"),
    "07": ("Value Prior", "debate", "가치 관점 사전확률", "Belief", "ANIP Belief"),
    "08": ("Cycle-Allocation Prior", "debate", "거시·자산배분 관점 사전확률", "Belief", "ANIP Belief"),
    "09": ("Growth Prior", "debate", "성장 관점 사전확률", "Belief", "ANIP Belief"),
    "10": ("Contrarian Prior", "debate", "역발상 관점 사전확률", "Belief", "ANIP Belief"),
    "11": ("Portfolio Allocator", "decide", "목표 비중·주문 제안", "융합 Belief", "proposal.json"),
    "12": ("Tail-Hedge Constructor", "decide", "하방 방어 제안", "국면·보유", "방어 배분"),
    "13": ("Backtest Verifier", "dev", "규칙을 과거 자료로 검증", "시세", "검증 결과"),
    "14": ("Overfit Auditor", "dev", "과최적화·편향 비판", "검증 결과", "지적 목록"),
    "15": ("Code-Contract Verifier", "dev", "테스트·계약 점검", "코드", "지적 목록"),
    "16": ("Security Auditor", "dev", "보안 감사", "코드·설정", "지적 목록"),
    "17": ("Token-Budget Optimizer", "dev", "토큰·지침 최적화", "사용량", "권고"),
    "18": ("Risk-Veto Gate", "decide", "리스크 코드 판정 확인·거부", "proposal.json", "APPROVED/VETO"),
    "19": ("Execution Router", "decide", "승인된 주문만 모의 집행", "APPROVED 주문", "체결 기록"),
    "20": ("Telemetry Reporter", "decide", "결과 보고", "장부·일지", "보고문"),
    "21": ("Position Sentinel", "watch", "보유 종목 감시", "data/watch", "청산 의견"),
    "22": ("News Ingestor", "backoffice", "기사 제목·링크 옮겨 적기", "웹 검색", "정해진 칸"),
    "23": ("Community Ingestor", "backoffice", "게시글 제목 옮겨 적기", "웹 검색", "정해진 칸"),
    "24": ("Calendar Ingestor", "backoffice", "일정 목록 정리", "웹 검색", "정해진 칸"),
    "25": ("Link Resolver", "backoffice", "원문 링크 확인", "웹 검색", "정해진 칸"),
}

NODES: dict[str, dict] = {i: {"id": i, "name": n, "team": t, "function": f, "input": src, "output": out}
                          for i, (n, t, f, src, out) in _SPECS.items()}


def node(agent_id) -> dict | None:
    return NODES.get(str(agent_id).zfill(2))


def name(agent_id) -> str:
    n = node(agent_id)
    return n["name"] if n else str(agent_id)
