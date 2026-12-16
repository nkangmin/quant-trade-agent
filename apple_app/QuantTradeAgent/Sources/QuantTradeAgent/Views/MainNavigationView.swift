import SwiftUI

enum Screen: String, CaseIterable, Identifiable {
    case desk, market, mesh, research, control
    var id: Self { self }
    var title: String {
        switch self {
        case .desk: "데스크"
        case .market: "시장"
        case .mesh: "AI 메시"
        case .research: "연구"
        case .control: "제어"
        }
    }
    var icon: String {
        switch self {
        case .desk: "chart.pie"
        case .market: "chart.bar.xaxis"
        case .mesh: "point.3.connected.trianglepath.dotted"
        case .research: "flask"
        case .control: "slider.horizontal.3"
        }
    }

    @MainActor @ViewBuilder var content: some View {
        switch self {
        case .desk: DeskView()
        case .market: MarketView()
        case .mesh: AIMeshView()
        case .research: ResearchView()
        case .control: ControlView()
        }
    }
}

struct MainNavigationView: View {
    #if os(macOS)
    @State private var selection: Screen? = .desk
    #endif

    var body: some View {
        #if os(macOS)
        NavigationSplitView {
            List(Screen.allCases, selection: $selection) { screen in
                Label(screen.title, systemImage: screen.icon).tag(screen)
            }
            .navigationSplitViewColumnWidth(180)
        } detail: {
            NavigationStack { page(selection ?? .desk) }
        }
        #else
        TabView {
            ForEach(Screen.allCases) { screen in
                Tab(screen.title, systemImage: screen.icon) {
                    NavigationStack { page(screen) }
                }
            }
        }
        #endif
    }

    private func page(_ screen: Screen) -> some View {
        screen.content
            .navigationTitle(screen.title)
            .toolbar { ToolbarItem(placement: .primaryAction) { LinkBadge() } }
    }
}
