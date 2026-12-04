import Foundation
import Testing
@testable import June

/// Plain http to the server: June's own rule decides, and iOS doesn't block it first.
struct TransportTests {

    @Test func atsLeavesPlainHTTPToJune() throws {
        let ats = try #require(Bundle.main.object(forInfoDictionaryKey: "NSAppTransportSecurity") as? [String: Any])
        #expect(ats["NSAllowsArbitraryLoads"] as? Bool == true)
        // Any of these makes iOS ignore NSAllowsArbitraryLoads, which blocked Tailscale addresses.
        for key in ["NSAllowsLocalNetworking", "NSAllowsArbitraryLoadsInWebContent", "NSAllowsArbitraryLoadsForMedia"] {
            #expect(ats[key] == nil, "\(key) turns NSAllowsArbitraryLoads off")
        }
    }

    @Test func plainHTTPOnlyOverTailscaleOrThePhoneItself() {
        #expect((try? HTTPJuneAPI(serverAddress: "http://100.64.0.1:8787", token: nil)) != nil)
        #expect((try? HTTPJuneAPI(serverAddress: "http://127.0.0.1:8787", token: nil)) != nil)
        #expect((try? HTTPJuneAPI(serverAddress: "http://localhost:8787", token: nil)) != nil)
        #expect(throws: JuneAPIError.self) { try HTTPJuneAPI(serverAddress: "http://192.168.1.20:8787", token: nil) }
        #expect(throws: JuneAPIError.self) { try HTTPJuneAPI(serverAddress: "http://june.local:8787", token: nil) }
        #expect((try? HTTPJuneAPI(serverAddress: "http://june.example-tailnet.ts.net:8787", token: nil)) != nil)
        #expect(throws: JuneAPIError.self) { try HTTPJuneAPI(serverAddress: "http://june.example.com", token: nil) }
        #expect(throws: JuneAPIError.self) { try HTTPJuneAPI(serverAddress: "http://8.8.8.8:8787", token: nil) }
        #expect((try? HTTPJuneAPI(serverAddress: "https://june.example.com", token: nil)) != nil)
    }
}

/// What June says when the server can't be reached.
struct ErrorMessageTests {

    @Test func networkErrorsArePlain() {
        #expect(URLError(.cannotFindHost).userMessage == "Could not reach the server. Check that it is on, and that this phone is on home Wi-Fi or Tailscale.")
        #expect(URLError(.timedOut).userMessage == "Could not reach the server. Check that it is on, and that this phone is on home Wi-Fi or Tailscale.")
        #expect(URLError(.appTransportSecurityRequiresSecureConnection).userMessage == "Use https for this server.")
        #expect(URLError(.serverCertificateUntrusted).userMessage == "Could not connect securely to the server.")
    }

    @Test func juneErrorsKeepTheirWords() {
        #expect(JuneAPIError.notPaired.userMessage == "Pair this phone in Settings.")
        #expect(JuneAPIError.server(status: 401, code: "invalid_code", message: "That pairing code is not right").userMessage
                == "That pairing code is not right")
    }
}
