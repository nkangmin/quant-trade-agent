import SwiftUI

struct AIMeshView: View {
    @Environment(QuantAPIClient.self) private var client

    var body: some View {
        List {
            ErrorSection()
            beliefs
            if let tel = client.telemetry, !tel.telemetry.isEmpty {
                Section("텔레메트리") {
                    ForEach(tel.telemetry.keys.sorted(), id: \.self) { key in
                        Note(title: key, detail: tel.telemetry[key]?.summary)
                    }
                }
            }
            if let talk = client.snapshot.map({ $0.messages + $0.talk }), !talk.isEmpty {
                Section("에이전트 대화") {
                    ForEach(Array(talk.suffix(20).reversed().enumerated()), id: \.offset) { _, m in
                        Note(title: m.text ?? "", detail: "\(m.agent ?? "") \(name(m.agent)) · \(m.ts?.value ?? "")")
                    }
                }
            }
            if let agents = client.snapshot?.agents, !agents.isEmpty {
                Section("조직 \(agents.count)") {
                    ForEach(agents) { a in
                        Note(title: "\(a.id) \(a.name ?? "") · \(a.role ?? "")",
                             detail: [a.team, a.model].compactMap { $0 }.joined(separator: " · "))
                    }
                }
            }
            if let tools = client.telemetry?.usageBoard?.tools, !tools.isEmpty {
                Section("사용량") {
                    ForEach(Array(tools.enumerated()), id: \.offset) { _, t in
                        Note(title: t.name ?? "-",
                             detail: t.windows.map { "\($0.label?.value ?? "") 남음 \($0.left?.value ?? "-")" }.joined(separator: " · "))
                    }
                }
            }
        }
        .refreshable { await client.refresh() }
    }

    @ViewBuilder private var beliefs: some View {
        let symbols = client.telemetry?.anip?.symbols ?? [:]
        if symbols.isEmpty {
            Section("ANIP 믿음") { Text("자료 없음").foregroundStyle(.secondary) }
        }
        ForEach(symbols.keys.sorted(), id: \.self) { symbol in
            if let e = symbols[symbol] {
                Section("ANIP \(symbol)") {
                    if let f = e.fused, f.ok != false {
                        Row(title: "융합 상승확률", value: f.pUp.pct)
                        Row(title: "기대수익(bps)", value: f.expectedReturnBps.num(1), color: f.expectedReturnBps.tone)
                        Row(title: "불확실성 / JSD", value: "\(f.epistemicUncertainty.num()) / \(f.jsd.num(3))")
                        Row(title: "크기 배수 × 스트레스", value: "\(f.sizeMultiplier.num()) × \(e.stressMultiplier.num())")
                        Row(title: "켈리", value: e.kelly.num(3))
                        if !f.familiesMissing.isEmpty { Row(title: "빠진 계열", value: f.familiesMissing.joined(separator: ", "), color: .orange) }
                        if f.needMoreData == true { Text("의견 불일치: 자료가 더 필요합니다.").foregroundStyle(.orange) }
                    } else {
                        Text(e.fused?.reason ?? "융합 결과 없음").foregroundStyle(.secondary)
                    }
                    ForEach(Array(e.beliefs.enumerated()), id: \.offset) { _, b in
                        Note(title: "\(b.modelFamily ?? "-") \(b.agentId ?? "") · p \(b.pUp.num()) · \(b.expectedReturnBps.num(0))bps",
                             detail: b.falsificationTrigger.map { "무효화: \($0)" })
                    }
                }
            }
        }
    }

    private func name(_ id: String?) -> String {
        client.snapshot?.agents.first { $0.id == id }?.name ?? ""
    }
}
