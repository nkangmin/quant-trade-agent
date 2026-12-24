"""횡단면 펀딩 연구 실험실 (연구·모의 전용). 주문 없음, 브로커 모듈 없음, 토스로 보내지 않는다.

사전 선언 (장부 id H0039, 등록 label H0044, 데이터를 받기 전에 고정. 결과를 본 뒤에는 버그 외에 바꾸지 않는다)
- 거래 상대 메커니즘: 붐비는 레버리지 무기한 선물을 든 사람은 펀딩을 낸다. 저펀딩 롱 / 고펀딩 숏의 달러 중립 장부는
  그 반대편에 서 주는 대가를 받는다.
- 데이터: 상장 이력이 있는 Binance USDT-M 무기한 전부(상장폐지 포함), 월별 일봉 + 월별 fundingRate, 2020-01 ~ 마지막 완결 월.
  스테이블코인·비암호자산은 EXCLUDE 명시 목록으로만 뺀다(암호자산 지수 무기한은 남긴다).
- 종목군(리밸런스 시점, t-1 까지의 자료): 거래된 날 60일 이상, 최근 31일 종가가 빠짐없음, 최근 30일 거래대금 중앙값 상위 50.
- 신호: 최근 w일 일간 펀딩 합의 평균, w∈{3,7,30}, 분위 q∈{0.2,0.3}. 주 설정 w7_q20. 하위 q 롱, 상위 q 숏.
  w일 펀딩이 모두 있어야 한다. 한쪽 종목 수 floor(n*q), 동률은 거래대금 큰 종목부터.
- 7일마다 리밸런스. 자료는 t-1 까지, 체결은 t 일 종가. t 일 종가가 없는 목표 종목은 건너뛴다(재배분 없음).
  시작일은 60일 이력 종목이 처음 5개 이상인 날(모든 설정 공통).
- 비중: 다리 안 30일 역변동성, 다리당 총 0.5(합 1.0, 레버리지 없음), 종목당 0.10 상한. 리밸런스 사이에는 비중이 흘러간다.
- 손익: 가격 + 펀딩(양의 펀딩에서 롱은 내고 숏은 받는다). 자본·증거금 수익 0, 초과수익은 ^IRX 대비.
  정산 시각에서 1시간을 뺀 UTC 날짜에 펀딩을 귀속한다(자정 정산분은 종가 체결 직전 보유분의 몫).
- 비용: 편도 수수료 5bp + 슬리피지 5bp, 2배 비용 민감도. 보유 중 일봉 없음·거래대금 0 은 마지막 종가로 비용을 물고 청산.
  그런 청산에 20% 불리한 추가 변동을 주는 민감도는 보고만 하고 관문에 넣지 않는다.
- 관문: structural_arb_lab.gate_stats 그대로(prior = experiments 시도 수). 일 초과수익이 -bound 아래면 오류.
  판정은 structural_arb_lab.verdict (최대 RESEARCH_ONLY). 한 번만 실행하고 다시 맞추지 않는다.
"""
from __future__ import annotations

import argparse
import csv
import gzip
import hashlib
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

CACHE = fd.LAKE / "xsf"   # market_data/lake/ 는 gitignore
RESULT = sa.ROOT / "data" / "research" / "xs_funding_result.json"
S3 = "https://s3-ap-northeast-1.amazonaws.com/data.binance.vision"
PREFIX = "data/futures/um/monthly"
CONFIGS = {f"w{w}_q{int(q * 100)}": {"window": w, "quantile": q} for w in (3, 7, 30) for q in (0.2, 0.3)}
PRIMARY = "w7_q20"
REBALANCE, TOP_N, MIN_HISTORY, VOL_DAYS, MIN_START, CAP, LEG = 7, 50, 60, 30, 5, 0.10, 0.5
COST = 0.0005 + 0.0005
SHOCK = 0.20
# 스테이블코인·법정화폐·금속·원자재·주식·ETF 기초. 상장 목록의 이름만 보고(성과를 보기 전에) 확정한다.
EXCLUDE = frozenset(f"{s}USDT" for s in """
USDC USDBRL USDEX XAU XAG XPD XPT XAUT PAXG COPPER NATGAS CL BZ AAOI AAPL ABBV ACN ADBE AGPU AKAM ALAB
AMAT AMC AMD AMDL AMGN AMZN ANET ANTHROPIC APLD APP ARM ASML ASTS AVGO AXTI BABA BE BITO BMNR BNC BRKB
BWET BX BYD CAT CBRS CCJ CEG CIEN COHR COIN COST CRCL CRDO CRM CRML CRWD CRWV CSCO CSOPSAMSUNG2L
CSOPSKHYNIX2L CVNA CXMT CYPH DDOG DELL DIS DJT DKNG DRAM EBAY EQT EWJ EWT EWY EWZ EWZS FLEX FLNC FRHC
FWDI GDX GEV GIGADEV GLW GME GOOGL GPRO GS GTLB HANMI HD HIMS HK0625 HK0700 HK0992 HK1810 HK1888 HOOD
HPE HUT HYUNDAI IBIT IBKR IBM IGV INTC INTW IONQ IREN IWM JNJ JPM KLAC KO KODEX200 KORU KSTR KUAISHOU
LGELECTRONICS LITE LLY LRCX MARA MCD MDB MEITUAN META MINIMAX MOONSHOT MP MRK MRNA MRVL MSFT MSTR MSTU
MU MUU MVLL NAVER NBIS NET NFLX NIO NKE NOK NOW NVDA NVDL NVO OKLO ONDS OPENAI ORCL OURA OXY PANW PATH
PAYP PDD PFE PLTR POPMART PYPL QCOM QNTX QQQ RAM RDDT RDW RIVN RKLB RUM SAMSUNG SAMSUNGEM SECZ SHOP SKDD
SKHY SKHYNIX SKUU SMCI SMH SMR SNDK SNOW SNPS SNXX SOFI SONY SOXL SOXS SOXX SPCX SPY SQQQ STM STRC STXX
TEAM TEM TENCENT TER TMF TQQQ TSLA TSLL TSM TTWO TWST TXN TZA UBER UNH UNITREE URNM USAR UVXY VKTX VRT
VST WDC WMT XBI XIAOMI XLE XOM ZCSH ZHIPU ZHONGJI ZM ZS
""".split())
HYPOTHESIS = {
    "statement": "Binance USDT-M 무기한 전 종목의 횡단면 펀딩 롱숏(w7_q20, 달러 중립 1배)은 ^IRX 초과 순수익 관문을 모두 통과한다",
    "name": "횡단면 펀딩 롱숏", "mechanism": "붐비는 레버리지 포지션이 내는 펀딩을 반대편에 선 중립 장부가 받는다"}


# ---------- 수집 ----------
def listing(prefix: str) -> tuple[list[str], list[str]]:
    """S3 목록: (하위 폴더 이름, 파일 이름). 페이지를 끝까지 넘긴다."""
    folders, files, marker = [], [], ""
    while True:
        query = urllib.parse.urlencode({"delimiter": "/", "prefix": prefix, "marker": marker})
        body = fd._get(f"{S3}?{query}")
        if body is None:
            raise ValueError(f"목록 없음: {prefix}")
        xml = body.decode("utf-8")
        dirs = re.findall(r"<Prefix>([^<]+)/</Prefix>", xml)
        keys = re.findall(r"<Key>([^<]+)</Key>", xml)
        folders += [d[len(prefix):] for d in dirs if d.startswith(prefix) and len(d) > len(prefix)]
        files += [k.rsplit("/", 1)[1] for k in keys]
        if "<IsTruncated>true</IsTruncated>" not in xml:
            return folders, files
        nxt = re.findall(r"<NextMarker>([^<]+)</NextMarker>", xml)
        marker = nxt[0] if nxt else keys[-1]


def all_symbols() -> list[str]:
    """만기물(_)을 뺀 USDT 무기한."""
    names = listing(f"{PREFIX}/klines/")[0]
    return sorted(s for s in names if s.endswith("USDT") and "_" not in s)


def settle_day(stamp: str) -> str:
    return (fd.when(stamp) - timedelta(hours=1)).date().isoformat()


def fetch_symbol(sym: str, wanted: set[str]) -> dict:
    meta_path = CACHE / f"{sym}.json"
    if meta_path.exists():
        return json.loads(meta_path.read_text(encoding="utf-8"))
    got: dict = {"klines": {}, "funding": {}}
    q = urllib.parse.quote(sym)
    for kind, folder, tag in (("klines", f"klines/{sym}/1d/", "1d"), ("funding", f"fundingRate/{sym}/", "fundingRate")):
        pat = re.compile(rf"^{re.escape(sym)}-{tag}-(\d{{4}}-\d{{2}})\.zip$")
        have = sorted(m.group(1) for f in listing(f"{PREFIX}/{folder}")[1] if (m := pat.match(f)))
        for month in have:
            if month not in wanted:
                continue
            url = f"{fd.BASE}/futures/um/monthly/{urllib.parse.quote(folder)}{q}-{tag}-{month}.zip"
            rows, _ = fd.fetch(url)
            if rows is not None:
                got[kind][month] = rows
    days: dict = {}
    for rows in got["klines"].values():
        for r in rows:
            days[fd.when(r[0]).date().isoformat()] = [float(r[4]), float(r[7]), 0.0, 0]
    for rows in got["funding"].values():
        for r in rows:
            d = settle_day(r[0])
            if d in days:
                days[d][2] += float(r[2])
                days[d][3] += 1
    months = sorted(got["klines"])
    span = [m for m in sorted(wanted) if months and months[0] <= m <= months[-1]]
    meta = {"symbol": sym, "rows": len(days), "months": [months[0], months[-1]] if months else [],
            "missing_kline_months": [m for m in span if m not in got["klines"]],
            "missing_funding_months": [m for m in span if m not in got["funding"]]}
    if days:
        buf = io.StringIO()
        w = csv.writer(buf, lineterminator="\n")
        w.writerow(["date", "close", "quote_volume", "funding", "funding_n"])
        w.writerows([d, *days[d]] for d in sorted(days))
        blob = gzip.compress(buf.getvalue().encode(), mtime=0)
        (CACHE / f"{sym}.csv.gz").write_bytes(blob)
        meta["sha256"] = hashlib.sha256(blob).hexdigest()
    meta_path.write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    return meta


def download(workers: int = 32) -> None:
    CACHE.mkdir(parents=True, exist_ok=True)
    wanted = set(fd.months())
    listed = all_symbols()
    symbols = [s for s in listed if s not in EXCLUDE]
    failed = []

    def one(sym):
        try:
            return fetch_symbol(sym, wanted)
        except (OSError, ValueError) as e:
            failed.append(f"{sym}: {e}")

    with ThreadPoolExecutor(workers) as ex:
        for i, _ in enumerate(ex.map(one, symbols), 1):
            if i % 50 == 0:
                print(f"{i}/{len(symbols)} 실패 {len(failed)}", flush=True)
    manifest = {"retrieved_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "source": fd.BASE,
                "listed_usdt_perps": len(listed), "excluded": sorted(set(listed) & EXCLUDE),
                "symbols": symbols, "months": [min(wanted), max(wanted)], "failed": failed}
    (CACHE / "_manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"종목 {len(symbols)} 제외 {len(manifest['excluded'])} 실패 {len(failed)}", failed[:10])
    if failed:
        sys.exit(1)


def build_panel(series: dict) -> dict:
    """series: 종목 → {date: (close, quote_volume, funding, funding_n)}. 달력일 격자로 만든다."""
    first = min(min(s) for s in series.values() if s)
    last = max(max(s) for s in series.values() if s)
    d0 = date.fromisoformat(first)
    dates = [(d0 + timedelta(i)).isoformat() for i in range((date.fromisoformat(last) - d0).days + 1)]
    idx = {d: i for i, d in enumerate(dates)}
    symbols = sorted(s for s in series if series[s])
    close, qv, fund = (np.full((len(dates), len(symbols)), np.nan) for _ in range(3))
    for j, s in enumerate(symbols):
        for d, (c, v, f, n) in series[s].items():
            close[idx[d], j], qv[idx[d], j] = c, v
            if n:
                fund[idx[d], j] = f
    return {"dates": dates, "symbols": symbols, "close": close, "qv": qv, "fund": fund}


def load_panel() -> tuple[dict, dict]:
    manifest = json.loads((CACHE / "_manifest.json").read_text(encoding="utf-8"))
    if manifest["failed"]:
        raise ValueError("수집 실패 종목이 있다. download 를 다시 실행한다")
    series, metas = {}, []
    for sym in manifest["symbols"]:
        meta = json.loads((CACHE / f"{sym}.json").read_text(encoding="utf-8"))
        metas.append(meta)
        if not meta["rows"]:
            continue
        with gzip.open(CACHE / f"{sym}.csv.gz", "rt") as f:
            series[sym] = {r["date"]: (float(r["close"]), float(r["quote_volume"]), float(r["funding"]),
                                       int(r["funding_n"])) for r in csv.DictReader(f)}
    panel = build_panel(series)
    last = panel["dates"][-1]
    miss = {k: {m["symbol"]: m[k] for m in metas if m[k]} for k in ("missing_kline_months", "missing_funding_months")}
    coverage = {"listed_usdt_perps": manifest["listed_usdt_perps"], "excluded": manifest["excluded"],
                "symbols_with_data": len(series),
                # 상장폐지 뒤에도 거래대금 0 인 일봉이 이어지므로 마지막 거래일로 센다
                "delisted_or_ended_before_panel_end": sum(
                    max((d for d, v in s.items() if v[1] > 0), default="") < last for s in series.values()),
                "no_data_symbols": [m["symbol"] for m in metas if not m["rows"]],
                "panel": [panel["dates"][0], last], "download_months": manifest["months"],
                "missing_kline_months_total": sum(map(len, miss["missing_kline_months"].values())),
                "missing_funding_months_total": sum(map(len, miss["missing_funding_months"].values())),
                **miss, "retrieved_at": manifest["retrieved_at"]}
    return panel, coverage


# ---------- 모의 ----------
def capped_weights(inv: np.ndarray, total: float = LEG, cap: float = CAP) -> np.ndarray:
    w = total * inv / inv.sum()
    fixed = np.zeros(len(w), dtype=bool)
    while (w > cap + 1e-12).any():
        fixed |= w > cap + 1e-12
        w[fixed] = cap
        free = ~fixed
        if not free.any():
            break
        w[free] = (total - cap * fixed.sum()) * inv[free] / inv[free].sum()
    return w


def valid_days(panel: dict) -> np.ndarray:
    with np.errstate(invalid="ignore"):
        return (panel["close"] > 0) & (panel["qv"] > 0)


def start_index(valid: np.ndarray) -> int:
    seen = np.cumsum(valid, axis=0)
    for t in range(1, len(valid)):
        if (seen[t - 1] >= MIN_HISTORY).sum() >= MIN_START:
            return t
    raise ValueError("거래 가능한 날이 없다")


def target_weights(panel: dict, valid: np.ndarray, seen: np.ndarray, t: int, window: int, quantile: float) -> np.ndarray:
    """t 일 종가에 체결할 비중. t-1 까지의 자료만 읽는다."""
    out = np.zeros(valid.shape[1])
    if t < VOL_DAYS + 1:
        return out
    ok = (seen[t - 1] >= MIN_HISTORY) & valid[t - VOL_DAYS - 1:t].all(axis=0)
    cand = np.flatnonzero(ok)
    if not len(cand):
        return out
    liq = np.median(panel["qv"][t - VOL_DAYS:t][:, cand], axis=0)
    cand = cand[np.argsort(-liq, kind="stable")][:TOP_N]   # 거래대금 순
    f = panel["fund"][t - window:t][:, cand]
    cand = cand[np.isfinite(f).all(axis=0)]
    c = panel["close"][t - VOL_DAYS - 1:t][:, cand]
    vol = (c[1:] / c[:-1] - 1).std(axis=0, ddof=1)
    cand, vol = cand[vol > 0], vol[vol > 0]
    k = int(len(cand) * quantile + 1e-9)
    if k < 1:
        return out
    signal = panel["fund"][t - window:t][:, cand].mean(axis=0).round(12)
    longs = np.argsort(signal, kind="stable")[:k]
    taken = set(longs.tolist())
    shorts = np.array([i for i in np.argsort(-signal, kind="stable") if i not in taken][:k])
    out[cand[longs]] = capped_weights(1 / vol[longs])
    out[cand[shorts]] = -capped_weights(1 / vol[shorts])
    return out


def simulate(panel: dict, window: int, quantile: float, cost_mult: float = 1.0, shock: float = 0.0) -> dict:
    """ret[i] 는 dates[i] 까지의 자료에만 의존한다. 포지션은 자본 대비 명목액으로 흘러간다."""
    valid = valid_days(panel)
    seen = np.cumsum(valid, axis=0)
    close, fund = panel["close"], panel["fund"]
    start = start_index(valid)
    rate = COST * cost_mult
    pos = np.zeros(valid.shape[1])   # 부호 있는 명목액
    mark = np.zeros(valid.shape[1])
    equity = 1.0
    ret = np.zeros(len(panel["dates"]) - start)
    total = {"price": 0.0, "funding": 0.0, "cost": 0.0, "turnover": 0.0, "forced_exits": 0,
             "held_days_without_funding": 0, "gross_sum": 0.0, "max_abs_net": 0.0}
    for t in range(start, len(panel["dates"])):
        begin = equity
        held = pos != 0
        live = held & valid[t]
        gone = held & ~valid[t]
        move = np.where(live, close[t] / np.where(live, mark, 1.0) - 1.0, 0.0)
        price = float((pos * move).sum())
        funding = -float((pos[live] * np.nan_to_num(fund[t, live])).sum())
        total["held_days_without_funding"] += int((~np.isfinite(fund[t, live])).sum())
        exited = float(np.abs(pos[gone]).sum())
        cost, loss, traded = exited * rate, exited * shock, exited
        total["forced_exits"] += int(gone.sum())
        pos[gone] = 0.0
        pos[live] *= 1.0 + move[live]
        mark[live] = close[t, live]
        equity += price + funding - cost - loss
        if (t - start) % REBALANCE == 0:
            w = target_weights(panel, valid, seen, t, window, quantile)
            target = np.where(valid[t], w * equity, 0.0)
            trade = float(np.abs(target - pos).sum())
            equity -= trade * rate
            cost += trade * rate
            traded += trade
            pos = target
            mark = np.where(valid[t], close[t], mark)
            total["max_abs_net"] = max(total["max_abs_net"], abs(float(pos.sum())) / equity)
        if equity <= 0:
            raise ValueError(f"자본 소진: {panel['dates'][t]}")
        ret[t - start] = equity / begin - 1.0
        total["price"] += price / begin
        total["funding"] += funding / begin
        total["cost"] += (cost + loss) / begin
        total["turnover"] += traded / begin
        total["gross_sum"] += float(np.abs(pos).sum()) / equity
    n = len(ret)
    stats = {f"ann_{k}": round(total[k] / n * sa.ANN, 5) for k in ("price", "funding", "cost", "turnover")}
    stats.update(forced_exits=total["forced_exits"], held_days_without_funding=total["held_days_without_funding"],
                 avg_gross=round(total["gross_sum"] / n, 4), max_abs_net_at_rebalance=round(total["max_abs_net"], 4))
    return {"ret": ret, "dates": panel["dates"][start:], "stats": stats}


def evaluate(panel: dict, rf: np.ndarray, prior: int) -> dict:
    """rf: simulate 가 돌려주는 날짜에 맞춘 일 무위험."""
    nets, table = {}, {}
    for name, cfg in CONFIGS.items():
        base = simulate(panel, cfg["window"], cfg["quantile"])
        dates, r = base["dates"], base["ret"]
        nets[name] = r
        double = simulate(panel, cfg["window"], cfg["quantile"], cost_mult=2.0)["ret"]
        shocked = simulate(panel, cfg["window"], cfg["quantile"], shock=SHOCK)["ret"]
        table[name] = {**sa.performance(r, rf), "cost_2x": sa.performance(double, rf),
                       "delist_shock_20pct": sa.performance(shocked, rf), "book": base["stats"]}
    worst = min(float((r - rf).min()) for r in nets.values())
    if worst < -sa.EBOUND:
        raise ValueError(f"일 초과수익 {worst} 이 e-value bound -{sa.EBOUND} 를 벗어남")
    stats, gates, crises = sa.gate_stats(nets, table, rf, dates, PRIMARY, prior)
    ex = nets[PRIMARY] - rf
    return {"verdict": sa.verdict(gates), "primary": PRIMARY, "period": [dates[0], dates[-1]], "days": len(dates),
            "configs": table, "statistics": stats, "gates": gates, "crisis": crises,
            "worst_daily_excess_all_configs": worst,
            "excess_sum_by_year": {y: round(float(ex[[d[:4] == y for d in dates]].sum()), 5)
                                   for y in sorted({d[:4] for d in dates})}}


def register() -> str:
    import alpha_factory as af
    spec = {"configs": CONFIGS, "primary": PRIMARY, "rebalance_days": REBALANCE, "top_n": TOP_N,
            "min_history": MIN_HISTORY, "cap": CAP, "leg_gross": LEG, "cost_per_side": COST,
            "delist_shock_sensitivity": SHOCK, "excluded": sorted(EXCLUDE)}
    return af.register_presets({"H0044": {**HYPOTHESIS, "spec": spec}}, "scripts/xs_funding_lab.py",
                               "human:xs_funding_lab")["H0044"]


def run(out: Path = RESULT) -> dict:
    import alpha_factory as af
    hid = register()
    panel, coverage = load_panel()
    dates = panel["dates"][start_index(valid_days(panel)):]
    rf = sa.rf_daily(dates, *sa.load_close("IRX"))
    prior = int(experiments.summary()["tried"])
    res = evaluate(panel, rf, prior)
    for name in CONFIGS:
        experiments.log(f"xs_funding:{name}", 1, [], f"{res['verdict']} excess_sharpe="
                        f"{res['configs'][name]['excess_sharpe']} primary={name == PRIMARY}")
    res = {"generated_at": datetime.now().isoformat(timespec="seconds"), "scope": "research/paper only; no orders",
           "hypothesis": hid, "declared_spec": __doc__, "coverage": coverage, "prior_trials": prior, **res,
           "limits": ["선물 마크가격·장중 청산·ADL·거래소 부도 미모형", "일 종가 체결 가정, 용량·시장충격 미모형",
                      "펀딩 명목액은 전일 종가 기준 근사", "USDT 표시: 환전·세금 미반영", "집행 불가 장소(토스)"]}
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
    ap.add_argument("step", choices=("symbols", "register", "download", "run"))
    step = ap.parse_args().step
    if step == "symbols":
        print(" ".join(all_symbols()))
    elif step == "register":
        print(register())
    elif step == "download":
        download()
    else:
        res = run()
        print(json.dumps({k: res[k] for k in ("hypothesis", "verdict", "period", "gates", "prior_trials",
                                              "excess_sum_by_year")}, ensure_ascii=False))
        print(json.dumps(res["statistics"], default=float, ensure_ascii=False))
        print(json.dumps(res["crisis"]))
        print(json.dumps({k: v for k, v in res["coverage"].items() if not isinstance(v, (dict, list))}))
        for n, c in res["configs"].items():
            print(n, c["excess_sharpe"], c["cost_2x"]["excess_sharpe"], c["delist_shock_20pct"]["excess_sharpe"],
                  c["cagr"], c["max_drawdown"], c["book"])
