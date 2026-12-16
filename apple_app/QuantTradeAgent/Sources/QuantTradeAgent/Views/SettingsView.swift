import SwiftUI

struct SettingsView: View {
    @Environment(QuantAPIClient.self) private var client
    @Environment(\.dismiss) private var dismiss
    @State private var url = ""
    @State private var error: String?

    var body: some View {
        NavigationStack {
            Form {
                Section("서버 주소") {
                    TextField("https://...", text: $url)
                        .autocorrectionDisabled()
                        #if os(iOS)
                        .textInputAutocapitalization(.never)
                        .keyboardType(.URL)
                        #endif
                    Button("기본 주소로") { url = QuantAPIClient.defaultBaseURL }
                    if let error { Text(error).foregroundStyle(.red) }
                }
            }
            .formStyle(.grouped)
            .navigationTitle("설정")
            .toolbar {
                ToolbarItem(placement: .cancellationAction) { Button("취소") { dismiss() } }
                ToolbarItem(placement: .confirmationAction) {
                    Button("저장") {
                        do {
                            try client.setBaseURL(url)
                            dismiss()
                        } catch {
                            self.error = error.localizedDescription
                        }
                    }
                }
            }
            .onAppear { url = client.baseURLString }
        }
        #if os(macOS)
        .frame(minWidth: 460, minHeight: 240)
        #endif
    }
}
