import Foundation
import Testing
import UIKit
@testable import June

/// Every device used to pair as "iPhone", so a Mac and an iPad looked alike on the approval card and in Devices (issue 521).
struct DeviceNameTests {
    @Test func aDeviceIsNamedForWhatItIs() {
        #expect(DeviceName.name(idiom: .phone, isMacCatalyst: false) == "iPhone")
        #expect(DeviceName.name(idiom: .pad, isMacCatalyst: false) == "iPad")
        #expect(DeviceName.name(idiom: .mac, isMacCatalyst: false) == "Mac")
        #expect(DeviceName.name(idiom: .tv, isMacCatalyst: false) == "Device")
    }

    @Test func aMacBuildIsAMacWhateverIdiomItReports() {
        // Mac Catalyst reports the iPad idiom unless it is built for the Mac idiom.
        #expect(DeviceName.name(idiom: .pad, isMacCatalyst: true) == "Mac")
        #expect(DeviceName.name(idiom: .phone, isMacCatalyst: true) == "Mac")
    }
}

@MainActor
struct PairingNameTests {
    @Test func pairingSendsTheNameOfTheDeviceItRunsOn() async throws {
        let host = "pair-name.example.com"
        PairNameStub.answer(host: host, status: 400, body: #"{"error":{"code":"invalid_code","message":"That pairing code is not right"}}"#)
        let configuration = URLSessionConfiguration.ephemeral
        configuration.protocolClasses = [PairNameStub.self]
        let app = AppStore(defaults: UserDefaults(suiteName: "test.\(UUID().uuidString)")!)
        app.pairingSession = URLSession(configuration: configuration)
        app.serverURL = "https://\(host)"
        let paired = await app.pair(code: "123456")
        #expect(!paired && app.pairingNote == "That pairing code is not right")
        let body = try #require(PairNameStub.body(host: host))
        let json = try #require(try JSONSerialization.jsonObject(with: body) as? [String: Any])
        #expect(json["device_name"] as? String == DeviceName.current)
        #expect(json["code"] as? String == "123456")
    }
}

/// Answers a pairing request by host, and keeps the body it was sent.
private final class PairNameStub: URLProtocol, @unchecked Sendable {
    private static let lock = NSLock()
    nonisolated(unsafe) private static var answers: [String: (Int, Data)] = [:]
    nonisolated(unsafe) private static var bodies: [String: Data] = [:]

    static func answer(host: String, status: Int, body: String) { lock.withLock { answers[host] = (status, Data(body.utf8)) } }
    static func body(host: String) -> Data? { lock.withLock { bodies[host] } }

    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }

    override func startLoading() {
        guard let url = request.url, let host = url.host else { return }
        var body = request.httpBody
        if body == nil, let stream = request.httpBodyStream {
            stream.open()
            var data = Data()
            var buffer = [UInt8](repeating: 0, count: 4096)
            while stream.hasBytesAvailable {
                let n = stream.read(&buffer, maxLength: buffer.count)
                if n <= 0 { break }
                data.append(buffer, count: n)
            }
            stream.close()
            body = data
        }
        let (status, data) = Self.lock.withLock { () -> (Int, Data) in
            if let body { Self.bodies[host] = body }
            return Self.answers[host] ?? (500, Data())
        }
        let response = HTTPURLResponse(url: url, statusCode: status, httpVersion: nil, headerFields: ["Content-Type": "application/json"])!
        client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
        client?.urlProtocol(self, didLoad: data)
        client?.urlProtocolDidFinishLoading(self)
    }

    override func stopLoading() {}
}
