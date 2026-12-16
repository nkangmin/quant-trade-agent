# 대시보드 API (V6, FastAPI)

`127.0.0.1:8501` (밖에서는 Tailscale serve 주소). 화면·Swift 앱 공통 계약.

## 공통 규칙
- 인증: 쿠키 `qta_session` (HttpOnly, SameSite=Lax, https 면 Secure). 무활동 12시간 / 최대 24시간. `/healthz`·`/api/me`·로그인·로그아웃·정적 파일 말고는 로그인 필요.
- 모든 POST: 헤더 `X-Swarm: 1`, `Origin` 이 있으면 Host 와 같아야 함, JSON 객체 2048바이트 이내.
- 오류: `{error}` — 400 `bad_symbol|bad_json`, 401 `login_required|bad_credentials`, 403 `csrf`(Host 거부는 평문), 404 `not_found`, 413 `too_large`, 429 `locked`+`retry_after`, 503 `no_admin|too_many_streams`.
- `view=paper|live` (기본 paper). `symbol` 은 `^[A-Z][A-Z0-9.\-]{0,5}$`.
- 응답 JSON 에서 비밀로 보이는 필드 이름(KEY/TOKEN/SECRET/PASSWORD/CREDENTIAL)은 지운다. 자료 파일이 없으면 200 + 빈 값.

## GET
| 경로 | 최상위 키 |
|---|---|
| `/healthz` | 평문 `ok` |
| `/api/me` | `user, label, has_admin` |
| `/api/snapshot?view` (ETag/304) | `version, server_time, view, agents, pipeline, regime_ko, market, portfolio, proposal_orders, executions, lessons, messages, cycle, work, raw_steps, status, talk` |
| `/api/stream?view` | SSE (아래) |
| `/api/tickers?view` | `mode, tickers` |
| `/api/chart?symbol&tf&view` (`tf`: m1 m5 m15 m30 h1 d w mo) | `symbol, tf, candles, volume, lines, markers, ta, source` (+`asof, quote`) |
| `/api/book?symbol` | `symbol, asks, bids, spread, ts, trades, note, quote` |
| `/api/microstructure?symbol` | `symbol, data` (없으면 null) |
| `/api/news?symbol` | `text, lines, symbol, news, community, errors, ts, market, market_ts, market_errors, trends_ts, trends, events` |
| `/api/futures?view` | `equity, unrealized, positions, margin_used_pct, flatten_needed, open_stop_loss_usd, rows, paper_only, note` (+`exposure_by_class`) |
| `/api/pods` | `pods, current, allocation, coverage, broker, cme_exposure, note` |
| `/api/pod_signals` | `pod, ts, candidates` |
| `/api/portfolio_opt` | `ts, method, rows[{symbol,target_weight,actual_weight,diff,slices,impact_bps,etf_proxy}], cash_weight, notes` |
| `/api/tca` | `rows`(최근 200), `count, averages{delay_bps,spread_bps,impact_bps,timing_bps,total_tca_bps}` |
| `/api/watchdog` | `ts, alerts[{ts,symbol,kind,reason,rule,action}]` |
| `/api/telemetry` | `anip, telemetry, hypotheses, usage_board` |
| `/api/research` | `verdict, reason, declared, verdict_ts, docs, model_cards, gates, hypotheses, trials, alpha_lab, roles, literature, notes` |
| `/api/alpha_dsl` | `available, stats{total,shadow,failed,items[{id,formula,ast,causal_ok,status,scores,ts}]}` |
| `/api/co_dev` | `running, stop_requested, backlog[{id,title,priority,status}], progress{done,total}, recent_cycles[{id,task_id,title,status,debate[{who,verdict,text}],diff_summary,gate,ts}]` (모듈이 없으면 `stop_requested` 없이 빈 값) |
| `/api/performance?view` | `equity, initial, total_return, mdd, buys, sells, closed, win_rate, realized, avg_win, avg_loss, profit_factor, rejected, curve, expectancy, worst_streak, by_mode, guard, backtest, intraday, engines, scorecard, experiments, integrity` |
| `/api/usage` | `ts, tools` |
| `/api/org` | `companies` |
| `/api/system` | `services, fresh, errors, actions, auto` |
| `/api/doctor` | `ts, running, error, rows, counts` |
| `/api/job` | `running, kind, label, started, log` |
| `/api/journal?date` | `date, dates, rows` |
| `/api/journal.xlsx?date&view` | xlsx 파일 |
| `/api/reports` | `reports[{name,size,ext,kind}]` |
| `/api/report?name&download=1` | 파일(HTML·MD 는 평문) |
| `/api/report_preview?name` | 스크립트 없는 샌드박스 HTML (`.html` 만) |

## POST
| 경로 | 본문 | 응답 |
|---|---|---|
| `/api/login` | `{user,password}` | `{user,label}` + 쿠키 |
| `/api/logout` | `{}` | `{ok}` |
| `/api/focus` | `{symbol}` | `{focus}` |
| `/api/command` | `{action, ...}` | `{ok,message}` (거절 409) |

`action`: `start(mode)`, `stop`, `mode(mode)`, `pod(pod)`, `mode_info`, `shutdown`, `end_replay`, `auto_start(on)`, `restart_services`, `pause`, `resume`, `panic_sell(confirm)`, `status`, `refresh`, `send_journal`, `rehearsal`, `run_pod_scan`, `run_portfolio_opt`, `run_alpha_dsl`, `refresh_telemetry`.
시작·청산·분석 실행은 모의투자에서만. 실전 주문 입력 API 는 없다. 백그라운드 작업 진행은 `/api/job`.

## SSE `/api/stream`
`event: <이름>` / `data: <JSON>`. 연결 직후 `snapshot, telemetry, job, heartbeat`, 이후 약 1.5초마다 파일 변경을 확인해 바뀐 것만 보낸다. 세션이 끝나면 서버가 닫는다(재연결은 401). 열린 스트림은 무활동 만료를 연장하지 않는다. 동시 20개까지.

| 이름 | data |
|---|---|
| `snapshot` | `/api/snapshot` 과 같음 |
| `telemetry` | `/api/telemetry` 와 같음 (watchdog·tca·pod 파일이 바뀌어도 온다. 해당 내용은 각 API 로 다시 읽는다) |
| `quote` | `changed`(예: `toss/AAPL.quote`, `orderbook/AAPL`), `quotes{심볼: {last,ts,prev_close} 또는 null}` |
| `job` | `/api/job` 과 같음 |
| `heartbeat` | `ts` (약 15초) |
