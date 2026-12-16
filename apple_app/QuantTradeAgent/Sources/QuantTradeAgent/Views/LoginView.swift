import SwiftUI

struct LoginView: View {
    @Environment(QuantAPIClient.self) private var client
    @State private var user = ""
    @State private var password = ""
    @State private var busy = false
    @State private var showSettings = false

    var body: some View {
        NavigationStack {
            Form {
                Section(client.baseURLString) {
                    TextField("아이디", text: $user)
                        .textContentType(.username)
                        .autocorrectionDisabled()
                        #if os(iOS)
                        .textInputAutocapitalization(.never)
                        #endif
                    SecureField("비밀번호", text: $password)
                        .textContentType(.password)
                        .onSubmit(login)
                    Button(busy ? "로그인 중" : "로그인", action: login)
                        .disabled(busy || user.isEmpty || password.isEmpty)
                }
                ErrorSection()
                Section { Button("서버 주소 설정") { showSettings = true } }
            }
            .formStyle(.grouped)
            .navigationTitle("Quant Trade Agent")
            .sheet(isPresented: $showSettings) { SettingsView() }
        }
    }

    private func login() {
        guard !busy, !user.isEmpty, !password.isEmpty else { return }
        busy = true
        Task {
            await client.login(user: user, password: password)
            password = ""
            busy = false
        }
    }
}
