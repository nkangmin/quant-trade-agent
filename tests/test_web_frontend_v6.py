"""V6 화면(zero-build ES Module PWA) 정적 검사. 서버·브라우저·Node 없이 돈다."""
import json
import re
import shutil
import struct
import subprocess
import sys
from html.parser import HTMLParser
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "tests"))
from test_dashboard import data_dir  # noqa: E402,F401
from test_web_api_v6 import API_GETS, call, isolate, login, srv  # noqa: E402,F401
WEB = ROOT / "dashboard"
MODULES = sorted((WEB / "js").rglob("*.js"))
ALL_JS = MODULES + sorted(WEB.glob("*.js"))
HTML = (WEB / "index.html").read_text(encoding="utf-8")
IMPORT = re.compile(r'^import\s*\{([^}]*)\}\s*from\s*"([^"]+)";', re.M)
EXPORT = re.compile(r"^export\s+(?:async\s+)?(?:function|const|let|class)\s+([A-Za-z_$][\w$]*)", re.M)


def read(path):
    return path.read_text(encoding="utf-8")


def osascript(code, *args):
    if sys.platform != "darwin" or not shutil.which("osascript"):
        pytest.skip("osascript 는 macOS 에만 있다")
    return subprocess.run(["osascript", "-l", "JavaScript", "-", *args], input=code, capture_output=True, text=True, timeout=60)


def test_expected_modules_exist():
    names = {str(p.relative_to(WEB / "js")) for p in MODULES}
    assert names >= {"api.js", "store.js", "ui.js", "chart.js", "views/desk.js", "views/market.js", "views/mesh.js", "views/research.js", "views/control.js"}


@pytest.mark.parametrize("path", MODULES + [WEB / "app.js"], ids=lambda p: p.name)
def test_module_imports_resolve(path):
    src = read(path)
    for names, target in IMPORT.findall(src):
        dep = (path.parent / target).resolve()
        assert dep.is_file(), f"{path.name}: {target} 없음"
        missing = {n.strip().split(" as ")[0] for n in names.split(",") if n.strip()} - set(EXPORT.findall(read(dep)))
        assert not missing, f"{path.name}: {target} 에 없는 이름 {missing}"
    for target in re.findall(r'import\("([^"]+)"\)', src):
        assert (path.parent / target).resolve().is_file(), target
    # 인식하지 못하는 형태의 import 가 없어야 위 검사가 빠짐없다
    assert len(re.findall(r"^import\b", src, re.M)) == len(IMPORT.findall(src))


def test_dynamic_imports_match_factories():
    app = read(WEB / "app.js")
    for factory, file in [("createApi", "api"), ("createPalette", "ui"), ("createDesk", "views/desk"), ("createMarket", "views/market"),
                          ("createMesh", "views/mesh"), ("createResearch", "views/research"), ("createControl", "views/control")]:
        assert factory in app and factory in EXPORT.findall(read(WEB / "js" / f"{file}.js"))


@pytest.mark.parametrize("path", ALL_JS, ids=lambda p: p.name)
def test_no_unsafe_dom_or_eval(path):
    src = read(path)
    for bad in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval(", "new Function", "cssText", 'setAttribute("style"', "allow-scripts", "allow-same-origin"):
        assert bad not in src, f"{path.name}: {bad}"


@pytest.mark.parametrize("path", ALL_JS, ids=lambda p: p.name)
def test_js_syntax(path):
    src = IMPORT.sub("", read(path))
    src = re.sub(r"^export\s+", "", src, flags=re.M)
    code = "function run(argv) { new Function(argv[0]); return 'OK'; }"
    done = osascript(code, f'"use strict";\n{src}')
    assert done.returncode == 0 and done.stdout.strip() == "OK", done.stderr


def test_indicators_and_scroll_lock():
    code = read(WEB / "trading.js") + """
    const C = this.QTAChartCore;
    const candles = [1, 2, 3, 4, 5].map((v, i) => ({ time: i * 86400, open: v, high: v + 1, low: v - 1, close: v }));
    JSON.stringify({ sma: C.sma([1, 2, 3, 4], 2), rsi: C.rsi([1, 2, 3, 4, 5], 2), vwap: C.vwap(candles.slice(0, 2), [1, 1]),
      locked: C.touchOptions(true), open: C.touchOptions(false).handleScale.pinch });
    """
    done = osascript(code)
    assert done.returncode == 0, done.stderr
    out = json.loads(done.stdout)
    assert out["sma"] == [None, 1.5, 2.5, 3.5]
    assert out["rsi"] == [None, None, 100, 100, 100]
    assert out["vwap"] == [1, 2]                       # 날짜가 바뀌면 새로 누적
    assert out["locked"] == {"handleScroll": False, "handleScale": False}
    assert out["open"] is True


def test_head_pwa_meta():
    for needle in ['viewport-fit=cover', 'name="apple-mobile-web-app-capable" content="yes"',
                   'name="apple-mobile-web-app-status-bar-style" content="black-translucent"', "<title>Quant Agent</title>",
                   'rel="apple-touch-icon" href="/apple-touch-icon.png"', 'rel="manifest" href="/manifest.json"',
                   '<script type="module" src="/app.js">']:
        assert needle in HTML, needle
    assert " style=" not in HTML and "<script>" not in HTML            # CSP: inline 금지
    for href in re.findall(r'(?:href|src)="/([^"]+)"', HTML):
        assert (WEB / href).is_file() or href.startswith("vendor/"), href


def test_manifest_and_icon():
    m = json.loads(read(WEB / "manifest.json"))
    assert m["name"] == "Quant Trade Agent" and m["display"] == "standalone"
    for icon in m["icons"]:
        assert (WEB / icon["src"].lstrip("/")).is_file()
    data = (WEB / "apple-touch-icon.png").read_bytes()
    assert data[:8] == b"\x89PNG\r\n\x1a\n" and struct.unpack(">II", data[16:24]) == (180, 180)


def test_ids_used_by_js_exist():
    ids = set(re.findall(r'\bid="([^"]+)"', HTML))
    used = set()
    for path in ALL_JS:
        used |= set(re.findall(r'\$\("([A-Za-z][\w-]*)"\)', read(path)))
    assert not used - ids, used - ids
    assert len(ids) == len(re.findall(r'\bid="', HTML)), "중복 id"


def test_commands_and_post_header():
    api = read(WEB / "js" / "api.js")
    assert '"X-Swarm": "1"' in api and "visibilitychange" in api and "/api/stream" in api
    assert api.count('method: "POST"') == 1
    assert not any('method: "POST"' in read(p) for p in ALL_JS if p.name != "api.js")
    used = set(re.findall(r'data-cmd="([a-z_]+)"', HTML))
    assert used >= {"start", "stop", "pause", "resume", "panic_sell", "shutdown", "status", "mode_info", "send_journal", "refresh",
                    "end_replay", "run_pod_scan", "run_portfolio_opt", "run_alpha_dsl", "refresh_telemetry"}


def test_analysis_commands_wired_with_paper_lock_and_confirm():
    control = read(WEB / "js" / "views" / "control.js")
    sections = {"segDsl": ('id="segDsl"', 'id="segOpt"', {"run_alpha_dsl"}),
                "segOpt": ('id="segOpt"', 'id="reports"', {"run_portfolio_opt", "run_pod_scan"}),
                "strip": ('id="analysisStrip"', 'id="setRules"', {"run_alpha_dsl", "run_portfolio_opt", "run_pod_scan", "refresh_telemetry"})}
    for name, (start, end, cmds) in sections.items():
        part = HTML[HTML.index(start):HTML.index(end, HTML.index(start))]
        buttons = re.findall(r'<button[^>]*data-cmd="([a-z_]+)"([^>]*)>', part)
        assert {c for c, _ in buttons} == cmds, name
        assert all("data-paper" in rest for _, rest in buttons), name
        assert "job-note" in part, name
    for cmd in sections["strip"][2]:
        assert re.search(rf'^  {cmd}: ".*진행하시겠습니까\?",$', control, re.M), cmd


def test_layout_invariants():
    css = "".join(read(WEB / "css" / f) for f in ("tokens.css", "layout.css", "components.css"))
    for needle in ("--hit:44px", "100dvh", "overflow-x:clip", "calc(20px + env(safe-area-inset-bottom))", "scale(.97)", "tabular-nums",
                   "backdrop-filter", "prefers-color-scheme: light", "font-size:16px"):
        assert needle in css, needle


def test_futures_map_matches_risk_engine():
    from futures_risk import CONTRACTS
    js = re.findall(r'\["([A-Z0-9]+)", "([A-Z]+)", "(?:equity_index|metals|energy|rates)"\]', read(WEB / "js" / "views" / "market.js"))
    assert dict(js) == {k: v["etf_proxy"] for k, v in CONTRACTS.items()} and len(js) == 14


# ---------------------------------------------------------------- 가짜 DOM 에서 실제 서버 응답으로 전 화면 그리기
JSC = Path("/System/Library/Frameworks/JavaScriptCore.framework/Versions/A/Helpers/jsc")

FAKE_DOM = r"""
const errors = [], calls = [];
if (typeof setUnhandledRejectionCallback === "function") setUnhandledRejectionCallback((p, e) => errors.push("unhandled: " + e + " " + (e && e.stack)));
var window = this; const emit = print;
class Node {
  constructor(tag) { this.tag = tag; this.childNodes = []; this.attrs = {}; this.dataset = {}; this.style = {}; this.on = {}; this.text = ""; this.parent = null;
    this.hidden = false; this.disabled = false; this.value = ""; this.checked = false; this.open = false; this.clientWidth = 800; this.scrollTop = 0; this.scrollHeight = 0; this.clientHeight = 0;
    const cls = () => (this.attrs.class || "").split(" ").filter(Boolean);
    this.classList = { toggle: (c, on) => { const s = new Set(cls()); (on === undefined ? !s.has(c) : on) ? s.add(c) : s.delete(c); this.attrs.class = [...s].join(" "); },
      add: (c) => this.classList.toggle(c, true), remove: (c) => this.classList.toggle(c, false), contains: (c) => cls().includes(c) }; }
  get firstChild() { return this.childNodes[0] || null; }
  get lastChild() { return this.childNodes[this.childNodes.length - 1] || null; }
  get tagName() { return this.tag.toUpperCase(); }
  get selectedOptions() { return this.childNodes.filter((c) => c.value === this.value); }
  get textContent() { return this.text + this.childNodes.map((c) => c.textContent).join(""); }
  set textContent(v) { this.childNodes = []; this.text = v === null || v === undefined ? "" : String(v); }
  appendChild(k) { if (!(k instanceof Node)) throw new Error("not a node: " + k); k.parent = this; this.childNodes.push(k); return k; }
  removeChild(k) { this.childNodes = this.childNodes.filter((c) => c !== k); return k; }
  remove() { if (this.parent) this.parent.removeChild(this); }
  setAttribute(k, v) { this.attrs[k] = String(v); if (k === "id") this.id = String(v); if (k.startsWith("data-")) this.dataset[k.slice(5)] = String(v); if (k === "hidden") this.hidden = true; if (k === "value") this.value = String(v); }
  removeAttribute(k) { delete this.attrs[k]; }
  getAttribute(k) { return this.attrs[k] === undefined ? null : this.attrs[k]; }
  addEventListener(name, fn) { (this.on[name] = this.on[name] || []).push(fn); }
  fire(name, ev) { (this.on[name] || []).forEach((fn) => { try { const r = fn(Object.assign({ target: this, preventDefault() {} }, ev || {})); if (r && r.catch) r.catch((e) => errors.push(name + ": " + e + " " + e.stack)); } catch (e) { errors.push(name + ": " + e + " " + e.stack); } }); }
  all() { return this.childNodes.flatMap((c) => [c, ...c.all()]); }
  matches(sel) {
    const m = sel.match(/^([a-z0-9]*)(?:\.([\w-]+))?((?:\[[\w-]+(?:="[^"]*")?\])*)(:not\(\[hidden\]\))?$/);
    if (!m) throw new Error("selector " + sel);
    return (!m[1] || this.tag === m[1]) && (!m[2] || this.classList.contains(m[2])) && [...m[3].matchAll(/\[([\w-]+)(?:="([^"]*)")?\]/g)].every(([, a, v]) => a in this.attrs && (v === undefined || this.attrs[a] === v)) && !(m[4] && this.hidden);
  }
  querySelectorAll(sel) { const parts = sel.split(" "); let roots = [this];
    parts.forEach((p) => { roots = roots.flatMap((r) => r.all().filter((n) => (p[0] === "#" ? n.id === p.slice(1) : n.matches(p)))); }); return roots; }
  querySelector(sel) { return this.querySelectorAll(sel)[0] || null; }
  focus() {} blur() {} scrollIntoView() {}
  showModal() { this.open = true; } close() { if (this.open) { this.open = false; this.fire("close"); } }
}
function build(j) { const n = new Node(j.tag); Object.entries(j.attrs).forEach(([k, v]) => n.setAttribute(k, v === null ? "" : v)); n.text = j.text; if ("checked" in j.attrs) n.checked = true; j.kids.forEach((k) => n.appendChild(build(k)));
  if (n.tag === "select" && n.childNodes[0]) n.value = n.childNodes[0].value; return n; }
const root = new Node("root"); root.appendChild(build(TREE));
var document = Object.assign(new Node("document"), {
  documentElement: root.childNodes[0], body: root.querySelector("body"), hidden: false, activeElement: null,
  createElement: (t) => new Node(t), createElementNS: (ns, t) => new Node(t), createTextNode: (t) => { const n = new Node("#text"); n.text = String(t); return n; },
  getElementById: (id) => root.all().find((n) => n.id === id) || null, querySelectorAll: (s) => root.querySelectorAll(s), querySelector: (s) => root.querySelector(s) });
const timers = [];
var setTimeout = (fn) => { timers.push(fn); return timers.length; }, setInterval = setTimeout, clearTimeout = () => {}, clearInterval = () => {};
var localStorage = { d: {}, getItem(k) { return this.d[k] === undefined ? null : this.d[k]; }, setItem(k, v) { this.d[k] = String(v); } };
window.location = { host: "127.0.0.1:8501" }; window.innerWidth = 1200; window.print = () => {}; window.addEventListener = () => {};
window.matchMedia = () => ({ matches: false, addEventListener() {} });
var getComputedStyle = () => ({ getPropertyValue: () => "#000000" });
var console = { error: (e) => errors.push("console: " + e + " " + (e && e.stack)), log() {} };
const stub = () => new Proxy(function () {}, { get: (t, k) => (k === "then" ? undefined : k === Symbol.toPrimitive ? () => 0 : stub()), apply: () => stub() });
window.LightweightCharts = stub();
var EventSource = class { constructor(url) { this.url = url; this.readyState = 1; EventSource.last = this; this.on = {}; } addEventListener(n, f) { this.on[n] = f; } close() {} };
var fetch = (path, opt) => {
  calls.push([path, opt || null]);
  const key = path.split("?")[0], body = opt && opt.method === "POST" ? { ok: true, message: "완료" } : FIXTURES[key];
  return Promise.resolve({ ok: body !== undefined, status: body !== undefined ? 200 : 404, json: () => Promise.resolve(JSON.parse(JSON.stringify(body))), text: () => Promise.resolve("본문") });
};
"""

DRIVER = r"""
const byId = (id) => document.getElementById(id);
const settle = async () => { for (let i = 0; i < 400; i++) await null; };
const seen = {};
(async () => {
  await settle();
  for (const [btn, view] of [["pageHome", "homeView"], ["pageTrade", "tradeLayout"], ["pageMarket", "marketView"], ["pageTelemetry", "telemetry"], ["pageResearch", "research"]]) {
    byId(btn).fire("click"); await settle(); seen[view] = byId(view).textContent;
  }
  byId("pageMarket").fire("click"); seen.tabSwitch = !byId("marketView").hidden && byId("homeView").hidden;
  byId("pageTrade").fire("click");
  byId("drawerSettings").fire("click"); await settle(); seen.settingsOpen = byId("settingsDlg").open;
  seen.cats = ["Ana", "Rules", "Doc", "Svc", "Ctl"].map((c) => { byId("setTab" + c).fire("click"); return !byId("set" + c).hidden; });
  await settle(); seen.settings = byId("settingsDlg").textContent;
  byId("settingsClose").fire("click"); seen.settingsClosed = !byId("settingsDlg").open;
  byId("rosterAll").fire("click"); seen.roster = byId("roster").textContent;
  seen.cards = byId("roster").querySelectorAll(".agent-card").length;
  seen.deploy = byId("deployCount").textContent + byId("stepper").textContent;
  seen.floor = byId("feed").textContent; seen.strip = byId("anipStrip").textContent;
  byId("fltOrders").fire("click"); seen.floorOrders = byId("feed").textContent; byId("fltAll").fire("click");
  byId("tabWork").fire("click"); seen.work = [byId("feed").hidden, byId("workCard").hidden]; byId("tabTrade").fire("click");
  for (const id of ["paneNews", "paneFut", "paneJournal", "paneChart"]) { byId(id).fire("click"); await settle(); seen[id] = byId("paneBody").textContent; }
  byId("pageResearch").fire("click");
  for (const id of ["pageDsl", "pageOpt", "pageReports", "pagePerf", "pageAlpha"]) { byId(id).fire("click"); await settle(); seen[id] = byId("research").textContent; }
  byId("tabDev").fire("click"); byId("tabTrade").fire("click"); byId("replayBtn").fire("click"); byId("replayBtn").fire("click");
  byId("orgBtn").fire("click"); await settle(); seen.org = byId("orgBody").textContent; seen.orgInModal = byId("settingsDlg").open && !byId("setOrg").hidden;
  byId("drawerPalette").fire("click"); byId("podSheetBtn").fire("click");
  EventSource.last.on.snapshot({ data: JSON.stringify(FIXTURES["/api/snapshot"]) });
  EventSource.last.on.telemetry({ data: JSON.stringify(FIXTURES["/api/telemetry"]) });
  EventSource.last.on.quote({ data: JSON.stringify({ quotes: { AAPL: { last: 1 } } }) });
  timers.slice().forEach((f) => { try { f(); } catch (e) { errors.push("timer: " + e); } }); await settle();
  seen.sys = byId("sysBox").textContent; seen.pc = byId("pcBox").textContent; seen.perf = byId("perfBoxMesh").textContent; seen.routing = byId("routingBox").textContent;
  byId("setTabPc").fire("click"); await settle(); seen.pcModal = !byId("setPc").hidden && byId("pcModal").textContent.length > 0;
  byId("themeLight").fire("click"); seen.light = document.documentElement.attrs["data-theme"];
  byId("themeSystem").fire("click"); seen.system = [document.documentElement.attrs["data-theme"] === undefined, localStorage.d.qta_theme];
  byId("viewLive").fire("click"); await settle();
  seen.liveStartDisabled = byId("startBtn").disabled;
  seen.liveAnalysisDisabled = document.querySelectorAll("button[data-cmd]").filter((b) => /^run_|^refresh_telemetry$/.test(b.dataset.cmd)).map((b) => b.disabled);
  seen.sessionDisabled = byId("sessionBtn").disabled;
  emit(JSON.stringify({ errors, seen, calls, sse: EventSource.last.url }));
})().catch((e) => emit(JSON.stringify({ errors: ["driver: " + e + " " + e.stack] })));
"""


class Tree(HTMLParser):
    VOID = {"meta", "link", "input", "br", "img"}

    def __init__(self, text):
        super().__init__()
        self.root = {"tag": "html", "attrs": {}, "text": "", "kids": []}
        self.stack = [self.root]
        self.feed(text)

    def handle_starttag(self, tag, attrs):
        if tag == "html":
            return
        node = {"tag": tag, "attrs": dict(attrs), "text": "", "kids": []}
        self.stack[-1]["kids"].append(node)
        if tag not in self.VOID:
            self.stack.append(node)

    def handle_endtag(self, tag):
        if tag not in self.VOID and tag != "html":
            self.stack.pop()

    def handle_data(self, data):
        if data.strip():
            self.stack[-1]["text"] += data.strip()


def bundle():
    """모듈을 즉시 실행 함수로 감싸 jsc 한 파일로 만든다."""
    out = [read(WEB / "trading.js"), read(WEB / "avatars.js")]
    name = lambda p: "M_" + p.stem
    for rel in ("store", "ui", "api", "chart", "views/desk", "views/market", "views/mesh", "views/research", "views/control", "views/home"):
        path = WEB / "js" / f"{rel}.js"
        src = read(path)
        body = IMPORT.sub(lambda m: f"const {{{m[1]}}} = M_{Path(m[2]).stem};", src)
        body = re.sub(r"^export\s+", "", body, flags=re.M)
        out.append(f"const {name(path)} = (() => {{\n{body}\nreturn {{{', '.join(EXPORT.findall(src))}}};\n}})();")
    app = re.sub(r'import\("\./js/(?:views/)?(\w+)\.js"\)', r"Promise.resolve(M_\1)", read(WEB / "app.js"))
    return "\n".join(out + [app])


def home_fixture():
    import home_view
    j = {"rankings": {"KR|TOSS_SECURITIES_TRADING_AMOUNT|realtime": {"rankedAt": "2026-12-18T10:00:00+09:00", "rows": [
        {"rank": 1, "symbol": "005930", "currency": "KRW", "last": 70000.0, "rate": 0.01, "volume": 1.0, "amount": 70000.0}]}},
        "stocks": {"005930": {"name": "삼성전자", "shares": 10.0}}}
    return {"cards": home_view.cards(j, {}), "ranking": home_view.ranking(j, "all", "tamount", "realtime"), "schedule": [], "calendar": {},
            "sectors": {}, "sector_stocks": {}, "investor": {}, "investor_rank": {}, "errors": {}, "asof": None, "fx": None}


def test_every_screen_renders_with_server_payloads(srv, tmp_path):
    if not JSC.exists():
        pytest.skip("jsc 는 macOS 에만 있다")
    cookie = login(srv.port)[1]
    fixtures = {}
    for url in API_GETS:
        if "xlsx" in url:
            continue
        status, _, body = call(srv.port, "GET", url, cookie=cookie)
        assert status == 200, url
        fixtures[url.split("?")[0]] = body
    fixtures["/api/market_home"] = home_fixture()
    fixtures["/api/market_stock"] = {"symbol": "005930", "info": {"name": "삼성전자"}, "candles": [[1, 1, 2, 1, 2, 3]], "last": 2, "currency": "KRW",
                                    "book": {"asks": [{"price": "3", "volume": "1"}], "bids": []}, "trades": [], "warnings": [], "investor": []}
    fixtures["/api/me"] = {"user": "alice", "label": "관리자", "has_admin": True}
    belief = {"symbol": "AAPL", "model_family": "claude", "p_up": 0.6, "expected_return_bps": 30, "return_std_bps": 100,
              "epistemic_uncertainty": 0.2, "falsification_trigger": "200일선 이탈"}
    fixtures["/api/telemetry"]["anip"] = {"symbols": {"AAPL": {"beliefs": [belief], "stress": [{"penalties": {"liquidity_cliff": 0.4}, "veto_request": True}],
        "fused": {"p_up": 0.6, "expected_return_bps": 30, "jsd": 0.1, "size_multiplier": 0.8, "family_p_up": {"claude": 0.6, "gemini": 0.55}}, "stress_multiplier": 0.9, "kelly": 0.04}}}
    fixtures["/api/watchdog"] = {"alerts": [{"ts": "2026-12-17T10:00:00", "symbol": "AAPL", "kind": "STOP", "reason": "손절 근접", "rule": "r", "action": "a"}]}
    script = tmp_path / "bundle.js"
    tree = json.dumps(Tree(HTML).root, ensure_ascii=False)
    script.write_text(f"const TREE = {tree};\nconst FIXTURES = {json.dumps(fixtures, ensure_ascii=False)};\n{FAKE_DOM}\n{bundle()}\n{DRIVER}", encoding="utf-8")
    done = subprocess.run([str(JSC), str(script)], capture_output=True, text=True, timeout=90)
    assert done.stdout.strip(), done.stderr
    out = json.loads(done.stdout.strip().splitlines()[-1])
    assert out["errors"] == []
    seen = out["seen"]
    assert "AAPL" in seen["telemetry"] and "LONG" in seen["telemetry"] and "200일선 이탈" in seen["telemetry"]
    assert "손절 근접" in seen["tradeLayout"] and "MGC" in seen["paneFut"]
    assert seen["liveAnalysisDisabled"] == [True] * 7
    assert "산하 " in seen["org"] and seen["liveStartDisabled"] is True and out["sse"] == "/api/stream?view=live"
    assert {"/api/chart", "/api/book", "/api/alpha_dsl", "/api/reports", "/api/performance"} <= {c[0].split("?")[0] for c in out["calls"]}
    assert seen["tabSwitch"] is True and "삼성전자" in seen["homeView"] and "Nasdaq" not in seen["homeView"]
    assert seen["settingsOpen"] and seen["settingsClosed"] and all(seen["cats"]) and "운용 제어" in seen["settings"]
    assert seen["orgInModal"] and seen["sessionDisabled"] is True
    assert "06 " in seen["roster"] and "25 " in seen["roster"] and "Antigravity" in seen["roster"] and "Codex" in seen["roster"]
    assert ("26명" in seen["deploy"] or "가동 중" in seen["deploy"]) and "18 검증" in seen["deploy"]
    assert "VETO" in seen["floor"] or "승인" in seen["floor"] or "아직 토론 기록" in seen["floor"]
    assert "AAPL" in seen["strip"] and "Claude" in seen["strip"]
    assert seen["work"] == [True, False]
    assert seen["cards"] >= 26 and seen["pcModal"]
    assert seen["sys"] and seen["pc"] and seen["perf"] and seen["routing"]
    assert seen["light"] == "light" and seen["system"] == [True, "system"]

def test_v12_topbar_bento_and_tokens():
    root = Path(__file__).resolve().parents[1] / "dashboard"
    html = (root / "index.html").read_text(encoding="utf-8")
    header = html[html.index("<header"):html.index("</header>")]
    assert re.findall(r'id="(\w+)"', header) == ["pageHome", "pageTrade", "navTradeBadge", "pageMarket", "navMarketBadge", "pageTelemetry", "navTelemetryBadge", "pageResearch", "navResearchBadge",
                                                   "drawerSettings", "settingsDot", "bookPill", "bookText", "haltPill", "sseDot", "sseText", "drawerPalette"]
    assert not any(i in html for i in ('id="settingsBtn"', 'id="extAi"', 'id="barState"', 'id="teleGrid"'))
    for box in ("beliefStream", "aiUsage", "routingBox", "perfBoxMesh", "pcBox", "regimeBox", "rmtBox",
                "calib", "gateBox", "mixBox", "cmeBox"):
        assert f'id="{box}"' in html
    tokens = (root / "css/tokens.css").read_text(encoding="utf-8")
    assert '[data-theme="light"]' in tokens and "prefers-color-scheme: light" in tokens
    assert "--bg:#101013" in tokens and "--bg:#f5f5f7" in tokens
    assert "--acc:#f2f2f2" in tokens and "--acc:#1d1d1d" in tokens  # 무채색 액센트
    assert "repeat(6,minmax(0,1fr))" in (root / "css/layout.css").read_text(encoding="utf-8")

def test_every_dashboard_asset_is_served():
    """화면이 참조하는 css/js 가 서버 허용 목록에 없으면 404 로 화면이 뜨지 않는다."""
    import dashboard
    root = dashboard.common.ROOT / "dashboard"
    files = [p.relative_to(root).as_posix() for p in root.rglob("*")
             if p.suffix in (".css", ".js") and "vendor" not in p.parts]
    assert [f for f in files if "/" + f not in dashboard.STATIC_FILES] == []
    assert all((root / f).is_file() for f, _ in dashboard.STATIC_FILES.values())


def test_v12_review_labels():
    js = ROOT / "dashboard" / "js"
    assert "모의 장부 기준" in (js / "ui.js").read_text(encoding="utf-8")
    mesh = (js / "views" / "mesh.js").read_text(encoding="utf-8")
    assert "kst(w.resets)" in mesh and "통과(누적)" in mesh
