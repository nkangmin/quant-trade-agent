"""거래소 간 무기한 펀딩 스프레드 (Binance USDT-M 대 Bybit linear) 연구 실험실. 연구 전용, 주문·브로커 없음.

사전 선언 (성과를 계산하기 전에 고정. 버그 외에는 바꾸지 않고, 최종 평가는 한 번만 실행한다)
- 거래 상대 메커니즘: 거래소별로 갈린 레버리지 롱이 서로 다른 펀딩을 낸다. 차익 자본은 증거금 분리와
  거래 상대(거래소) 위험에 묶여 있다(미모형).
- 데이터: Binance 는 xs_funding_lab 캐시(data.binance.vision, 상장폐지 포함, EXCLUDE 동일). Bybit 은 공개 v5 API 의
  일봉·펀딩 이력. 같은 심볼 이름만 짝짓는다. 2020-01 ~ Binance 캐시의 마지막 월. 일 경계는 00:00 UTC,
  정산 시각에서 1시간을 뺀 날짜에 펀딩을 귀속한다.
- 종목군(리밸런스 시점): 두 거래소 모두 거래일 60일 이상이고 t 일 거래가 있으며, t 까지 30일 Binance 거래대금 합 상위 50.
- 신호: 최근 w일 (Binance 일 펀딩 합 - Bybit 일 펀딩 합) 평균 x 365. w일이 모두 있어야 한다.
  펀딩이 높은 쪽 숏, 낮은 쪽 롱. |연율| 10% 이상이면 진입, 보유 중이면 같은 부호이고 5% 이상인 동안 유지.
  |스프레드| 큰 순서로 최대 k 쌍. 종목군을 벗어난 쌍은 청산한다.
- 설정: w∈{3,7,30} x k∈{10,20}, 주 설정 w7_k10. 7일마다 리밸런스.
  t 일 종가까지의 신호로 t 일 종가에 체결, 손익은 t+1 부터.
- 비중: 쌍당 다리 명목 min(0.10, 0.5/쌍 수). 롱 합·숏 합 각각 최대 0.5. 리밸런스 사이에는 흘러간다.
- 손익: 두 거래소 일 종가 가격 변화 + 받은 펀딩 - 낸 펀딩 - 비용(편도 다리당 10bp). 초과수익은 ^IRX 대비.
  보유 중 한쪽 일봉이 없거나 거래 0 이면 쌍 전체를 비용을 물고 청산(없는 쪽은 마지막 종가).
  민감도: 2배 비용(관문), 없어진 다리에 20% 불리한 변동(보고만).
- 시작일: 두 거래소 60일 이력 종목이 처음 5개 이상인 날.
- 관문: structural_arb_lab.gate_stats 그대로(prior = experiments 시도 수) + survivorship_free.
  survivorship_free: public.bybit.com/trading/ 에 있고 지금 거래 중이 아니며 Binance 짝이 있는 Bybit 심볼 전부에 대해
  API 일봉이 보관소의 처음·마지막 날짜를 7일 이내로 덮고 펀딩 이력이 있어야 통과(그런 심볼이 0개면 실패).
  판정은 structural_arb_lab.verdict (최대 RESEARCH_ONLY).
"""
from __future__ import annotations

import argparse
import csv
import gzip
import io
import json
import re
import sys
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import experiments  # noqa: E402
import funding_data as fd  # noqa: E402
import structural_arb_lab as sa  # noqa: E402
import xs_funding_lab as xs  # noqa: E402

CACHE = fd.LAKE / "xvenue_v2"
RESULT = sa.ROOT / "data" / "research" / "xvenue_funding_result.json"
API = "https://api.bybit.com/v5/market"
ARCHIVE = "https://public.bybit.com/trading/"
CONFIGS = {f"w{w}_k{k}": {"window": w, "k": k} for w in (3, 7, 30) for k in (10, 20)}
PRIMARY = "w7_k10"
ENTER, KEEP = 0.10, 0.05
REBALANCE, TOP_N, MIN_HISTORY, VOL_DAYS, MIN_START, CAP, LEG = 7, 50, 60, 30, 5, 0.10, 0.5
COST, SHOCK, TOLERANCE = 0.0010, 0.20, 7
RETRIES = 20
WINDOW_DAYS = 900
HYPOTHESIS = {
    "statement": "Binance·Bybit 동일 심볼 무기한의 델타 중립 펀딩 스프레드(w7_k10)는 ^IRX 초과 순수익 관문을 모두 통과한다",
    "name": "거래소 간 펀딩 스프레드",
    "mechanism": "거래소별로 분리된 레버리지 롱이 다른 펀딩을 낸다. 차익 자본은 증거금 분리와 거래소 위험에 제한된다"}
LIMITS = ["거래소 부도·출금 정지 위험 미모형", "증거금 분리(두 거래소 간 이체 지연·다리별 청산·ADL) 미모형",
          "일 종가 동시 체결 가정, 용량·시장충격 미모형", "펀딩 명목액은 전일 종가 기준 근사",
          "같은 심볼 이름이 두 거래소에서 같은 자산이라고 가정, 이름이 다른 심볼(SHIB1000 등)은 제외",
          "USDT 표시: 환전·세금 미반영", "집행 불가 장소(토스)"]


# ---------- 수집 ----------
def api(endpoint: str, **params) -> dict:
    """10016(svc error)·10000(timeout)은 같은 요청이 곧 성공하는 일시 오류라 바로 다시 부른다. 끝내 실패하면 올린다."""
    for _ in range(RETRIES):
        body = fd._get(f"{API}/{endpoint}?{urllib.parse.urlencode(params)}")
        if body is None:
            raise ValueError(f"Bybit 404: {endpoint}")
        res = json.loads(body)
        if res.get("retCode") == 0:
            return res["result"]
        if res.get("retCode") not in (10000, 10016):
            break
    raise ValueError(f"Bybit {res.get('retCode')} {res.get('retMsg')}: {endpoint} {params}")


def trading_symbols() -> set[str]:
    out, cursor = set(), ""
    while True:
        res = api("instruments-info", category="linear", limit=1000, **({"cursor": cursor} if cursor else {}))
        out |= {x["symbol"] for x in res["list"] if x.get("status") == "Trading"}
        cursor = res.get("nextPageCursor") or ""
        if not cursor:
            return out


def index_links(url: str) -> list[str]:
    body = fd._get(url)
    if body is None:
        raise ValueError(f"목록 없음: {url}")
    return re.findall(r'href="([^"]+)"', body.decode("utf-8"))


def paged(symbol: str, start: int, end: int) -> list:
    """펀딩 이력: 최신순 응답을 end 를 당겨 가며 끝까지 받는다."""
    rows: list = []
    while end >= start:
        got = api("funding/history", category="linear", symbol=symbol, startTime=start, endTime=end, limit=200)["list"]
        if not got:
            break
        rows += got
        oldest = min(int(r["fundingRateTimestamp"]) for r in got)
        if oldest > end:
            raise ValueError(f"페이지가 앞으로 가지 않음: {symbol}")
        end = oldest - 1
    return rows


def klines(symbol: str, start: int, end: int) -> list:
    """넓은 구간을 한 번에 부르면 일찍 끝난 심볼은 빈 응답이 온다. 고정 창으로 전 구간을 훑고 빈 창에서 멈추지 않는다."""
    rows: list = []
    step = WINDOW_DAYS * 86_400_000
    for a in range(start, end + 1, step):
        rows += api("kline", category="linear", symbol=symbol, interval="D", start=a,
                    end=min(a + step - 1, end), limit=1000)["list"]
    return rows


def fetch_symbol(sym: str, start: int, end: int) -> dict:
    path = CACHE / f"{sym}.json"
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    days: dict = {}
    for r in klines(sym, start, end):
        days[fd.when(r[0]).date().isoformat()] = [float(r[4]), float(r[6]), 0.0, 0]
    funding = paged(sym, start, end + 3_600_000)
    seen = set()
    for r in funding:
        stamp = r["fundingRateTimestamp"]
        d = xs.settle_day(stamp)
        if stamp not in seen and d in days:
            days[d][2] += float(r["fundingRate"])
            days[d][3] += 1
        seen.add(stamp)
    data = {"symbol": sym, "days": days, "funding_rows": len(seen)}
    path.write_text(json.dumps(data), encoding="utf-8")
    return data


def binance_symbols() -> tuple[list[str], str]:
    manifest = json.loads((xs.CACHE / "_manifest.json").read_text(encoding="utf-8"))
    if manifest["failed"]:
        raise ValueError("Binance 수집에 실패 종목이 있다. xs_funding_lab.py download 를 먼저 실행한다")
    return manifest["symbols"], manifest["months"][1]


def month_end(month: str) -> date:
    y, m = map(int, month.split("-"))
    return date(y + (m == 12), m % 12 + 1, 1) - timedelta(1)


def download(workers: int = 3) -> None:
    CACHE.mkdir(parents=True, exist_ok=True)
    binance, last_month = binance_symbols()
    last = month_end(last_month)
    start = int(datetime(2020, 1, 1, tzinfo=timezone.utc).timestamp() * 1000)
    end = int(datetime(last.year, last.month, last.day, tzinfo=timezone.utc).timestamp() * 1000) + 86_399_999
    trading = trading_symbols()
    archive = {x.strip("/") for x in index_links(ARCHIVE) if x.endswith("/") and x.strip("/").endswith("USDT")}
    matched = sorted(set(binance) & (trading | archive))
    delisted = sorted(set(matched) - trading)
    failed, span = [], {}

    def one(sym):
        try:
            fetch_symbol(sym, start, end)
            if sym in delisted:
                days = sorted(m.group(1) for f in index_links(f"{ARCHIVE}{sym}/")
                              if (m := re.search(r"(\d{4}-\d{2}-\d{2})\.csv\.gz$", f)))
                days = [d for d in days if "2020-01-01" <= d <= last.isoformat()]
                span[sym] = [days[0], days[-1]] if days else []
        except (OSError, ValueError) as e:
            failed.append(f"{sym}: {e}")

    with ThreadPoolExecutor(workers) as ex:
        for i, _ in enumerate(ex.map(one, matched), 1):
            if i % 50 == 0:
                print(f"{i}/{len(matched)} 실패 {len(failed)}", flush=True)
    manifest = {"retrieved_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "sources": [API, ARCHIVE], "end": last.isoformat(), "matched": matched,
                "delisted_matched": delisted, "archive_span": span, "failed": failed,
                "binance_only": sorted(set(binance) - set(matched)),
                "bybit_only_count": len((trading | archive) - set(binance) - xs.EXCLUDE)}
    (CACHE / "_manifest.json").write_text(json.dumps(manifest, indent=1), encoding="utf-8")
    print(f"짝 {len(matched)} 상폐짝 {len(delisted)} 실패 {len(failed)}", failed[:10])
    if failed:
        sys.exit(1)


def delisted_coverage(span: dict, series: dict) -> dict:
    """span: 상폐 심볼 → 보관소 [처음, 마지막]. series: 심볼 → {date: (close, turnover, funding, n)}."""
    bad, skipped = {}, []
    for sym, arch in span.items():
        if not arch:   # 표본 기간 밖
            skipped.append(sym)
            continue
        days = series.get(sym, {})
        traded = sorted(d for d, v in days.items() if v[1] > 0)
        slack = timedelta(TOLERANCE)
        if not traded:
            bad[sym] = {"archive": arch, "api": []}
        elif (date.fromisoformat(traded[0]) > date.fromisoformat(arch[0]) + slack
              or date.fromisoformat(traded[-1]) < date.fromisoformat(arch[1]) - slack
              or not any(v[3] for v in days.values())):
            bad[sym] = {"archive": arch, "api": [traded[0], traded[-1]]}
    checked = len(span) - len(skipped)
    return {"delisted_checked": checked, "delisted_fully_covered": checked - len(bad), "incomplete": bad,
            "outside_sample": skipped, "survivorship_free": checked > 0 and not bad}


def build_panel(binance: dict, bybit: dict) -> dict:
    """두 입력 모두 심볼 → {date: (close, quote_volume, funding, n)}. 공통 심볼을 달력일 격자로 만든다."""
    symbols = sorted(s for s in set(binance) & set(bybit) if binance[s] and bybit[s])
    every = [d for side in (binance, bybit) for s in symbols for d in side[s]]
    d0 = date.fromisoformat(min(every))
    dates = [(d0 + timedelta(i)).isoformat() for i in range((date.fromisoformat(max(every)) - d0).days + 1)]
    idx = {d: i for i, d in enumerate(dates)}
    panel: dict = {"dates": dates, "symbols": symbols}
    for tag, side in (("b", binance), ("y", bybit)):
        close, qv, fund = (np.full((len(dates), len(symbols)), np.nan) for _ in range(3))
        for j, s in enumerate(symbols):
            for d, (c, v, f, n) in side[s].items():
                close[idx[d], j], qv[idx[d], j] = c, v
                if n:
                    fund[idx[d], j] = f
        panel.update({f"{tag}_close": close, f"{tag}_qv": qv, f"{tag}_fund": fund})
    return panel


def load_panel() -> tuple[dict, dict]:
    manifest = json.loads((CACHE / "_manifest.json").read_text(encoding="utf-8"))
    if manifest["failed"]:
        raise ValueError("Bybit 수집 실패 종목이 있다. download 를 다시 실행한다")
    binance, bybit = {}, {}
    for sym in manifest["matched"]:
        bybit[sym] = {d: tuple(v) for d, v in
                      json.loads((CACHE / f"{sym}.json").read_text(encoding="utf-8"))["days"].items()}
        path = xs.CACHE / f"{sym}.csv.gz"
        if path.exists():
            with gzip.open(path, "rt") as f:
                binance[sym] = {r["date"]: (float(r["close"]), float(r["quote_volume"]), float(r["funding"]),
                                            int(r["funding_n"])) for r in csv.DictReader(io.StringIO(f.read()))
                                if r["date"] <= manifest["end"]}
    panel = build_panel(binance, bybit)
    cov = delisted_coverage(manifest["archive_span"], bybit)
    end = manifest["end"]
    ended = [s for s, v in binance.items() if max((d for d, x in v.items() if x[1] > 0), default="") < end]
    gaps = {}
    for tag, side in (("binance", binance), ("bybit", bybit)):
        total = 0
        for s in panel["symbols"]:
            t = sorted(d for d, v in side[s].items() if v[1] > 0)
            if t:
                total += (date.fromisoformat(t[-1]) - date.fromisoformat(t[0])).days + 1 - len(t)
        gaps[f"{tag}_missing_days_inside_listing"] = total
    cov.update(matched_symbols=len(panel["symbols"]), no_data_symbols=sorted(set(manifest["matched"]) - set(panel["symbols"])),
               binance_only_count=len(manifest["binance_only"]), bybit_only_count=manifest["bybit_only_count"],
               binance_ended_symbols_matched=len(ended), **gaps,
               panel=[panel["dates"][0], panel["dates"][-1]], retrieved_at=manifest["retrieved_at"])
    return panel, cov


# ---------- 모의 ----------
def valid_days(panel: dict, tag: str) -> np.ndarray:
    with np.errstate(invalid="ignore"):
        return (panel[f"{tag}_close"] > 0) & (panel[f"{tag}_qv"] > 0)


def start_index(panel: dict) -> int:
    enough = ((np.cumsum(valid_days(panel, "b"), axis=0) >= MIN_HISTORY)
              & (np.cumsum(valid_days(panel, "y"), axis=0) >= MIN_HISTORY)).sum(axis=1)
    hit = np.flatnonzero(enough >= MIN_START)
    if not len(hit):
        raise ValueError("거래 가능한 날이 없다")
    return int(hit[0])


def target_weights(panel: dict, ok: np.ndarray, t: int, window: int, k: int, held: np.ndarray) -> np.ndarray:
    """t 일 종가에 체결할 Binance 다리 비중(Bybit 는 부호 반대). held: 직전 Binance 다리 부호. t 까지만 읽는다."""
    out = np.zeros(ok.shape[1])
    if t + 1 < max(window, VOL_DAYS):
        return out
    cand = np.flatnonzero(ok[t])
    liq = np.nansum(panel["b_qv"][t - VOL_DAYS + 1:t + 1][:, cand], axis=0)
    cand = cand[np.argsort(-liq, kind="stable")][:TOP_N]
    spread = (panel["b_fund"][t - window + 1:t + 1][:, cand]
              - panel["y_fund"][t - window + 1:t + 1][:, cand]).mean(axis=0) * sa.ANN
    spread = np.nan_to_num(spread).round(12)
    side = -np.sign(spread)   # Binance 펀딩이 높으면 Binance 숏
    keep = (side != 0) & (side == held[cand]) & (np.abs(spread) >= KEEP)
    eligible = np.flatnonzero((np.abs(spread) >= ENTER) | keep)
    pick = eligible[np.argsort(-np.abs(spread[eligible]), kind="stable")][:k]
    if len(pick):
        out[cand[pick]] = side[pick] * min(CAP, LEG / len(pick))
    return out


def simulate(panel: dict, window: int, k: int, cost_mult: float = 1.0, shock: float = 0.0) -> dict:
    """ret[i] 는 dates[i] 까지의 자료에만 의존한다. 다리별 부호 있는 명목액이 가격을 따라 흘러간다."""
    start = start_index(panel)
    valid = {tag: valid_days(panel, tag) for tag in "by"}
    ok = ((np.cumsum(valid["b"], axis=0) >= MIN_HISTORY) & (np.cumsum(valid["y"], axis=0) >= MIN_HISTORY)
          & valid["b"] & valid["y"])
    n_sym = len(panel["symbols"])
    pos = {tag: np.zeros(n_sym) for tag in "by"}
    mark = {tag: np.zeros(n_sym) for tag in "by"}
    rate, equity = COST * cost_mult, 1.0
    ret = np.zeros(len(panel["dates"]) - start - 1)
    total = {"price": 0.0, "funding": 0.0, "cost": 0.0, "turnover": 0.0, "forced_exits": 0,
             "held_leg_days_without_funding": 0, "gross_sum": 0.0, "pair_sum": 0, "flat_days": 0, "max_abs_net": 0.0}

    def rebalance(t: int) -> tuple[float, float]:
        w = target_weights(panel, ok, t, window, k, np.sign(pos["b"]))
        cost = traded = 0.0
        after = equity - sum(float(np.abs(sign * w * equity - pos[tag]).sum()) for tag, sign in (("b", 1), ("y", -1))) * rate
        for tag, sign in (("b", 1.0), ("y", -1.0)):
            target = sign * w * equity
            trade = float(np.abs(target - pos[tag]).sum())
            cost += trade * rate
            traded += trade
            pos[tag] = target
            mark[tag] = np.where(valid[tag][t], panel[f"{tag}_close"][t], mark[tag])
        total["max_abs_net"] = max(total["max_abs_net"], abs(float(pos["b"].sum() + pos["y"].sum())) / after)
        return cost, traded

    # 첫 체결은 start 종가. 그 비용은 첫 수익일에 반영한다.
    pending_cost, pending_traded = rebalance(start)
    equity -= pending_cost
    for t in range(start + 1, len(panel["dates"])):
        i = t - start - 1
        begin = equity + (pending_cost if i == 0 else 0.0)
        cost, traded = (pending_cost, pending_traded) if i == 0 else (0.0, 0.0)
        price = funding = loss = now = exit_cost = 0.0
        held = pos["b"] != 0
        broken = held & ~(valid["b"][t] & valid["y"][t])
        for tag in "by":
            live = held & valid[tag][t]
            move = np.where(live, panel[f"{tag}_close"][t] / np.where(live, mark[tag], 1.0) - 1.0, 0.0)
            price += float((pos[tag] * move).sum())
            paid = panel[f"{tag}_fund"][t]
            funding -= float((pos[tag][live] * np.nan_to_num(paid[live])).sum())
            total["held_leg_days_without_funding"] += int((~np.isfinite(paid[live])).sum())
            loss += float(np.abs(pos[tag][held & ~valid[tag][t]]).sum()) * shock
            pos[tag][live] *= 1.0 + move[live]
            mark[tag][live] = panel[f"{tag}_close"][t, live]
            exited = float(np.abs(pos[tag][broken]).sum())
            exit_cost += exited * rate
            traded += exited
            pos[tag][broken] = 0.0
        total["forced_exits"] += int(broken.sum())
        now = price + funding - exit_cost - loss
        equity += now
        cost += exit_cost
        if (t - start) % REBALANCE == 0:
            c, tr = rebalance(t)
            equity -= c
            cost += c
            traded += tr
        if equity <= 0:
            raise ValueError(f"자본 소진: {panel['dates'][t]}")
        ret[i] = equity / begin - 1.0
        total["price"] += price / begin
        total["funding"] += funding / begin
        total["cost"] += (cost + loss) / begin
        total["turnover"] += traded / begin
        total["gross_sum"] += float(np.abs(pos["b"]).sum() + np.abs(pos["y"]).sum()) / equity
        total["pair_sum"] += int((pos["b"] != 0).sum())
        total["flat_days"] += int(not (pos["b"] != 0).any())
    n = len(ret)
    stats = {f"ann_{key}": round(total[key] / n * sa.ANN, 5) for key in ("price", "funding", "cost", "turnover")}
    stats.update(forced_exits=total["forced_exits"], flat_days=total["flat_days"],
                 held_leg_days_without_funding=total["held_leg_days_without_funding"],
                 avg_gross=round(total["gross_sum"] / n, 4), avg_pairs=round(total["pair_sum"] / n, 2),
                 max_abs_net_at_rebalance=round(total["max_abs_net"], 4))
    return {"ret": ret, "dates": panel["dates"][start + 1:], "stats": stats}


def evaluate(panel: dict, rf: np.ndarray, prior: int, survivorship_free: bool) -> dict:
    nets, table = {}, {}
    for name, cfg in CONFIGS.items():
        base = simulate(panel, cfg["window"], cfg["k"])
        dates, r = base["dates"], base["ret"]
        nets[name] = r
        double = simulate(panel, cfg["window"], cfg["k"], cost_mult=2.0)["ret"]
        shocked = simulate(panel, cfg["window"], cfg["k"], shock=SHOCK)["ret"]
        table[name] = {**sa.performance(r, rf), "cost_2x": sa.performance(double, rf),
                       "delist_shock_20pct": sa.performance(shocked, rf), "book": base["stats"]}
    worst = min(float((r - rf).min()) for r in nets.values())
    if worst < -sa.EBOUND:
        raise ValueError(f"일 초과수익 {worst} 이 e-value bound -{sa.EBOUND} 를 벗어남")
    stats, gates, crises = sa.gate_stats(nets, table, rf, dates, PRIMARY, prior)
    gates["survivorship_free"] = bool(survivorship_free)
    ex = nets[PRIMARY] - rf
    return {"verdict": sa.verdict(gates), "primary": PRIMARY, "period": [dates[0], dates[-1]], "days": len(dates),
            "configs": table, "statistics": stats, "gates": gates, "crisis": crises,
            "worst_daily_excess_all_configs": worst,
            "excess_sum_by_year": {y: round(float(ex[[d[:4] == y for d in dates]].sum()), 5)
                                   for y in sorted({d[:4] for d in dates})}}


def register() -> str:
    import alpha_factory as af
    spec = {"configs": CONFIGS, "primary": PRIMARY, "enter_annual": ENTER, "keep_annual": KEEP,
            "rebalance_days": REBALANCE, "top_n": TOP_N, "min_history": MIN_HISTORY, "cap": CAP, "leg_gross": LEG,
            "cost_per_side_per_leg": COST, "delist_shock_sensitivity": SHOCK, "extra_gate": "survivorship_free",
            "excluded": "xs_funding_lab.EXCLUDE"}
    return af.register_presets({"XVF1": {**HYPOTHESIS, "spec": spec}}, "scripts/xvenue_funding_lab.py",
                               "human:xvenue_funding_lab")["XVF1"]


def run(out: Path = RESULT) -> dict:
    import alpha_factory as af
    if out.exists():
        raise SystemExit(f"이미 평가했다(한 번만 실행): {out}")
    hid = register()
    panel, coverage = load_panel()
    dates = panel["dates"][start_index(panel) + 1:]
    rf = sa.rf_daily(dates, *sa.load_close("IRX"))
    prior = int(experiments.summary()["tried"])
    res = evaluate(panel, rf, prior, coverage["survivorship_free"])
    for name in CONFIGS:
        experiments.log(f"xvenue_funding:{name}", 1, [], f"{res['verdict']} excess_sharpe="
                        f"{res['configs'][name]['excess_sharpe']} primary={name == PRIMARY}")
    res = {"generated_at": datetime.now().isoformat(timespec="seconds"), "scope": "research only; no orders",
           "hypothesis": hid, "declared_spec": __doc__, "coverage": coverage, "prior_trials": prior, **res,
           "limits": LIMITS}
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(res, ensure_ascii=False, indent=1, allow_nan=False, default=float), encoding="utf-8")
    h = next(x for x in af.load() if x["id"] == hid)
    if res["verdict"] == "REJECTED" and h.get("status") == "specified":
        t = res["configs"][PRIMARY]
        failed = ", ".join(k for k, v in res["gates"].items() if not v)
        af.reject(h, f"{PRIMARY} 초과샤프 {t['excess_sharpe']}(2배비용 {t['cost_2x']['excess_sharpe']}): 미달 {failed}",
                  "gauntlet")
    return res


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("step", choices=("register", "download", "coverage", "run"))
    step = ap.parse_args().step
    if step == "register":
        print(register())
    elif step == "download":
        download()
    elif step == "coverage":
        print(json.dumps(load_panel()[1], ensure_ascii=False))
    else:
        res = run()
        print(json.dumps({k: res[k] for k in ("hypothesis", "verdict", "period", "gates", "prior_trials",
                                              "excess_sum_by_year")}, ensure_ascii=False))
        print(json.dumps(res["statistics"], default=float, ensure_ascii=False))
        for n, c in res["configs"].items():
            print(n, c["excess_sharpe"], c["cost_2x"]["excess_sharpe"], c["delist_shock_20pct"]["excess_sharpe"],
                  c["cagr"], c["max_drawdown"], c["book"])
