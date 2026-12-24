"""사이트 '조직도' 창의 내용. 모델 이름은 부를 때마다 실제 설정에서 읽는다 (바꾸면 바로 반영).

- Claude Code: .claude/agents/*.md 의 model, 조율자는 web_control.CHIEF_MODEL→CHIEF_FALLBACK, 서류직원은 handover.CLERK_MODEL
- 코덱스: 코덱스가 알려준 기본 모델(usage_board) 또는 마지막 실행 때의 모델
- 안티그래비티: 남은 토큰에 따라 translator 가 고르는 모델 (Pro 결제됨, 서류·번역)
- Gemini: gemini_client.model_for (GEMINI_MODEL_PRO/FLASH 가 있으면 그 값)
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import cognitive_nodes  # noqa: E402
import common  # noqa: E402
import antigravity_team  # noqa: E402
import gemini_client  # noqa: E402
import gemini_role  # noqa: E402
from common import solo_claude  # noqa: E402

SOLO_OFF = "사용 안 함 (Claude 전용)"
import handover  # noqa: E402
import translator  # noqa: E402
import web_control  # noqa: E402
from common import ROOT, load_json  # noqa: E402

PRETTY = {"fable": "Fable", "opus": "Opus", "sonnet": "Sonnet", "haiku": "Haiku"}
EXTRA_NAMES = {"21": "종목 감시원", "22": "기사 서류직원 (안티그래비티 대체)", "23": "게시글 서류직원 (안티그래비티 대체)",
               "24": "일정 서류직원 (코덱스·안티그래비티 대체)", "25": "링크 서류직원 (코덱스·안티그래비티 대체)"}
GROUPS = (("총괄", ("00",)), ("분석팀", ("01", "02", "03", "04")), ("토론·투표", ("05", "06", "07", "08", "09", "10")),
          ("결정·집행·보고", ("11", "12", "18", "19", "20")), ("개발 점검", ("13", "14", "15", "16", "17")),
          ("감시 (보유 종목마다)", ("21",)), ("서류 대체 근무 (평소 대기)", ("22", "23", "24", "25")))
CLERKS = (("calendar-clerk", "일정·공시 목록"), ("link-clerk", "원문 링크 찾기"))
GEMINI_JOBS = (("flash", "뉴스 제목 한국어 번역"), ("pro", "거시·가설 분석, 교차 반증"))


def versions(data: Path) -> dict:
    return (load_json(data / "usage_board.json", {}) or {}).get("claude_models") or {}


def pretty(model: str, known: dict | None = None) -> str:
    """별칭은 확인한 버전 이름으로, 전체 모델 ID 는 읽기 좋게 (claude-sonnet-4-6 → Claude Sonnet 4.6)."""
    if model in PRETTY:
        return (known or {}).get(model) or f"{PRETTY[model]} (버전 확인 중)"
    words, numbers, out = str(model).split("-"), [], []
    for w in words:
        if w.isdigit() or re.fullmatch(r"\d+\.\d+", w):
            numbers.append(w)
            continue
        if numbers:
            out.append(".".join(numbers))
            numbers = []
        if w not in ("low", "medium", "high", "xhigh", "thinking"):
            out.append("GPT" if w == "gpt" else w.capitalize())
    if numbers:
        out.append(".".join(numbers))
    return " ".join(out) or str(model)


def agent_model(agent_id: str, folder: Path | None = None) -> str | None:
    for path in (folder or ROOT / ".claude" / "agents").glob(f"{agent_id}_*.md"):
        m = re.search(r"^model:\s*([\w.\-]+)", path.read_text(encoding="utf-8").split("---")[1], re.M)
        return m.group(1) if m else None
    return None


def shown_model(agent_id: str, folder: Path | None = None, known: dict | None = None) -> str:
    if agent_id == "00":
        return f"{pretty(web_control.CHIEF_MODEL, known)}, 크레딧 없으면 {pretty(web_control.CHIEF_FALLBACK, known)}"
    if agent_id in ("22", "23", "24", "25"):
        return pretty(handover.CLERK_MODEL, known)
    model = agent_model(agent_id, folder)
    if model and agent_id in gemini_role.ALLOWED and gemini_role.enabled():
        return f"{pretty(antigravity_team.TOP_MODEL)}, 실패하면 {pretty(model, known)}"
    return pretty(model, known) if model else "확인 불가"


def codex_model(data: Path) -> str:
    if solo_claude():
        return SOLO_OFF
    return (load_json(data / "usage_board.json", {}) or {}).get("codex_model") or \
           (load_json(data / "codex_state.json", {}) or {}).get("model") or "확인 중"


def gemini_model(tier: str) -> str:
    if solo_claude():
        return SOLO_OFF
    if tier == "pro" and antigravity_team.agy_binary():
        return pretty(antigravity_team.TOP_MODEL) + " (안티그래비티)"
    name = pretty(gemini_client.model_for(tier))
    return name if gemini_client.available() else f"{name} (키 없음, Claude 가 대신)"


def translator_model(data: Path) -> str:
    """translator.pick_model 과 같은 순서를 화면에 보이는 남은 양으로 판단한다."""
    tools = {t.get("key"): t for t in (load_json(data / "usage_board.json", {}) or {}).get("tools", [])}
    windows = (tools.get("antigravity") or {}).get("windows") or []

    def left(prefix):
        values = [w["left"] for w in windows if str(w.get("label", "")).startswith(prefix)]
        return min(values) if values else None
    gemini, shared = left("Gemini"), left("Claude")
    if gemini is None or gemini >= handover.LOW_PCT:
        return translator.GEMINI
    if shared is None or shared >= handover.LOW_PCT:
        return translator.SHARED
    return f"{pretty('haiku', versions(data))}, Claude Code 가 대신"


def build(agents: list[dict], data: Path | None = None, folder: Path | None = None) -> dict:
    data = data or common.DATA
    names = {a["id"]: a.get("role") or a.get("name") for a in agents} | EXTRA_NAMES
    known = versions(data)
    claude = [{"team": team, "members": [{"id": i, "name": names.get(i, i), "model": shown_model(i, folder, known),
                                          "node": cognitive_nodes.node(i)} for i in ids]}
              for team, ids in GROUPS]
    cx = codex_model(data)
    cx = pretty(cx) if cx != "확인 중" else cx
    return {"companies": [
        {"name": "Claude Code", "note": "투자팀 · 판단과 보고", "groups": claude},
        {"name": "코덱스", "note": "쉬운 서류만 (낮은 추론)", "groups": [
            {"team": "서류 2역할", "members": [{"id": "", "name": f"{role} · {job}", "model": cx} for role, job in CLERKS]}]},
        {"name": "안티그래비티", "note": "Pro · 기사·게시글 서류와 번역 (Claude 가 대신 가능)", "groups": [
            {"team": "서류·번역", "members": [
                {"id": "", "name": "news·community-clerk · 기사·게시글 옮겨 적기", "model": "Gemini Flash (Pro 한도 안)"},
                {"id": "", "name": "번역 서기 · 뉴스 제목 한국어 번역",
                 "model": translator_model(data) if " " in translator_model(data) else pretty(translator_model(data))}]}]},
        {"name": "Gemini", "note": "번역 · 분석 보조 (API)", "groups": [
            {"team": "Gemini API", "members": [{"id": "", "name": job, "model": gemini_model(tier)} for tier, job in GEMINI_JOBS]}]},
    ]}
