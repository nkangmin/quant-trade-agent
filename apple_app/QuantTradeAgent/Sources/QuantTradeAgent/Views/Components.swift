import SwiftUI

extension Double? {
    var usd: String { self.map { $0.formatted(.currency(code: "USD")) } ?? "-" }
    var pct: String { self.map { $0.formatted(.percent.precision(.fractionLength(2))) } ?? "-" }
    func num(_ digits: Int = 2) -> String { self.map { $0.formatted(.number.precision(.fractionLength(digits))) } ?? "-" }
    var tone: Color { (self ?? 0) > 0 ? .green : (self ?? 0) < 0 ? .red : .primary }
}

struct Row: View {
    let title: String
    let value: String
    var color: Color = .primary
    var body: some View {
        LabeledContent(title) { Text(value).foregroundStyle(color).monospacedDigit() }
    }
}

struct Note: View {
    let title: String
    var detail: String?
    var color: Color = .primary
    var body: some View {
        VStack(alignment: .leading, spacing: 2) {
            Text(title).foregroundStyle(color)
            if let detail, !detail.isEmpty { Text(detail).font(.caption).foregroundStyle(.secondary) }
        }
    }
}

struct ErrorSection: View {
    @Environment(QuantAPIClient.self) private var client
    var message: String?
    var body: some View {
        if let text = message ?? client.lastError {
            Section { Label(text, systemImage: "exclamationmark.triangle").foregroundStyle(.orange) }
        }
    }
}

struct LinkBadge: View {
    @Environment(QuantAPIClient.self) private var client
    var body: some View {
        let (text, color): (String, Color) = switch client.link {
        case .live: ("실시간", .green)
        case .connecting: ("연결 중", .orange)
        case .offline: ("끊김", .red)
        }
        Label(text, systemImage: "dot.radiowaves.left.and.right").labelStyle(.titleAndIcon)
            .font(.caption).foregroundStyle(color)
    }
}
