import SwiftUI

@main
struct QuantTradeAgentApp: App {
    @State private var client = QuantAPIClient()
    @Environment(\.scenePhase) private var scenePhase

    var body: some Scene {
        WindowGroup {
            Group {
                switch client.auth {
                case .unknown: ProgressView("연결 확인 중")
                case .loggedOut: LoginView()
                case .loggedIn: MainNavigationView()
                }
            }
            .tint(.primary)
            .environment(client)
            .task(id: client.baseURLString) { await client.restore() }
            #if os(macOS)
            .frame(minWidth: 860, minHeight: 600)
            // `swift run` 은 앱 번들이 없어 직접 앞으로 가져와야 키 입력이 된다.
            .onAppear {
                NSApplication.shared.setActivationPolicy(.regular)
                NSApplication.shared.activate()
            }
            #endif
        }
        #if os(iOS)
        .onChange(of: scenePhase) { _, phase in
            if phase == .active { client.startStream() }
            if phase == .background { client.stopStream() }
        }
        #endif
    }
}
