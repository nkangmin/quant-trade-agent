import SwiftUI

struct ResearchView: View {
    @Environment(QuantAPIClient.self) private var client
    @State private var research: Research?
    @State private var reports: [Report] = []
    @State private var error: String?

    var body: some View {
        List {
            ErrorSection(message: error)
            if let r = research {
                Section("판정") {
                    Row(title: "결과", value: r.verdict ?? "-", color: r.verdict == "REJECTED" ? .red : .primary)
                    if let reason = r.reason { Text(reason).font(.callout) }
                    if let t = r.trials { Row(title: "실행 / 시도 / 통과", value: "\(t.runs ?? 0) / \(t.tried ?? 0) / \(t.passed ?? 0)") }
                    Row(title: "알파랩", value: r.alphaLab?.label ?? "-")
                }
                Section("관문") {
                    ForEach(Array(r.gates.enumerated()), id: \.offset) { _, g in
                        Note(title: "\(g.status ?? "-") · \(g.name ?? "")", detail: g.about)
                    }
                }
                Section("가설") {
                    ForEach(Array(r.hypotheses.enumerated()), id: \.offset) { _, h in
                        Note(title: "\(h.id ?? "") \(h.name ?? "")", detail: "\(h.status ?? "") \(h.reason ?? "")")
                    }
                }
                if !r.notes.isEmpty {
                    Section("유의") { ForEach(r.notes, id: \.self) { Text($0).font(.caption) } }
                }
            } else if error == nil {
                ProgressView()
            }
            Section("보고서") {
                if reports.isEmpty { Text("없음").foregroundStyle(.secondary) }
                ForEach(reports) { report in
                    // 글 형식만 앱에서 연다. 나머지는 웹 대시보드에서 내려받는다.
                    if ["md", "csv", "txt", "json"].contains(report.ext ?? "") {
                        NavigationLink(report.name) { ReportView(report: report) }
                    } else {
                        Row(title: report.name, value: report.ext ?? "")
                    }
                }
            }
        }
        .task { await load() }
        .refreshable { await load() }
    }

    private func load() async {
        do {
            research = try await client.get("/api/research")
            reports = try await client.get("/api/reports", as: Reports.self).reports
            error = nil
        } catch {
            if !Task.isCancelled { self.error = error.localizedDescription }
        }
    }
}

private struct ReportView: View {
    @Environment(QuantAPIClient.self) private var client
    let report: Report
    @State private var text = ""

    var body: some View {
        ScrollView {
            Text(text).font(.callout.monospaced()).textSelection(.enabled)
                .frame(maxWidth: .infinity, alignment: .leading).padding()
        }
        .navigationTitle(report.name)
        .task {
            do { text = try await client.text("/api/report", query: ["name": report.name]) }
            catch { text = error.localizedDescription }
        }
    }
}
