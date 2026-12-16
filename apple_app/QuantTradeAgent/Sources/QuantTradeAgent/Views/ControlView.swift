import SwiftUI

/// 확인 창을 거쳐 보내는 모의투자용 명령. 실전 주문·청산·정지 해제는 앱에 없다.
private struct Command: Identifiable {
    let title: String
    let action: String
    var extra: [String: String] = [:]
    let warning: String
    var destructive = false
    var id: String { action + extra.values.joined() }
}

struct ControlView: View {
    @Environment(QuantAPIClient.self) private var client
    @State private var pending: Command?
    @State private var panic = false
    @State private var phrase = ""
    @State private var result: String?
    @State private var busy = false
    @State private var pods: PodsResponse?
    @State private var doctor: Doctor?
    @State private var showSettings = false

    private var modes: [ModeOption] { client.snapshot?.status?.modes ?? [] }
    private var liveLedger: Bool { client.snapshot?.paper == false || client.snapshot?.executions?.mode?.uppercased() == "LIVE" }

    var body: some View {
        List {
            ErrorSection()
            if let result { Section("결과") { Text(result).font(.callout).textSelection(.enabled) } }
            if liveLedger { Text("실전 모드이거나 실전 체결 기록이 있습니다. 시작·분석 명령을 잠갔습니다.").foregroundStyle(.red) }

            Section("모의투자 사이클") {
                ForEach(modes) { m in
                    button(Command(title: "\(m.ko ?? m.key) 시작", action: "start", extra: ["mode": m.key],
                                   warning: "모의투자 사이클을 시작합니다. Claude 사용량이 듭니다."), locked: liveLedger)
                }
                button(Command(title: "사이클 중지", action: "stop", warning: "진행 중인 사이클을 중지합니다.", destructive: true))
                button(Command(title: "신규 주문 정지", action: "pause",
                               warning: "신규 주문을 모두 거부합니다. 해제는 웹 대시보드에서 합니다.", destructive: true))
                Button("모의 전량 청산", role: .destructive) { phrase = ""; panic = true }.disabled(busy || liveLedger)
            }
            Section("모드") {
                Row(title: "현재", value: client.snapshot?.status?.modeKo ?? "-")
                ForEach(modes) { m in
                    button(Command(title: "\(m.ko ?? m.key)로 변경", action: "mode", extra: ["mode": m.key],
                                   warning: "매매 모드를 바꿉니다."), locked: liveLedger)
                }
            }
            if let pods {
                Section("포드 · 현재 \(pods.current ?? "-")") {
                    ForEach(pods.pods) { pod in
                        button(Command(title: "\(pod.ko ?? pod.key) (\(pod.key))", action: "pod", extra: ["pod": pod.key],
                                       warning: "포드를 전환합니다. 방어(shield) 상태도 풀릴 수 있습니다."), locked: liveLedger)
                    }
                }
            }
            Section("조회·분석") {
                button(Command(title: "계좌 상태", action: "status", warning: "계좌 상태를 읽습니다."))
                button(Command(title: "데이터 새로고침", action: "refresh", warning: "시세·뉴스를 다시 모읍니다."))
                button(Command(title: "리허설", action: "rehearsal", warning: "점검 리허설을 실행합니다."))
                button(Command(title: "포드 후보 스캔", action: "run_pod_scan", warning: "분석 작업을 시작합니다."), locked: liveLedger)
                button(Command(title: "포트폴리오 최적화", action: "run_portfolio_opt", warning: "분석 작업을 시작합니다."), locked: liveLedger)
                button(Command(title: "알파 DSL 탐색", action: "run_alpha_dsl", warning: "분석 작업을 시작합니다."), locked: liveLedger)
                button(Command(title: "텔레메트리 갱신", action: "refresh_telemetry", warning: "분석 작업을 시작합니다."), locked: liveLedger)
            }
            if let job = client.job, job.label != nil {
                Section("백그라운드 작업") {
                    Row(title: job.label ?? "", value: job.running == true ? "실행 중" : "끝남")
                    if let log = job.log, !log.isEmpty { Text(log).font(.caption.monospaced()) }
                }
            }
            if let doctor {
                Section("점검 PASS \(doctor.counts["PASS"] ?? 0) · WARN \(doctor.counts["WARN"] ?? 0) · ACTION \(doctor.counts["ACTION"] ?? 0)") {
                    if doctor.running == true { Text("점검 중. 당겨서 새로고침하세요.").foregroundStyle(.secondary) }
                    if let e = doctor.error { Text(e).foregroundStyle(.red) }
                    ForEach(Array(doctor.rows.enumerated()), id: \.offset) { _, row in
                        Note(title: "\(row.level ?? "") \(row.name ?? "")", detail: row.detail,
                             color: row.level == "PASS" ? .primary : .orange)
                    }
                }
            }
            Section("계정") {
                Row(title: "사용자", value: "\(client.user ?? "-") \(client.userLabel ?? "")")
                Button("서버 주소 설정") { showSettings = true }
                Button("로그아웃", role: .destructive) { Task { await client.logout() } }
            }
        }
        .task { await load() }
        .refreshable {
            await client.refresh()
            await load()
        }
        .sheet(isPresented: $showSettings) { SettingsView() }
        .confirmationDialog(pending?.title ?? "", isPresented: Binding(get: { pending != nil }, set: { if !$0 { pending = nil } }),
                            titleVisibility: .visible, presenting: pending) { command in
            Button("실행", role: command.destructive ? .destructive : nil) { run(command.action, command.extra) }
            Button("취소", role: .cancel) {}
        } message: { command in
            Text(command.warning)
        }
        .alert("모의 전량 청산", isPresented: $panic) {
            TextField("전량청산", text: $phrase)
            Button("청산", role: .destructive) { run("panic_sell", ["confirm": phrase.trimmingCharacters(in: .whitespaces)]) }
            Button("취소", role: .cancel) {}
        } message: {
            Text("모의 장부의 모든 보유 종목을 청산하고 매매를 중단합니다. '전량청산' 을 입력하세요.")
        }
    }

    private func button(_ command: Command, locked: Bool = false) -> some View {
        Button(command.title, role: command.destructive ? .destructive : nil) { pending = command }
            .disabled(busy || locked)
    }

    private func run(_ action: String, _ extra: [String: String]) {
        busy = true
        result = "보내는 중"
        Task {
            do { result = try await client.command(action, extra) }
            catch { result = error.localizedDescription }
            busy = false
            await load()
        }
    }

    private func load() async {
        pods = (try? await client.get("/api/pods")) ?? pods
        doctor = (try? await client.get("/api/doctor")) ?? doctor
    }
}
