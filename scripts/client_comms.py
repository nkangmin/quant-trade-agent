"""주인님께 올리는 텔레그램·보고서의 공통 문체와 서식. 결정론적 순수 파이썬."""
from datetime import datetime, timedelta, timezone

KST = timezone(timedelta(hours=9))
BRAND = "QUANT TRADE AGENT"
DIVIDER = "━" * 20
MISSING = "자료 없음"
STATUS = ("정상", "주의", "차단", "체결", "승인", "거부", "비상", "가동", "중지")
DISCLAIMER = "본 자료는 운용 기록이며 수익을 보장하지 않습니다."


def stamp(now=None):
    """기준시각 문자열. 시간대 없는 값은 KST 로 본다."""
    now = now or datetime.now(KST)
    if now.tzinfo:
        now = now.astimezone(KST)
    return now.strftime("%Y-%m-%d %H:%M KST")


def header(title, *, paper=True, pod=None, now=None):
    meta = [f"기준시각 {stamp(now)}", "모의 운용" if paper else "실전 운용"]
    if pod:
        meta.append(str(pod))
    return f"{BRAND} | {title}\n{DIVIDER}\n{' · '.join(meta)}"


def section(title, *items):
    """'■ 제목' 아래 '▸ 항목'. 빈 항목은 버린다."""
    return "\n".join([f"■ {title}"] + [f"▸ {i}" for i in items if i not in (None, "")])


def kv(*pairs):
    """('라벨', 값) 들을 '라벨 값 · 라벨 값' 한 줄로."""
    return " · ".join(f"{k} {MISSING if v is None else v}" for k, v in pairs)


def money(value, *, signed=False):
    if value is None:
        return MISSING
    value = float(value)
    sign = "-" if round(value, 2) < 0 else ("+" if signed and round(value, 2) > 0 else "")
    return f"{sign}${abs(value):,.2f}"


def pct(value, *, signed=True, digits=2):
    """value 는 퍼센트 단위(2.5 → +2.50%)."""
    if value is None:
        return MISSING
    value = round(float(value), digits) + 0.0
    return f"{value:+.{digits}f}%" if signed and value else f"{value:.{digits}f}%"


def status_tag(name):
    if name not in STATUS:
        raise ValueError(f"알 수 없는 상태: {name}")
    return f"[{name}]"


def disclaimer():
    return f"※ {DISCLAIMER}"


def render_period_telegram(m, *, now=None, min_days=60):
    """주간·월간 기관 브리핑. m 은 institutional_report 의 기간 보고(비율 단위). 없는 값은 '자료 없음'."""
    p = m.get("metrics") or {}
    n = p.get("n_days") or 0
    part = lambda key: None if p.get(key) is None else float(p[key]) * 100  # noqa: E731
    observed = len(m.get("regime_rows") or [])
    regime = f"{m.get('regime_transitions', 0)}회 (관측 {observed}일)" if observed else MISSING
    sample = (f"표본 경고: 거래일 {n}일(<{min_days}일)로 통계 지표는 참고용입니다." if n < min_days
              else f"거래일 {n}일 표본 기준입니다.")
    title = m.get("title") or ("월간 서한" if m.get("kind") == "monthly" else "주간 메모")
    return compose(
        header(title, paper=m.get("book") != "실전", now=now),
        "주인님, 기간 운용 결과를 위험부터 보고드립니다.",
        section("기간 성과", f"기간 수익률 {pct(part('cum'))}", f"최대 낙폭(MDD) {pct(part('mdd'))}",
                f"연율 변동성 {pct(part('vol'), signed=False)}", f"국면 전환 {regime}"),
        section("표본·거버넌스", sample, "상세 내역은 첨부를 확인해 주십시오."),
        disclaimer())


def compose(*blocks):
    """빈 블록을 빼고 한 줄 띄워 잇는다."""
    return "\n\n".join(b for b in blocks if b)
