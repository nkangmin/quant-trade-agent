---
name: "source-command-stop"
description: "오늘의 투자를 멈춘다 (대기 중단, 자동 집행 해제, 대시보드·수집기 종료)"
---

# source-command-stop

Use this skill when the user asks to run the migrated source command `stop`.

## Command Template

1. `python scripts/arm_live.py --disarm` 으로 실전 자동 집행을 해제한다.
2. `python -c "open('data/stop.flag','w').write('stop')"` 로 대기 중인 라운드를 멈춘다.
3. `python scripts/services.py stop` 으로 대시보드와 수집기를 끈다 (텔레그램 킬스위치 리스너는 계속 켜 둔다).
4. 보유 종목은 그대로 둔다. 전량 청산이 필요하면 사용자가 텔레그램 `/panic_sell` 을 보낸다고 안내한다.
5. 결과를 2줄로 알린다.
