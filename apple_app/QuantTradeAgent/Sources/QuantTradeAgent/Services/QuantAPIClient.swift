import Foundation
import Observation

struct APIError: LocalizedError, Sendable {
    let status: Int
    let code: String
    var message: String?
    var retryAfter: Double?

    var errorDescription: String? {
        if let message { return message }
        return switch code {
        case "bad_credentials": "아이디 또는 비밀번호가 맞지 않습니다."
        case "locked": "로그인이 잠겼습니다. \(Int(retryAfter ?? 0))초 뒤에 다시 시도하세요."
        case "login_required": "로그인이 필요합니다."
        case "no_admin": "서버에 관리자 계정이 없습니다."
        case "bad_url": "주소는 https:// 여야 합니다(http 는 127.0.0.1 만)."
        case "csrf": "요청이 거부되었습니다(Host/Origin). 주소를 확인하세요."
        default: "서버 오류 \(status) \(code)"
        }
    }
}

struct SSEEvent: Sendable, Equatable {
    let name: String
    let data: String
}

/// URLSession 의 `lines` 는 빈 줄(이벤트 경계)을 버리므로 바이트를 직접 나눈다.
struct SSEParser {
    private var line: [UInt8] = []
    private var name = "message"
    private var data: [String] = []

    mutating func push(_ byte: UInt8) -> SSEEvent? {
        if byte != UInt8(ascii: "\n") {
            if byte != UInt8(ascii: "\r") { line.append(byte) }
            return nil
        }
        defer { line.removeAll(keepingCapacity: true) }
        if line.isEmpty {
            defer { name = "message"; data = [] }
            return data.isEmpty ? nil : SSEEvent(name: name, data: data.joined(separator: "\n"))
        }
        let text = String(decoding: line, as: UTF8.self)
        if text.hasPrefix("event:") { name = text.dropFirst(6).trimmingCharacters(in: .whitespaces) }
        else if text.hasPrefix("data:") {
            var v = text.dropFirst(5)
            if v.first == " " { v = v.dropFirst() }
            data.append(String(v))
        }
        return nil
    }
}

@MainActor
@Observable
final class QuantAPIClient {
    static let defaultBaseURL = "http://127.0.0.1:8501"
    private static let baseKey = "qta.baseURL"

    enum Auth: Equatable { case unknown, loggedOut, loggedIn }
    enum Link: Equatable { case offline, connecting, live }

    private(set) var baseURLString: String
    private(set) var auth: Auth = .unknown
    private(set) var link: Link = .offline
    private(set) var user: String?
    private(set) var userLabel: String?
    private(set) var snapshot: Snapshot?
    private(set) var telemetry: Telemetry?
    private(set) var job: Job?
    private(set) var lastHeartbeat: Date?
    /// quote 이벤트를 받은 횟수(심볼별). 화면이 이 값을 보고 호가를 다시 읽는다.
    private(set) var quoteTicks: [String: Int] = [:]
    /// telemetry 이벤트마다 증가(watchdog·tca·pod 파일 변경 포함).
    private(set) var telemetryTick = 0
    var lastError: String?

    private let session: URLSession
    private let defaults: UserDefaults
    private var streamTask: Task<Void, Never>?

    init(defaults: UserDefaults = .standard) {
        self.defaults = defaults
        baseURLString = defaults.string(forKey: Self.baseKey) ?? Self.defaultBaseURL
        let config = URLSessionConfiguration.default
        config.urlCache = nil
        config.requestCachePolicy = .reloadIgnoringLocalCacheData
        config.timeoutIntervalForRequest = 30
        session = URLSession(configuration: config)
    }

    // MARK: 주소

    /// https 만 허용(http 는 루프백만). 경로·기본 포트는 떼어 Origin 과 Host 가 같아지게 한다.
    nonisolated static func normalize(_ raw: String) -> URL? {
        var text = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        if !text.contains("://") { text = "https://" + text }
        guard var c = URLComponents(string: text), let scheme = c.scheme?.lowercased(),
              let host = c.host?.lowercased(), !host.isEmpty, c.user == nil, c.password == nil else { return nil }
        let loopback = ["127.0.0.1", "localhost", "::1", "[::1]"].contains(host)
        guard scheme == "https" || (scheme == "http" && loopback) else { return nil }
        c.scheme = scheme
        c.host = host
        if (scheme == "https" && c.port == 443) || (scheme == "http" && c.port == 80) { c.port = nil }
        c.path = ""
        c.query = nil
        c.fragment = nil
        return c.url
    }

    func setBaseURL(_ raw: String) throws {
        guard let url = Self.normalize(raw) else { throw APIError(status: 0, code: "bad_url") }
        guard url.absoluteString != baseURLString else { return }
        stopStream()
        baseURLString = url.absoluteString
        defaults.set(baseURLString, forKey: Self.baseKey)
        clear()
        auth = .unknown
    }

    // MARK: 요청

    private func request(_ path: String, query: [String: String] = [:]) throws -> URLRequest {
        guard let base = Self.normalize(baseURLString),
              var c = URLComponents(url: base, resolvingAgainstBaseURL: false) else { throw APIError(status: 0, code: "bad_url") }
        c.path = path
        if !query.isEmpty { c.queryItems = query.sorted { $0.key < $1.key }.map { URLQueryItem(name: $0.key, value: $0.value) } }
        guard let url = c.url else { throw APIError(status: 0, code: "bad_url") }
        return URLRequest(url: url)
    }

    private func send(_ req: URLRequest) async throws -> Data {
        let (data, response) = try await session.data(for: req)
        let status = (response as? HTTPURLResponse)?.statusCode ?? 0
        guard (200..<300).contains(status) else {
            let m = try? APIJSON.decoder().decode(ServerMessage.self, from: data)
            if status == 401 && m?.error != "bad_credentials" { expire() }
            throw APIError(status: status, code: m?.error ?? "http_\(status)", message: m?.message, retryAfter: m?.retryAfter)
        }
        return data
    }

    func get<T: Decodable>(_ path: String, query: [String: String] = [:], as type: T.Type = T.self) async throws -> T {
        try APIJSON.decoder().decode(T.self, from: try await send(try request(path, query: query)))
    }

    func text(_ path: String, query: [String: String]) async throws -> String {
        String(decoding: try await send(try request(path, query: query)), as: UTF8.self)
    }

    private func post(_ path: String, body: [String: String]) async throws -> ServerMessage {
        var req = try request(path)
        req.httpMethod = "POST"
        req.setValue("application/json", forHTTPHeaderField: "Content-Type")
        req.setValue("1", forHTTPHeaderField: "X-Swarm")
        req.setValue(baseURLString, forHTTPHeaderField: "Origin")
        req.httpBody = try JSONSerialization.data(withJSONObject: body)
        return try APIJSON.decoder().decode(ServerMessage.self, from: try await send(req))
    }

    // MARK: 인증

    /// 저장된 세션 쿠키가 아직 유효한지 확인한다.
    func restore() async {
        do {
            let me: Me = try await get("/api/me")
            lastError = me.hasAdmin == false ? "서버에 관리자 계정이 없습니다." : nil
            if let u = me.user { signedIn(u, me.label) } else { auth = .loggedOut }
        } catch {
            lastError = error.localizedDescription
            auth = .loggedOut
        }
    }

    /// 비밀번호는 보관하지 않는다. 세션은 서버가 준 HttpOnly 쿠키가 맡는다.
    func login(user: String, password: String) async {
        do {
            _ = try await post("/api/login", body: ["user": user, "password": password])
            let me: Me = try await get("/api/me")
            guard let u = me.user else { throw APIError(status: 401, code: "login_required") }
            lastError = nil
            signedIn(u, me.label)
        } catch {
            lastError = error.localizedDescription
        }
    }

    func logout() async {
        stopStream()
        _ = try? await post("/api/logout", body: [:])
        if let url = Self.normalize(baseURLString), let store = session.configuration.httpCookieStorage {
            store.cookies(for: url)?.forEach(store.deleteCookie)
        }
        expire()
    }

    private func signedIn(_ u: String, _ label: String?) {
        user = u
        userLabel = label
        auth = .loggedIn
        startStream()
    }

    private func expire() {
        stopStream()
        clear()
        auth = .loggedOut
    }

    private func clear() {
        user = nil; userLabel = nil; snapshot = nil; telemetry = nil; job = nil
        lastHeartbeat = nil; quoteTicks = [:]
    }

    // MARK: 명령

    /// 거절(409)도 서버의 message 를 담아 던진다.
    func command(_ action: String, _ extra: [String: String] = [:]) async throws -> String {
        var body = extra
        body["action"] = action
        return try await post("/api/command", body: body).message ?? "완료"
    }

    func refresh() async {
        do {
            snapshot = try await get("/api/snapshot")
            telemetry = try await get("/api/telemetry")
            job = try await get("/api/job")
            telemetryTick += 1
            lastError = nil
        } catch {
            lastError = error.localizedDescription
        }
    }

    // MARK: SSE

    func startStream() {
        guard auth == .loggedIn, streamTask == nil else { return }
        streamTask = Task { [weak self] in await self?.runStream() }
    }

    func stopStream() {
        streamTask?.cancel()
        streamTask = nil
        link = .offline
    }

    private func runStream() async {
        var delay = 1.0
        while !Task.isCancelled {
            link = .connecting
            do {
                var req = try request("/api/stream")
                req.setValue("text/event-stream", forHTTPHeaderField: "Accept")
                req.timeoutInterval = 45          // heartbeat(15초)가 끊기면 다시 잇는다
                try await Self.read(session: session, request: req) { [weak self] event in
                    guard let self, !Task.isCancelled else { return }
                    link = .live
                    delay = 1
                    apply(event)
                }
            } catch let e as APIError where e.status == 401 {
                if !Task.isCancelled { expire() }
                return
            } catch {
                if Task.isCancelled { return }
                lastError = "실시간 연결 재시도: \(error.localizedDescription)"
            }
            if Task.isCancelled { return }
            link = .offline
            try? await Task.sleep(for: .seconds(delay))
            delay = min(delay * 2, 30)
        }
    }

    private nonisolated static func read(session: URLSession, request: URLRequest,
                                         onEvent: @MainActor @Sendable (SSEEvent) -> Void) async throws {
        let (bytes, response) = try await session.bytes(for: request)
        let status = (response as? HTTPURLResponse)?.statusCode ?? 0
        guard status == 200 else {
            bytes.task.cancel()
            throw APIError(status: status, code: "stream_\(status)")
        }
        var parser = SSEParser()
        for try await byte in bytes {
            if let event = parser.push(byte) { await onEvent(event) }
        }
    }

    private func apply(_ event: SSEEvent) {
        let data = Data(event.data.utf8)
        let decoder = APIJSON.decoder()
        lastError = nil
        switch event.name {
        case "snapshot": if let v = try? decoder.decode(Snapshot.self, from: data) { snapshot = v }
        case "telemetry":
            if let v = try? decoder.decode(Telemetry.self, from: data) { telemetry = v; telemetryTick += 1 }
        case "job": if let v = try? decoder.decode(Job.self, from: data) { job = v }
        case "heartbeat": lastHeartbeat = .now
        case "quote":
            struct Changed: Decodable { let changed: [String] }
            for key in (try? decoder.decode(Changed.self, from: data))?.changed ?? [] {
                guard let name = key.split(separator: "/").last else { continue }
                quoteTicks[String(name).replacingOccurrences(of: ".quote", with: ""), default: 0] += 1
            }
        default: break
        }
    }
}
