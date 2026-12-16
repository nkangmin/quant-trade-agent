import Foundation

// 서버 JSON(docs/API_V6.md)을 관대하게 읽는다: 없는 값·형식이 다른 값은 nil, 배열의 깨진 원소는 건너뛴다.
// 디코더는 `.convertFromSnakeCase` 를 쓴다(APIJSON.decoder).

enum APIJSON {
    static func decoder() -> JSONDecoder {
        let d = JSONDecoder()
        d.keyDecodingStrategy = .convertFromSnakeCase
        return d
    }
}

@propertyWrapper
struct Lenient<T: Decodable & Sendable>: Decodable, Sendable {
    var wrappedValue: T?
    init(wrappedValue: T?) { self.wrappedValue = wrappedValue }
    init(from decoder: Decoder) throws { wrappedValue = try? T(from: decoder) }
}

/// 원소 하나를 읽지 못해도 배열·사전 전체가 버려지지 않게 한다.
private struct Failable<T: Decodable>: Decodable {
    let value: T?
    init(from decoder: Decoder) throws { value = try? T(from: decoder) }
}

@propertyWrapper
struct LossyList<T: Decodable & Sendable>: Decodable, Sendable {
    var wrappedValue: [T]
    init(wrappedValue: [T]) { self.wrappedValue = wrappedValue }
    init(from decoder: Decoder) throws {
        wrappedValue = ((try? [Failable<T>](from: decoder)) ?? []).compactMap(\.value)
    }
}

@propertyWrapper
struct LossyMap<T: Decodable & Sendable>: Decodable, Sendable {
    var wrappedValue: [String: T]
    init(wrappedValue: [String: T]) { self.wrappedValue = wrappedValue }
    init(from decoder: Decoder) throws {
        wrappedValue = ((try? [String: Failable<T>](from: decoder)) ?? [:]).compactMapValues(\.value)
    }
}

extension KeyedDecodingContainer {
    func decode<T>(_ type: Lenient<T>.Type, forKey key: Key) throws -> Lenient<T> {
        (try? decodeIfPresent(type, forKey: key)) ?? Lenient(wrappedValue: nil)
    }
    func decode<T>(_ type: LossyList<T>.Type, forKey key: Key) throws -> LossyList<T> {
        (try? decodeIfPresent(type, forKey: key)) ?? LossyList(wrappedValue: [])
    }
    func decode<T>(_ type: LossyMap<T>.Type, forKey key: Key) throws -> LossyMap<T> {
        (try? decodeIfPresent(type, forKey: key)) ?? LossyMap(wrappedValue: [:])
    }
}

/// 문자열 또는 숫자(일봉 time 은 "yyyy-MM-dd", 분봉 time 은 정수).
struct FlexString: Decodable, Sendable, Hashable, CustomStringConvertible {
    let value: String
    var number: Double? { Double(value) }
    var description: String { value }
    init(from decoder: Decoder) throws {
        let c = try decoder.singleValueContainer()
        if let s = try? c.decode(String.self) { value = s }
        else if let i = try? c.decode(Int.self) { value = String(i) }
        else { value = String(try c.decode(Double.self)) }
    }
}

/// 구조가 정해지지 않은 부분(telemetry 등).
enum JSONValue: Decodable, Sendable {
    case null, bool(Bool), number(Double), string(String), array([JSONValue]), object([String: JSONValue])

    init(from decoder: Decoder) throws {
        let c = try decoder.singleValueContainer()
        if c.decodeNil() { self = .null }
        else if let v = try? c.decode(Bool.self) { self = .bool(v) }
        else if let v = try? c.decode(Double.self) { self = .number(v) }
        else if let v = try? c.decode(String.self) { self = .string(v) }
        else if let v = try? c.decode([JSONValue].self) { self = .array(v) }
        else { self = .object(try c.decode([String: JSONValue].self)) }
    }

    var summary: String {
        switch self {
        case .null: "-"
        case .bool(let b): b ? "예" : "아니오"
        case .number(let n): n.formatted(.number.precision(.fractionLength(0...4)))
        case .string(let s): s
        case .array(let a): "\(a.count)개"
        case .object(let o): o.keys.sorted().prefix(8).map { "\($0): \(o[$0]!.shallow)" }.joined(separator: " · ")
        }
    }
    private var shallow: String {
        if case .object(let o) = self { return "{\(o.count)}" }
        return summary
    }
}

// MARK: - 계정·명령·작업

struct Me: Decodable, Sendable {
    @Lenient var user: String?
    @Lenient var label: String?
    @Lenient var hasAdmin: Bool?
}

struct ServerMessage: Decodable, Sendable {
    @Lenient var ok: Bool?
    @Lenient var message: String?
    @Lenient var error: String?
    @Lenient var retryAfter: Double?
}

struct Job: Decodable, Sendable {
    @Lenient var running: Bool?
    @Lenient var kind: String?
    @Lenient var label: String?
    @Lenient var started: String?
    @Lenient var log: String?
}

// MARK: - Snapshot

struct Snapshot: Decodable, Sendable {
    @Lenient var version: String?
    @Lenient var paper: Bool?
    @Lenient var serverTime: String?
    @Lenient var view: String?
    @LossyList var agents: [AgentInfo]
    @LossyList var pipeline: [String]
    @Lenient var market: MarketRegime?
    @LossyMap var regimeKo: [String: String]
    @Lenient var portfolio: Portfolio?
    @Lenient var executions: Executions?
    @LossyList var proposalOrders: [JSONValue]
    @LossyList var lessons: [Lesson]
    @LossyList var messages: [ChatMessage]
    @LossyList var talk: [ChatMessage]
    @LossyList var work: [WorkItem]
    @Lenient var cycle: Cycle?
    @Lenient var status: SystemStatus?
}

struct AgentInfo: Decodable, Sendable, Identifiable {
    var id: String
    @Lenient var name: String?
    @Lenient var role: String?
    @Lenient var team: String?
    @Lenient var model: String?
    @Lenient var persona: String?
}

struct MarketRegime: Decodable, Sendable { @Lenient var regime: String? }

struct Portfolio: Decodable, Sendable {
    @Lenient var equity: Double?
    @Lenient var cash: Double?
    @Lenient var positionsValue: Double?
    @Lenient var dayPnl: Double?
    @Lenient var dayPct: Double?
    @Lenient var totalPnl: Double?
    @Lenient var totalPct: Double?
    @Lenient var drawdown: Double?
    @Lenient var equityWeight: Double?
    @Lenient var regimeCap: Double?
    @Lenient var halted: Bool?
    @Lenient var goal: Goal?
    @LossyList var holdings: [Holding]
    @LossyList var history: [EquityPoint]
}

/// lost/openRisk/left 는 USD, target/limit/dayReturn 은 비율.
struct Goal: Decodable, Sendable {
    @Lenient var dayReturn: Double?
    @Lenient var lost: Double?
    @Lenient var openRisk: Double?
    @Lenient var left: Double?
    @Lenient var target: Double?
    @Lenient var limit: Double?
}

struct Holding: Decodable, Sendable, Identifiable {
    var ticker: String
    var id: String { ticker }
    @Lenient var name: String?
    @Lenient var qty: Double?
    @Lenient var avg: Double?
    @Lenient var last: Double?
    @Lenient var value: Double?
    @Lenient var pnl: Double?
    @Lenient var pnlPct: Double?
    @Lenient var stop: Double?
    @Lenient var weight: Double?
}

struct EquityPoint: Decodable, Sendable {
    @Lenient var date: String?
    @Lenient var equity: Double?
}

struct Executions: Decodable, Sendable {
    @Lenient var mode: String?
    @LossyList var results: [Execution]
}

struct Execution: Decodable, Sendable {
    @Lenient var ticker: String?
    @Lenient var side: String?
    @Lenient var status: String?
    @Lenient var filledQty: Double?
    @Lenient var avgPrice: Double?
}

struct Lesson: Decodable, Sendable {
    @Lenient var date: String?
    @Lenient var outcome: String?
    @Lenient var lesson: String?
}

struct ChatMessage: Decodable, Sendable {
    @Lenient var agent: String?
    @Lenient var channel: String?
    @Lenient var text: String?
    @Lenient var ts: FlexString?
}

struct WorkItem: Decodable, Sendable {
    @Lenient var ts: String?
    @Lenient var text: String?
    @Lenient var status: String?
}

struct Cycle: Decodable, Sendable {
    @Lenient var running: Bool?
    @Lenient var complete: Bool?
    @Lenient var date: String?
    @Lenient var run: CycleRun?
}

struct CycleRun: Decodable, Sendable {
    @Lenient var status: String?
    @Lenient var stage: String?
    @Lenient var mode: String?
    @Lenient var lastError: String?
}

struct SystemStatus: Decodable, Sendable {
    @Lenient var mode: String?
    @Lenient var modeKo: String?
    @Lenient var stage: String?
    @Lenient var focus: String?
    @Lenient var replay: String?
    @LossyList var modes: [ModeOption]
}

struct ModeOption: Decodable, Sendable, Identifiable {
    var key: String
    var id: String { key }
    @Lenient var ko: String?
}

// MARK: - Pod

struct PodsResponse: Decodable, Sendable {
    @LossyList var pods: [Pod]
    @Lenient var current: String?
    @Lenient var note: String?
}

struct Pod: Decodable, Sendable, Identifiable {
    var key: String
    var id: String { key }
    @Lenient var ko: String?
    @LossyList var exchanges: [String]
    @Lenient var maxHoldDays: Int?
}

// MARK: - Telemetry / ANIP

struct Telemetry: Decodable, Sendable {
    @Lenient var anip: AnipBus?
    @LossyMap var telemetry: [String: JSONValue]
    @Lenient var hypotheses: HypothesisSummary?
    @Lenient var usageBoard: UsageBoard?
}

struct AnipBus: Decodable, Sendable {
    @Lenient var ts: FlexString?
    @LossyMap var symbols: [String: AnipEntry]
}

struct AnipEntry: Decodable, Sendable {
    @LossyList var beliefs: [AnipBelief]
    @Lenient var fused: FusedBelief?
    @Lenient var stressMultiplier: Double?
    @Lenient var kelly: Double?
}

struct AnipBelief: Decodable, Sendable {
    @Lenient var agentId: String?
    @Lenient var modelFamily: String?
    @Lenient var symbol: String?
    @Lenient var pUp: Double?
    @Lenient var expectedReturnBps: Double?
    @Lenient var returnStdBps: Double?
    @Lenient var epistemicUncertainty: Double?
    @Lenient var falsificationTrigger: String?
}

struct FusedBelief: Decodable, Sendable {
    @Lenient var ok: Bool?
    @Lenient var pUp: Double?
    @Lenient var expectedReturnBps: Double?
    @Lenient var epistemicUncertainty: Double?
    @Lenient var jsd: Double?
    @Lenient var sizeMultiplier: Double?
    @Lenient var needMoreData: Bool?
    @LossyList var familiesPresent: [String]
    @LossyList var familiesMissing: [String]
    @Lenient var reason: String?
}

struct HypothesisSummary: Decodable, Sendable {
    @Lenient var total: Int?
    @LossyMap var byStatus: [String: Int]
}

struct UsageBoard: Decodable, Sendable { @LossyList var tools: [UsageTool] }

struct UsageTool: Decodable, Sendable {
    @Lenient var name: String?
    @Lenient var note: String?
    @Lenient var ok: Bool?
    @LossyList var windows: [UsageWindow]
}

struct UsageWindow: Decodable, Sendable {
    @Lenient var label: FlexString?
    @Lenient var used: FlexString?
    @Lenient var left: FlexString?
}

// MARK: - 시세·호가·미시구조·TCA

struct Tickers: Decodable, Sendable { @LossyList var tickers: [Ticker] }

struct Ticker: Decodable, Sendable {
    var symbol: String
    @Lenient var tag: String?
}

struct Chart: Decodable, Sendable {
    @Lenient var symbol: String?
    @Lenient var tf: String?
    @Lenient var source: String?
    @Lenient var asof: String?
    @Lenient var quote: Quote?
    @LossyList var candles: [Candle]
    @LossyList var lines: [PriceLine]
}

struct Candle: Decodable, Sendable {
    var time: FlexString
    var open: Double
    var high: Double
    var low: Double
    var close: Double
}

struct PriceLine: Decodable, Sendable {
    var price: Double
    @Lenient var label: String?
    @Lenient var kind: String?
}

struct Quote: Decodable, Sendable {
    @Lenient var last: Double?
    @Lenient var prevClose: Double?
    @Lenient var ts: FlexString?
}

struct OrderBook: Decodable, Sendable {
    @Lenient var symbol: String?
    @LossyList var asks: [BookLevel]
    @LossyList var bids: [BookLevel]
    @Lenient var spread: Double?
    @Lenient var estimated: Bool?
    @Lenient var note: String?
    @Lenient var quote: Quote?
}

struct BookLevel: Decodable, Sendable {
    var price: Double
    var volume: Double
}

struct MicrostructureResponse: Decodable, Sendable {
    @Lenient var symbol: String?
    @Lenient var data: Microstructure?
}

struct Microstructure: Decodable, Sendable {
    @Lenient var asof: String?
    @Lenient var obiL1: Double?
    @Lenient var obiL5: Double?
    @Lenient var obiL10: Double?
    @Lenient var microprice: Double?
    @Lenient var micropriceEdgeBps: Double?
    @Lenient var spreadBps: Double?
    @Lenient var depthResilience: Double?
    @Lenient var liquidityCliff: Bool?
    @Lenient var tradeFlowImbalance: Double?
    @Lenient var vpin: Double?
}

struct TCA: Decodable, Sendable {
    @LossyList var rows: [TCARow]
    @Lenient var count: Int?
    @Lenient var averages: TCACosts?
}

struct TCACosts: Decodable, Sendable {
    @Lenient var delayBps: Double?
    @Lenient var spreadBps: Double?
    @Lenient var impactBps: Double?
    @Lenient var timingBps: Double?
    @Lenient var totalTcaBps: Double?
}

struct TCARow: Decodable, Sendable {
    @Lenient var ts: String?
    @Lenient var symbol: String?
    @Lenient var side: String?
    @Lenient var fillPrice: Double?
    @Lenient var totalTcaBps: Double?
}

struct Watchdog: Decodable, Sendable { @LossyList var alerts: [WatchAlert] }

struct WatchAlert: Decodable, Sendable {
    @Lenient var ts: String?
    @Lenient var symbol: String?
    @Lenient var kind: String?
    @Lenient var reason: String?
    @Lenient var action: String?
}

// MARK: - 연구·보고서·점검

struct Research: Decodable, Sendable {
    @Lenient var verdict: String?
    @Lenient var reason: String?
    @Lenient var verdictTs: String?
    @LossyList var gates: [Gate]
    @LossyList var hypotheses: [Hypothesis]
    @Lenient var trials: Trials?
    @Lenient var alphaLab: AlphaLab?
    @LossyList var notes: [String]
}

struct Gate: Decodable, Sendable {
    @Lenient var name: String?
    @Lenient var about: String?
    @Lenient var status: String?
}

struct Hypothesis: Decodable, Sendable {
    @Lenient var id: String?
    @Lenient var name: String?
    @Lenient var status: String?
    @Lenient var reason: String?
}

struct Trials: Decodable, Sendable {
    @Lenient var runs: Int?
    @Lenient var tried: Int?
    @Lenient var passed: Int?
}

struct AlphaLab: Decodable, Sendable {
    @Lenient var ran: Bool?
    @Lenient var label: String?
}

struct Reports: Decodable, Sendable { @LossyList var reports: [Report] }

struct Report: Decodable, Sendable, Identifiable, Hashable {
    let name: String
    var id: String { name }
    let size: Int?
    let ext: String?
    let kind: String?
}

struct Doctor: Decodable, Sendable {
    @Lenient var ts: String?
    @Lenient var running: Bool?
    @Lenient var error: String?
    @LossyList var rows: [DoctorRow]
    @LossyMap var counts: [String: Int]
}

struct DoctorRow: Decodable, Sendable {
    @Lenient var level: String?
    @Lenient var name: String?
    @Lenient var detail: String?
}
