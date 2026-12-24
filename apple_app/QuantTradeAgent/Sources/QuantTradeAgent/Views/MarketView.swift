import Charts
import SwiftUI

struct MarketView: View {
    @Environment(QuantAPIClient.self) private var client
    @State private var symbol = ""
    @State private var input = ""
    @State private var tf = "d"
    @State private var tickers: [Ticker] = []
    @State private var chart: Chart?
    @State private var book: OrderBook?
    @State private var micro: Microstructure?
    @State private var tca: TCA?
    @State private var error: String?

    private static let frames = ["m1", "m5", "m15", "m30", "h1", "d", "w", "mo"]

    var body: some View {
        List {
            ErrorSection(message: error)
            Section {
                if !tickers.isEmpty {
                    Picker("종목", selection: $symbol) {
                        if !tickers.contains(where: { $0.symbol == symbol }) { Text(symbol).tag(symbol) }
                        ForEach(tickers, id: \.symbol) { Text($0.symbol).tag($0.symbol) }
                    }
                }
                TextField("다른 종목(예: AAPL)", text: $input)
                    .autocorrectionDisabled()
                    #if os(iOS)
                    .textInputAutocapitalization(.characters)
                    #endif
                    .onSubmit {
                        let s = input.trimmingCharacters(in: .whitespaces).uppercased()
                        if !s.isEmpty { symbol = s; input = "" }
                    }
                Picker("봉", selection: $tf) { ForEach(Self.frames, id: \.self) { Text($0).tag($0) } }
                    .pickerStyle(.segmented)
            }
            if let chart, !chart.candles.isEmpty {
                Section("\(symbol) · \(chart.source ?? "") \(chart.asof ?? "")") {
                    CandleChart(candles: Array(chart.candles.suffix(90)), lines: chart.lines)
                }
            } else if !symbol.isEmpty {
                Text("봉 자료가 없습니다.").foregroundStyle(.secondary)
            }
            if let book { orderBook(book) }
            microstructure
            if let tca {
                Section("TCA 평균 (bps, \(tca.count ?? 0)건)") {
                    Row(title: "지연", value: (tca.averages?.delayBps).num())
                    Row(title: "스프레드", value: (tca.averages?.spreadBps).num())
                    Row(title: "시장 충격", value: (tca.averages?.impactBps).num())
                    Row(title: "타이밍", value: (tca.averages?.timingBps).num())
                    Row(title: "합계", value: (tca.averages?.totalTcaBps).num())
                }
            }
        }
        .task {
            if let t: Tickers = try? await client.get("/api/tickers") { tickers = t.tickers }
            if symbol.isEmpty { symbol = client.snapshot?.status?.focus ?? tickers.first?.symbol ?? "SPY" }
        }
        .task(id: "\(symbol)|\(tf)") { await loadChart() }
        .task(id: "\(symbol)|\(client.quoteTicks[symbol] ?? 0)") { await loadBook() }
        .task(id: client.telemetryTick) { tca = try? await client.get("/api/tca") }
        .refreshable {
            await loadChart()
            await loadBook()
        }
    }

    private func loadChart() async {
        guard !symbol.isEmpty else { return }
        if chart?.symbol != symbol || chart?.tf != tf { chart = nil }
        do {
            chart = try await client.get("/api/chart", query: ["symbol": symbol, "tf": tf])
            error = nil
        } catch is CancellationError {
        } catch {
            if !Task.isCancelled { self.error = error.localizedDescription }
        }
    }

    private func loadBook() async {
        guard !symbol.isEmpty else { return }
        if book?.symbol != symbol { book = nil; micro = nil }
        let newBook: OrderBook? = try? await client.get("/api/book", query: ["symbol": symbol])
        let newMicro: MicrostructureResponse? = try? await client.get("/api/microstructure", query: ["symbol": symbol])
        if Task.isCancelled { return }
        book = newBook
        micro = newMicro?.data
    }

    private func orderBook(_ b: OrderBook) -> some View {
        Section("호가 · 스프레드 \(b.spread.num(4))\(b.estimated == true ? " · 추정" : "")") {
            if let note = b.note { Text(note).font(.caption).foregroundStyle(.secondary) }
            if b.asks.isEmpty && b.bids.isEmpty {
                Text("호가 없음").foregroundStyle(.secondary)
            } else {
                let peak = max((b.asks + b.bids).map(\.volume).max() ?? 1, 1)
                ForEach(Array(b.asks.prefix(10).reversed().enumerated()), id: \.offset) { _, l in level(l, peak, .red) }
                Row(title: "현재가", value: (b.quote?.last).usd)
                ForEach(Array(b.bids.prefix(10).enumerated()), id: \.offset) { _, l in level(l, peak, .green) }
            }
        }
    }

    private func level(_ l: BookLevel, _ peak: Double, _ color: Color) -> some View {
        HStack {
            Text(l.price.formatted(.number.precision(.fractionLength(2)))).foregroundStyle(color)
            Spacer()
            Text(l.volume.formatted())
        }
        .monospacedDigit()
        .background(alignment: .trailing) {
            GeometryReader { geo in
                color.opacity(0.12)
                    .frame(width: geo.size.width * min(max(l.volume / peak, 0), 1))
                    .frame(maxWidth: .infinity, alignment: .trailing)
            }
        }
    }

    @ViewBuilder private var microstructure: some View {
        Section("미시구조") {
            if let m = micro {
                Row(title: "호가 불균형 L1 / L5 / L10", value: "\(m.obiL1.num()) / \(m.obiL5.num()) / \(m.obiL10.num())")
                Row(title: "마이크로프라이스", value: m.microprice.usd)
                Row(title: "마이크로 우위(bps)", value: m.micropriceEdgeBps.num())
                Row(title: "스프레드(bps)", value: m.spreadBps.num())
                Row(title: "깊이 회복력", value: m.depthResilience.num())
                Row(title: "체결 불균형", value: m.tradeFlowImbalance.num())
                Row(title: "VPIN", value: m.vpin.num())
                if m.liquidityCliff == true { Text("유동성 절벽 경고").foregroundStyle(.red) }
            } else {
                Text("자료 없음").foregroundStyle(.secondary)
            }
        }
    }
}

/// x 는 봉 순번: 휴장 시간이 빈칸으로 벌어지지 않는다.
private struct CandleChart: View {
    let candles: [Candle]
    let lines: [PriceLine]

    var body: some View {
        let low = candles.map(\.low).min() ?? 0
        let high = candles.map(\.high).max() ?? 1
        let pad = max((high - low) * 0.05, 0.01)
        let width = MarkDimension.ratio(0.7)
        Charts.Chart {
            ForEach(Array(candles.enumerated()), id: \.offset) { i, c in
                let color: Color = c.close >= c.open ? .green : .red
                RuleMark(x: .value("봉", i), yStart: .value("저가", c.low), yEnd: .value("고가", c.high))
                    .foregroundStyle(color)
                RectangleMark(x: .value("봉", i), yStart: .value("시가", c.open),
                              yEnd: .value("종가", c.close == c.open ? c.close + pad * 0.05 : c.close), width: width)
                    .foregroundStyle(color)
            }
            ForEach(Array(lines.filter { $0.price >= low - pad && $0.price <= high + pad }.enumerated()), id: \.offset) { _, line in
                RuleMark(y: .value("가격", line.price))
                    .foregroundStyle(.secondary)
                    .lineStyle(StrokeStyle(lineWidth: 1, dash: [4]))
                    .annotation(position: .top, alignment: .leading) { Text(line.label ?? "").font(.caption2) }
            }
        }
        .chartXScale(domain: -1...max(candles.count, 1))
        .chartYScale(domain: (low - pad)...(high + pad))
        .chartXAxis {
            AxisMarks(values: .automatic(desiredCount: 4)) { value in
                if let i = value.as(Int.self), candles.indices.contains(i) {
                    AxisValueLabel { Text(label(candles[i].time)) }
                }
            }
        }
        .frame(height: 280)
    }

    /// 분봉 time 은 서버가 KST 만큼 더한 epoch 라 UTC 로 읽어야 KST 가 된다.
    private func label(_ time: FlexString) -> String {
        guard let t = time.number else { return String(time.value.suffix(5)) }
        var style = Date.FormatStyle.dateTime.hour(.twoDigits(amPM: .omitted)).minute(.twoDigits)
        style.timeZone = .gmt
        return Date(timeIntervalSince1970: t).formatted(style)
    }
}
