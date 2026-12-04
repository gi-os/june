import Foundation
import Testing
@testable import June

/// When the token cannot be saved, pairing says so, and the device the server just made is not left behind (issue 522).
@MainActor
struct TokenSaveTests {
    private func makeApp(host: String) -> AppStore {
        let configuration = URLSessionConfiguration.ephemeral
        configuration.protocolClasses = [PairSaveStub.self]
        let app = AppStore(defaults: UserDefaults(suiteName: "test.\(UUID().uuidString)")!)
        app.pairingSession = URLSession(configuration: configuration)
        app.serverURL = "https://\(host)"
        return app
    }

    @Test func aTokenThatCannotBeSavedIsNotAPairing() async {
        let host = "pair-save.example.com"
        PairSaveStub.reset(host: host, token: "tok_new")
        let app = makeApp(host: host)
        app.saveToken = { _, _ in false }
        let paired = await app.pair(code: "123456")
        #expect(!paired)
        #expect(app.pairingNote == "Could not save the pairing on this device. Try again, or restart the device.")
        #expect(!app.isPaired)
    }

    @Test func theDeviceTheServerJustMadeIsGivenBack() async {
        let host = "pair-give-back.example.com"
        PairSaveStub.reset(host: host, token: "tok_new")
        let app = makeApp(host: host)
        app.saveToken = { _, _ in false }
        _ = await app.pair(code: "123456")
        let seen = PairSaveStub.requests(host: host)
        #expect(seen.first?.method == "POST" && seen.first?.path == "/v1/pair")
        // It asks the server to drop the token it was just given, so the device is not left behind unused.
        #expect(seen.contains { $0.method == "DELETE" && $0.path == "/v1/pair" && $0.authorization == "Bearer tok_new" })
    }

    @Test func aTokenThatIsSavedStaysSaved() async {
        let host = "pair-kept.example.com"
        PairSaveStub.reset(host: host, token: "tok_kept")
        let app = makeApp(host: host)
        var saved: [(String, String)] = []
        app.saveToken = { token, key in saved.append((token, key)); return true }
        let paired = await app.pair(code: "123456")
        #expect(paired)
        #expect(saved.map(\.0) == ["tok_kept"] && saved.first?.1.hasSuffix(host) == true)
        // Nothing is given back.
        #expect(!PairSaveStub.requests(host: host).contains { $0.method == "DELETE" })
    }
}

/// Answers `POST /v1/pair` with a token and `DELETE /v1/pair` with 204, and keeps every request, by host.
private final class PairSaveStub: URLProtocol, @unchecked Sendable {
    struct Seen: Sendable { var method: String; var path: String; var authorization: String? }
    private static let lock = NSLock()
    nonisolated(unsafe) private static var tokens: [String: String] = [:]
    nonisolated(unsafe) private static var seen: [String: [Seen]] = [:]

    static func reset(host: String, token: String) { lock.withLock { tokens[host] = token; seen[host] = [] } }
    static func requests(host: String) -> [Seen] { lock.withLock { seen[host] ?? [] } }

    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }

    override func startLoading() {
        guard let url = request.url, let host = url.host else { return }
        let method = request.httpMethod ?? "GET"
        let (status, data) = Self.lock.withLock { () -> (Int, Data) in
            Self.seen[host, default: []].append(Seen(method: method, path: url.path, authorization: request.value(forHTTPHeaderField: "Authorization")))
            if method == "POST" {
                let token = Self.tokens[host] ?? ""
                return (200, Data(#"{"token":"\#(token)","device_id":"dev_1"}"#.utf8))
            }
            return (method == "DELETE" ? 204 : 500, Data())
        }
        let response = HTTPURLResponse(url: url, statusCode: status, httpVersion: nil, headerFields: ["Content-Type": "application/json"])!
        client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
        if !data.isEmpty { client?.urlProtocol(self, didLoad: data) }
        client?.urlProtocolDidFinishLoading(self)
    }

    override func stopLoading() {}
}
