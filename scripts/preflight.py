"""/start 가 가장 먼저 실행하는 하루 준비 스크립트. 사용자에게 보여줄 요약만 출력한다(키 값은 절대 출력하지 않는다).

  python scripts/preflight.py [--mode beast|scalp|long]

하는 일: 모드 확정·브리프 작성 → 서비스 기동 → 시장 데이터·종목 선별·차트 캔들·차트분석·뉴스 수집 → 대화 로그 초기화.
각 단계는 독립적이라 하나가 실패해도 나머지를 계속하고, 실패는 요약에 정직하게 적는다.
종료코드: 0 진행 가능 / 3 진행 불가(긴급정지, 휴장 등)
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import log_step  # noqa: E402
import modes  # noqa: E402
from common import DATA, ROOT, is_paper, load_env, load_state  # noqa: E402
from safety import LiveLimits, live_autonomy_status, market_open_local  # noqa: E402


def run_step(name: str, args: list[str], timeout: int = 240) -> tuple[bool, str]:
    try:
        r = subprocess.run([sys.executable, str(ROOT / "scripts" / args[0]), *args[1:]], cwd=str(ROOT), capture_output=True,
                           text=True, timeout=timeout)
        return r.returncode == 0, (r.stdout + r.stderr).strip().splitlines()[-1:][0] if (r.stdout + r.stderr).strip() else ""
    except (subprocess.SubprocessError, OSError) as e:
        return False, str(e)[:100]


def main(argv=None, runner=run_step) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode")
    a = ap.parse_args(argv)
    load_env()
    lines, blocked = [], None
    if a.mode:
        try:
            modes.set_mode(a.mode)
        except ValueError as e:
            print(e)
            return 2
    mode = modes.get_mode()
    modes.write_brief(mode)
    c = modes.MODES[mode]
    lines.append(f"모드: {c['ko']} ({mode}) · 자금 배분 {int(modes.alloc(mode) * 100)}%")
    paper = is_paper()
    lines.append("장부: " + ("모의투자(가상체결)" if paper else "실전(실제 주문)"))
    if not paper:
        lim = LiveLimits.from_env(mode)
        lines.append(f"실전 투입금 상한 ${lim.capital:,.0f}" if lim.capital > 0 else "실전 투입금(LIVE_MAX_CAPITAL_USD) 없음 → 주문 차단됨")
        ok, why = live_autonomy_status(mode)
        lines.append("자동 집행: 켜짐(오늘 무장됨)" if ok else f"자동 집행: 꺼짐 ({why})")
    st = load_state()
    if st.get("emergency_halt"):
        blocked = "긴급정지 상태입니다. 텔레그램 /resume 으로 해제해야 진행합니다."
    import session
    if session.halted_today():
        blocked = "오늘은 손실 차단기가 작동했습니다. 만회 매매를 하지 않고 다음 거래일에 시작합니다."
    op, why = market_open_local()
    lines.append(f"장 상태: {why}" + ("" if op else " (장 시작까지 대기하거나 모의로 연습)"))
    log_step.stage("하루 준비 중")
    for name, args in [("서비스", ["services.py", "start"]), ("시장 데이터", ["fetch_market_data.py"]),
                       ("공개 자료(VIX·공매도·거래정지)", ["free_data.py"]),
                       ("뉴스·커뮤니티", ["news_feed.py"]),
                       ("종목 선별", ["screener.py"] if mode != "long" else None),
                       ("캔들·차트분석", ["market_feed.py", "--once", "--no-book"]),
                       ("모드 엔진", [{"beast": "intraday.py", "scalp": "engine_swing.py", "long": "engine_long.py"}[mode], "scan"])]:
        if args is None:
            continue
        ok, tail = runner(name, args)
        lines.append(f"{'✓' if ok else '✗'} {name}" + ("" if ok else f" 실패: {tail[:80]}"))
    log_step.save_json(log_step.CHAT, [])
    try:
        (DATA / "stop.flag").unlink()
    except OSError:
        pass
    from common import load_json
    log_step.new_cycle((load_json(DATA / "market_meta.json", {}) or {}).get("data_source"))
    lines.append("읽을 파일: data/mode_brief.md, data/today_market.md, data/ta_report.md, data/news_digest.md")
    lines.append("대시보드: 로그인 후 http://127.0.0.1:8501 (원격 주소는 docs/REMOTE_ACCESS.md)")
    if blocked:
        lines.append("⛔ " + blocked)
        log_step.stage("대기: " + blocked)
    else:
        log_step.stage("분석 시작 준비 완료")
    print("\n".join(lines))
    return 3 if blocked else 0


if __name__ == "__main__":
    raise SystemExit(main())
