import Foundation
import Synchronization
import Testing
@testable import June

/// Contract 0.11: a sign-in that comes back to `june://oauth/callback`. These cover the address check on its own, the request
/// the app makes with it, and that an address from outside the app never starts anything.
struct OAuthCallbackTests {
    private func read(_ text: String) -> OAuthCallback? { URL(string: text).flatMap { OAuthCallback(url: $0) } }
    /// state, code, error: the three things a callback is, or nil when the address is not one.
    private func fields(_ text: String) -> [String?]? { read(text).map { [$0.state, $0.code, $0.error] } }

    @Test func readsACode() {
        #expect(fields("june://oauth/callback?state=st_1&code=abc") == ["st_1", "abc", nil])
    }

    @Test func readsAnError() {
        #expect(fields("june://oauth/callback?state=st_1&error=access_denied") == ["st_1", nil, "access_denied"])
    }

    @Test func decodesValuesAndIgnoresCaseInTheSchemeAndHost() {
        #expect(fields("JUNE://OAuth/callback?state=a%20b&code=x%2By") == ["a b", "x+y", nil])
    }

    @Test func ignoresOtherQueryItemsAndNeverSendsThem() {
        #expect(fields("june://oauth/callback?state=st_1&code=abc&iss=https%3A%2F%2Fexample.com&session_state=zzz") == ["st_1", "abc", nil])
    }

    @Test func refusesAnythingElse() {
        let refused = [
            "https://june.example/oauth/callback?state=a&code=b",     // not the app link
            "june://oauth/callback/?state=a&code=b",                   // another path
            "june://oauth/callback/x?state=a&code=b",
            "june://oauth/callbackx?state=a&code=b",
            "june://oauth?state=a&code=b",
            "june://oauth.example/callback?state=a&code=b",            // another host
            "june://other/callback?state=a&code=b",
            "june://user@oauth/callback?state=a&code=b",               // a user, a password, a port or a fragment
            "june://user:pw@oauth/callback?state=a&code=b",
            "june://oauth:8080/callback?state=a&code=b",
            "june://oauth/callback?state=a&code=b#more",
            "june:oauth/callback?state=a&code=b",                      // no host
            "june://pair?server=https%3A%2F%2Fexample.com&code=123456", // another june:// link
            "june://connect/con_notebook",
            "june://oauth/callback?code=b",                            // no state, or an empty one
            "june://oauth/callback?state=&code=b",
            "june://oauth/callback?state=a",                           // neither a code nor an error
            "june://oauth/callback?state=a&code=",                     // an empty code
            "june://oauth/callback?state=a&code=b&error=denied",       // both
            "june://oauth/callback?state=a&state=c&code=b",            // a name twice
            "june://oauth/callback?state=a&code=b&code=c",
            "june://oauth/callback?state=a&error=x&error=y",
            "june://oauth/callback?state=\(String(repeating: "a", count: 2_049))&code=b",   // too long
            "june://oauth/callback?state=a&code=\(String(repeating: "a", count: 8_193))",
            "june://oauth/callback?state=a&error=\(String(repeating: "a", count: 513))",
        ]
        for text in refused { #expect(read(text) == nil, "\(text.prefix(60))") }
    }

    /// A callback only comes from the sign-in sheet the app opened. If a service's page ends in a browser instead, the
    /// system hands the link to the app like any `june://` link, and the app drops it.
    @Test func aLinkFromOutsideTheAppIsDropped() {
        let url = URL(string: "june://oauth/callback?state=st_1&code=abc")!
        #expect(DeepLink.parse(url, from: .outside) == nil)
        #expect(DeepLink.parse(url, from: .server) == nil)
    }
}

/// The call over HTTP: the path, the body and what the server's answers look like to the app.
@Suite(.serialized)
struct OAuthCallbackTransportTests {
    private struct Seen: Sendable { var method = "", path = "", body = Data(), auth = "" }
    private static let seen = Mutex(Seen())
    private static let reply = Mutex<(status: Int, body: String)>((204, ""))

    private final class Stub: URLProtocol, @unchecked Sendable {
        override class func canInit(with request: URLRequest) -> Bool { true }
        override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }
        override func startLoading() {
            var body = request.httpBody ?? Data()
            if body.isEmpty, let stream = request.httpBodyStream {
                stream.open(); defer { stream.close() }
                var buffer = [UInt8](repeating: 0, count: 4096)
                while stream.hasBytesAvailable {
                    let n = stream.read(&buffer, maxLength: buffer.count)
                    if n <= 0 { break }
                    body.append(buffer, count: n)
                }
            }
            let url = request.url!
            OAuthCallbackTransportTests.seen.withLock {
                $0 = Seen(method: request.httpMethod ?? "", path: url.path, body: body,
                          auth: request.value(forHTTPHeaderField: "Authorization") ?? "")
            }
            let (status, text) = OAuthCallbackTransportTests.reply.withLock { $0 }
            let response = HTTPURLResponse(url: url, statusCode: status, httpVersion: nil, headerFields: ["Content-Type": "application/json"])!
            client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
            client?.urlProtocol(self, didLoad: Data(text.utf8))
            client?.urlProtocolDidFinishLoading(self)
        }
        override func stopLoading() {}
    }

    private func api() throws -> HTTPJuneAPI {
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [Stub.self]
        return try HTTPJuneAPI(serverAddress: "https://june.example.com", token: "tok", session: URLSession(configuration: config))
    }

    private func respond(_ status: Int, _ body: String) { Self.reply.withLock { $0 = (status, body) } }
    private func callback(_ query: String) throws -> OAuthCallback {
        try #require(URL(string: "june://oauth/callback?\(query)").flatMap { OAuthCallback(url: $0) })
    }
    private func json(_ data: Data) throws -> [String: String] {
        try #require(JSONSerialization.jsonObject(with: data) as? [String: String])
    }

    @Test func postsTheStateAndTheCodeWithThePairedToken() async throws {
        respond(204, "")
        try await api().oauthCallback(try callback("state=st_1&code=abc"))
        let seen = Self.seen.withLock { $0 }
        #expect(seen.method == "POST")
        #expect(seen.path == "/v1/oauth/callback")
        #expect(seen.auth == "Bearer tok")
        #expect(try json(seen.body) == ["state": "st_1", "code": "abc"])   // no `error` key
    }

    @Test func postsTheStateAndTheError() async throws {
        respond(204, "")
        try await api().oauthCallback(try callback("state=st_1&error=access_denied"))
        #expect(try json(Self.seen.withLock { $0.body }) == ["state": "st_1", "error": "access_denied"])   // no `code` key
    }

    @Test func aUsedOrOldStateIsA409TheStoreCanRecognize() async throws {
        respond(409, #"{"error":{"code":"conflict","message":"That sign-in was used already."}}"#)
        do {
            try await api().oauthCallback(try callback("state=st_1&code=abc"))
            Issue.record("a 409 did not throw")
        } catch let error as JuneAPIError {
            #expect(error == .server(status: 409, code: "conflict", message: "That sign-in was used already."))
        }
    }
}
