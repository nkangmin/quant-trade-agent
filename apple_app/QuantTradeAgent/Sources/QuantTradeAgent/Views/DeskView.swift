import Charts
import SwiftUI

struct DeskView: View {
    @Environment(QuantAPIClient.self) private var client
    @State private var alerts: [WatchAlert] = []

    var body: some View {
        List {
            ErrorSection()
            if let snap = client.snapshot {
                if let p = snap.portfolio { portfolio(p) } else { Text("장부 자료가 없습니다.") }
                status(snap)
                if let results = snap.executions?.results, !results.isEmpty {
                    Section("최근 체결 \(snap.executions?.mode ?? "")") {
                        ForEach(Array(results.enumerated()), id: \.offset) { _, e in
                            Row(title: "\(e.side ?? "") \(e.ticker ?? "") \(e.status ?? "")",
                                value: "\(e.filledQty.num(4)) @ \(e.avgPrice.usd)")
                        }
                    }
                }
                if !alerts.isEmpty {
                    Section("감시 알림") {
                        ForEach(Array(alerts.suffix(10).reversed().enumerated()), id: \.offset) { _, a in
                            Note(title: "\(a.symbol ?? "") \(a.reason ?? a.kind ?? "")", detail: a.ts)
                        }
                    }
                }
                if !snap.work.isEmpty {
                    Section("작업 기록") {
                        ForEach(Array(snap.work.suffix(8).reversed().enumerated()), id: \.offset) { _, w in
                            Note(title: w.text ?? "", detail: w.ts, color: w.status == "fail" ? .red : .primary)
                        }
                    }
                }
            } else {
                ProgressView()
            }
        }
        .refreshable { await client.refresh() }
        .task(id: client.telemetryTick) {
            if let w: Watchdog = try? await client.get("/api/watchdog") { alerts = w.alerts }
        }
    }

    @ViewBuilder private func portfolio(_ p: Portfolio) -> some View {
        Section("모의 장부") {
            Row(title: "평가액", value: p.equity.usd)
            Row(title: "현금", value: p.cash.usd)
            Row(title: "당일 손익", value: "\(p.dayPnl.usd) (\(p.dayPct.pct))", color: p.dayPct.tone)
            Row(title: "누적 손익", value: "\(p.totalPnl.usd) (\(p.totalPct.pct))", color: p.totalPct.tone)
            Row(title: "낙폭", value: p.drawdown.pct)
            Row(title: "위험자산 비중", value: "\(p.equityWeight.pct) / 상한 \(p.regimeCap.pct)")
            if p.halted == true { Label("긴급 정지 중", systemImage: "hand.raised.fill").foregroundStyle(.red) }
            let points = p.history.compactMap { h in h.date.flatMap { d in h.equity.map { (d, $0) } } }
            if points.count > 1 {
                Charts.Chart(points, id: \.0) { point in
                    LineMark(x: .value("날짜", point.0), y: .value("평가액", point.1))
                }
                .chartYScale(domain: .automatic(includesZero: false))
                .chartXAxis(.hidden)
                .frame(height: 140)
            }
        }
        if let g = p.goal {
            Section("당일 손실 예산") {
                Row(title: "당일 수익률", value: g.dayReturn.pct, color: g.dayReturn.tone)
                Row(title: "실현·평가 손실", value: g.lost.usd)
                Row(title: "보유 손절 위험", value: g.openRisk.usd)
                Row(title: "남은 예산", value: g.left.usd)
                Row(title: "목표 / 손실 한도", value: "+\(g.target.pct) / -\(g.limit.pct)")
            }
        }
        Section("보유 종목") {
            if p.holdings.isEmpty { Text("없음").foregroundStyle(.secondary) }
            ForEach(p.holdings) { h in
                VStack(alignment: .leading) {
                    Row(title: "\(h.ticker) \(h.name ?? "")", value: "\(h.value.usd) (\(h.pnlPct.pct))", color: h.pnlPct.tone)
                    Text("\(h.qty.num(4))주 · 평단 \(h.avg.usd) · 현재 \(h.last.usd) · 손절 \(h.stop.usd) · 비중 \(h.weight.pct)")
                        .font(.caption).foregroundStyle(.secondary)
                }
            }
        }
    }

    private func status(_ snap: Snapshot) -> some View {
        Section("상태") {
            Row(title: "운용 규칙", value: snap.status?.modeKo ?? snap.status?.mode ?? "-")
            if let regime = snap.market?.regime { Row(title: "국면", value: snap.regimeKo[regime] ?? regime) }
            Row(title: "단계", value: snap.status?.stage ?? "-")
            if let replay = snap.status?.replay { Row(title: "재현", value: replay, color: .orange) }
            if let run = snap.cycle?.run { Row(title: "사이클", value: "\(run.status ?? "-") \(run.stage ?? "")") }
            if let e = snap.cycle?.run?.lastError { Text(e).foregroundStyle(.red) }
            Row(title: "서버 시각", value: snap.serverTime ?? "-")
        }
    }
}
