"use strict";
/* 에이전트 26명의 프로필 아이콘. 역할을 상징하는 선 그림을 DOM 으로 그린다(문자열 HTML 을 쓰지 않는다). */
(function () {
  const NS = "http://www.w3.org/2000/svg";
  const P = (d) => ({ t: "path", a: { d } });
  const C = (cx, cy, r, extra) => ({ t: "circle", a: Object.assign({ cx, cy, r }, extra || {}) });
  const L = (x1, y1, x2, y2) => ({ t: "line", a: { x1, y1, x2, y2 } });
  const R = (x, y, w, h, rx) => ({ t: "rect", a: { x, y, width: w, height: h, rx: rx || 1.5 } });
  /* 24x24 격자, 선 두께 1.7 */
  const GLYPH = {
    "00": [P("M4 17h16M5 17 4 7l5 4 3-6 3 6 5-4-1 10")],                                                      // 총괄: 왕관
    "01": [C(10.5, 10.5, 5.5), L(14.6, 14.6, 20, 20), P("M8 12.5v-2M10.5 12.5V8.5M13 12.5v-3")],          // 펀더멘털: 돋보기+막대
    "02": [L(7, 4, 7, 20), R(5, 8, 4, 7), L(17, 3, 17, 18), R(15, 6, 4, 8)],                                 // 기술적: 캔들
    "03": [C(12, 12, 8.5), P("M3.5 12h17M12 3.5c3 2.6 3 14.4 0 17M12 3.5c-3 2.6-3 14.4 0 17")],              // 매크로: 지구
    "04": [P("M4 5h16v10H10l-4 4v-4H4z"), P("M7 10h2l1.2-2 1.8 4 1.2-2H17")],                                // 센티먼트: 말풍선+맥박
    "05": [P("M4 6c0 5 3 7 8 7s8-2 8-7"), P("M8 13v4.5a4 4 0 0 0 8 0V13"), C(10.3, 16.3, .6), C(13.7, 16.3, .6)], // 황소: 뿔
    "06": [C(12, 13, 6.5), C(6.6, 6.8, 2.4), C(17.4, 6.8, 2.4), C(10, 12, .7), C(14, 12, .7), P("M10.5 15.2h3")], // 곰
    "07": [P("M7 4h10l4 5-9 11L3 9z"), P("M3 9h18M9.5 4 8 9l4 11M14.5 4 16 9l-4 11")],                        // 가치: 보석
    "08": [C(12, 12, 8.5), P("M15.5 8.5l-2 5-5 2 2-5z")],                                                    // 항해사: 나침반
    "09": [P("M12 21v-8"), P("M12 13c0-4-2.5-6-7-6 0 4 2.5 6 7 6z"), P("M12 15c0-3.2 2-5 6-5 0 3.4-2 5-6 5z")], // 성장: 새싹
    "10": [P("M7 17V9a5 5 0 0 1 10 0v2"), P("M14 8l3 3 3-3")],                                               // 역발상: 유턴
    "11": [C(12, 12, 8.5), P("M12 3.5V12h8.5"), P("M12 12l-6 6")],                                           // 설계자: 파이
    "12": [P("M3.5 12a8.5 8 0 0 1 17 0z"), P("M12 12v6.5a1.8 1.8 0 0 1-3.6 0"), L(12, 3.5, 12, 4.5)],       // 방어 건축가: 우산
    "13": [C(12, 12.5, 7.5), P("M12 8.5V12.5l3 2"), P("M4 4.5v4h4")],                                        // 과거 탐문가: 되감기
    "14": [P("M12 4l9 16H3z"), L(12, 10, 12, 14), C(12, 17, .6)],                                            // 비평가: 경고
    "15": [C(12, 12, 8.5), P("M8 12.3l2.8 2.8L16.3 9.5")],                                                   // 초록불: 체크
    "16": [C(8.5, 12, 3.8), P("M12.3 12H21M17 12v3M20 12v2.5")],                                             // 열쇠지기: 열쇠
    "17": [P("M13 3 5 13.5h6L10 21l8-10.5h-6z")],                                                            // 토큰 절약: 번개
    "18": [P("M12 3l7.5 3v5.5c0 4.6-3.2 7.8-7.5 9.5C7.7 19.3 4.5 16.1 4.5 11.5V6z"), L(8.5, 12, 15.5, 12)], // 거부권자: 방패
    "19": [P("M3.5 11.5 20.5 4l-4 16-4.5-6.5z"), L(12, 13.5, 20.5, 4)],                                   // 집행: 종이비행기
    "20": [P("M4 14V9.5L17 5v14L4 14.5z"), P("M7.5 14.6 9 19.5h2.5l-1-4.2"), L(20, 9, 21, 9), L(20, 15, 21, 15)], // 리포터: 확성기
    "21": [P("M2.5 12s3.5-6 9.5-6 9.5 6 9.5 6-3.5 6-9.5 6-9.5-6-9.5-6z"), C(12, 12, 2.8)],                     // 감시원: 눈
    "22": [R(4, 4, 16, 16, 2), P("M8 9h8M8 13h8M8 17h5")],                                                  // 기사 서류: 신문
    "23": [P("M4 4h12v9H9l-3 3v-3H4z"), P("M19 9h1v9h-2v3l-3-3h-4")],                                       // 게시글 서류: 겹친 말풍선
    "24": [R(4, 6, 16, 14, 2), P("M4 10h16M8 4v4M16 4v4")],                                                  // 일정 서류: 달력
    "25": [P("M10 14a4 4 0 0 0 5.7 0l3-3a4 4 0 0 0-5.7-5.7l-1 1"), P("M14 10a4 4 0 0 0-5.7 0l-3 3a4 4 0 0 0 5.7 5.7l1-1")], // 링크 서류: 고리
    "GM-P": [P("M12 4l2 6 6 2-6 2-2 6-2-6-6-2 6-2z")], // Gemini 상위 모델: 네 갈래 별
    "GM-F": [P("M13 3 6 13h5l-1 8 8-11h-5z")], // Gemini 경량 모델: 번개
    "AG-C": [P("M12 4 4 19h16z"), P("M8.5 19 12 12l3.5 7")], // 안티그래비티 Claude: 상승 삼각
    "AG-T": [P("M4 7h9M8.5 4v3M6 7c1 5 4 8 7 9M12 7c-1 5-4 8-8 9"), P("M13 20l4-9 4 9M14.5 17h5")], // 번역
    "CX-1": [P("M9 7 4 12l5 5M15 7l5 5-5 5")], // Codex: 코드 괄호
    "CX-2": [P("M7 3h7l4 4v14H7z"), P("M14 3v5h4"), P("M10 13h5M10 17h5")], // Codex: 문서
  };
  const HUE = { chief: 46, analysis: 205, debate: 268, decide: 32, dev: 168, watch: 190, backoffice: 222 };
  const SPECIAL = { "05": 142, "06": 4, "18": 12, "19": 48, "GM-P": 222, "GM-F": 192, "AG-C": 282, "AG-T": 316, "CX-1": 152, "CX-2": 96 };
  function el(def) {
    const n = document.createElementNS(NS, def.t);
    for (const k in def.a) n.setAttribute(k, def.a[k]);
    return n;
  }
  /* 파랑 대역(170~275도)은 보라~빨강 쪽으로 옮긴다 */
  function noBlue(h) { const v = ((h % 360) + 360) % 360; return v >= 170 && v < 275 ? (v + 110) % 360 : v; }

  function make(agent, size) {
    const id = agent.id;
    const hue = SPECIAL[id] !== undefined ? SPECIAL[id] : (HUE[agent.team] ?? 215) + (((parseInt(id, 10) || 0) * 7) % 22) - 10;
    const s = document.createElementNS(NS, "svg");
    s.setAttribute("viewBox", "0 0 40 40");
    s.setAttribute("class", "avatar");
    s.setAttribute("aria-hidden", "true");
    if (size) { s.style.width = size + "px"; s.style.height = size + "px"; }
    const g = document.createElementNS(NS, "linearGradient");
    const gid = "ag" + id + "_" + Math.floor(Math.random() * 1e6);
    g.setAttribute("id", gid); g.setAttribute("x1", "0"); g.setAttribute("y1", "0"); g.setAttribute("x2", "1"); g.setAttribute("y2", "1");
    [["0", `hsl(${noBlue(hue)} 78% 62%)`], ["1", `hsl(${noBlue(hue + 28)} 70% 36%)`]].forEach(([o, c]) => {
      const st = document.createElementNS(NS, "stop"); st.setAttribute("offset", o); st.setAttribute("stop-color", c); g.appendChild(st);
    });
    const defs = document.createElementNS(NS, "defs"); defs.appendChild(g); s.appendChild(defs);
    const bg = document.createElementNS(NS, "circle");
    bg.setAttribute("cx", "20"); bg.setAttribute("cy", "20"); bg.setAttribute("r", "20"); bg.setAttribute("fill", `url(#${gid})`);
    s.appendChild(bg);
    const gl = document.createElementNS(NS, "g");
    gl.setAttribute("transform", "translate(8 8)");
    gl.setAttribute("fill", "none"); gl.setAttribute("stroke", "#fff"); gl.setAttribute("stroke-width", "1.7");
    gl.setAttribute("stroke-linecap", "round"); gl.setAttribute("stroke-linejoin", "round");
    (GLYPH[id] || []).forEach((d) => gl.appendChild(el(d)));
    s.appendChild(gl);
    return s;
  }
  window.Avatars = { make, ids: Object.keys(GLYPH) };
})();
