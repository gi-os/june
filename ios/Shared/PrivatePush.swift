import Foundation
import Security
import UserNotifications

// Private notifications (contract 0.10): a push carries no words. The alert says "June has something for you", and the
// notification service extension fetches the title and body from the home server with `GET /notifications/{id}`.
// This file is compiled into the app and into the extension.

/// Where the app tells the extension which server to ask, and with which device token. The extension is a separate
/// process, so this lives in a Keychain access group both share. Without that entitlement (an unsigned build, a free
/// Apple ID) saving fails, and the app then doesn't say it can fetch: the server sends the plain alert instead.
struct SharedConnection: Equatable, Sendable {
    /// The server's address without `/v1`, as the app stores it.
    var server: String
    /// This device's bearer token.
    var token: String
}

/// Where a `SharedConnection` is kept. The Keychain in the app and the extension; memory in tests.
protocol SharedConnectionStore: Sendable {
    /// False when it couldn't be saved.
    @discardableResult func save(_ connection: SharedConnection) -> Bool
    func load() -> SharedConnection?
    func clear()
}

struct KeychainSharedConnectionStore: SharedConnectionStore {
    /// The Keychain group both processes use. `$(AppIdentifierPrefix)` is added by the system to this entitlement entry.
    static let groupSuffix = "io.github.gi-os.june.shared"
    private let service = "io.github.gi-os.june.private-push"
    private let account = "connection"

    /// The full group name: the team's prefix, then the suffix. Read from the app's own entitlements at run time so no
    /// team id is written down in the repository.
    private var group: String? {
        // A version in the name: the first probe was readable only while unlocked, which a push on a locked phone can't use.
        var query: [String: Any] = [kSecClass as String: kSecClassGenericPassword, kSecAttrService as String: "june.group-probe.v2",
                                    kSecAttrAccount as String: "probe", kSecReturnAttributes as String: true]
        var out: AnyObject?
        var status = SecItemCopyMatching(query as CFDictionary, &out)
        if status == errSecItemNotFound {
            query[kSecValueData as String] = Data("x".utf8)
            // Readable after the first unlock, like the connection itself: the extension runs while the phone is locked.
            query[kSecAttrAccessible as String] = kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly
            query.removeValue(forKey: kSecReturnAttributes as String)
            status = SecItemAdd(query as CFDictionary, nil)
            query.removeValue(forKey: kSecAttrAccessible as String)
            query[kSecReturnAttributes as String] = true
            query.removeValue(forKey: kSecValueData as String)
            status = SecItemCopyMatching(query as CFDictionary, &out)
        }
        guard status == errSecSuccess, let attributes = out as? [String: Any],
              let own = attributes[kSecAttrAccessGroup as String] as? String,
              let dot = own.firstIndex(of: ".") else { return nil }
        return String(own[..<dot]) + "." + Self.groupSuffix
    }

    private func query(_ group: String) -> [String: Any] {
        [kSecClass as String: kSecClassGenericPassword, kSecAttrService as String: service, kSecAttrAccount as String: account,
         kSecAttrAccessGroup as String: group]
    }

    @discardableResult
    func save(_ connection: SharedConnection) -> Bool {
        guard let group, let data = try? JSONEncoder().encode(Stored(server: connection.server, token: connection.token)) else { return false }
        let status = SecItemUpdate(query(group) as CFDictionary, [kSecValueData as String: data] as CFDictionary)
        if status == errSecSuccess { return true }
        guard status == errSecItemNotFound else { return false }
        var add = query(group)
        add[kSecValueData as String] = data
        // Readable while the phone is locked (a notification can arrive then), never copied to another device.
        add[kSecAttrAccessible as String] = kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly
        return SecItemAdd(add as CFDictionary, nil) == errSecSuccess
    }

    func load() -> SharedConnection? {
        guard let group else { return nil }
        var q = query(group)
        q[kSecReturnData as String] = true
        q[kSecMatchLimit as String] = kSecMatchLimitOne
        var out: AnyObject?
        guard SecItemCopyMatching(q as CFDictionary, &out) == errSecSuccess, let data = out as? Data,
              let stored = try? JSONDecoder().decode(Stored.self, from: data) else { return nil }
        return SharedConnection(server: stored.server, token: stored.token)
    }

    func clear() {
        guard let group else { return }
        SecItemDelete(query(group) as CFDictionary)
    }

    private struct Stored: Codable { var server: String; var token: String }
}

/// What the home server answers to `GET /notifications/{id}`.
struct FetchedNotification: Decodable, Sendable, Equatable {
    var id: String
    var title: String
    var body: String
    /// The same `june` object a plain push carries, with the proposal's current `revision`.
    var june: [String: Scalar]?

    /// A value in the `june` object: text, a number or a flag.
    enum Scalar: Decodable, Sendable, Equatable {
        case text(String), number(Double), flag(Bool)

        init(from decoder: Decoder) throws {
            let c = try decoder.singleValueContainer()
            if let value = try? c.decode(Bool.self) { self = .flag(value) }
            else if let value = try? c.decode(Double.self) { self = .number(value) }
            else { self = .text(try c.decode(String.self)) }
        }

        var any: Any {
            switch self {
            case .text(let value): value
            case .number(let value): value.rounded() == value ? Int(value) : value
            case .flag(let value): value
            }
        }
    }
}

enum PrivatePush {
    /// `userInfo["june"]["notification_id"]`: set on a push whose words are on the server.
    static func notificationID(in userInfo: [AnyHashable: Any]) -> String? {
        guard let june = userInfo["june"] as? [String: Any], let id = june["notification_id"] as? String, !id.isEmpty else { return nil }
        return id
    }

    /// Whether a connection to this server is one the extension can use: `https`, or plain `http` only over Tailscale or to
    /// this phone. The app asks the same question before it says it can fetch, so the two never disagree.
    static func canFetch(server: String) -> Bool {
        guard let url = URL(string: server), let scheme = url.scheme?.lowercased(), let host = url.host(), !host.isEmpty else { return false }
        return scheme == "https" || (scheme == "http" && allowsBackgroundPlainHTTP(host: host))
    }

    /// Plain `http` from the extension or a widget: only to this phone itself. The app may use plain `http` over Tailscale,
    /// because the person is there and Tailscale is on. A background fetch can't know that: with Tailscale off, a hostile
    /// network could answer for a `.ts.net` name and read the token. Over Tailscale, the HTTPS address is the one to use.
    static func allowsBackgroundPlainHTTP(host: String) -> Bool {
        var h = host.lowercased()
        if h.hasPrefix("["), h.hasSuffix("]") { h = String(h.dropFirst().dropLast()) }
        if h == "localhost" || h.hasSuffix(".localhost") || h == "::1" { return true }
        let parts = h.split(separator: ".", omittingEmptySubsequences: false).map { Int($0) }
        return parts.count == 4 && parts[0] == 127 && parts.allSatisfy { ($0 ?? -1) >= 0 && ($0 ?? 256) <= 255 }
    }

    /// Set on the content once the words are in, so the app knows Approve on it was shown against the real text.
    static let fetchedKey = "june_fetched"

    static func wasFetched(_ userInfo: [AnyHashable: Any]) -> Bool { userInfo[fetchedKey] as? Bool == true }

    enum Failure: Error, Equatable { case noConnection, badAddress, notAvailable, badAnswer }

    /// Asks the home server for the words. Plain `http` goes only to this phone itself (see `allowsBackgroundPlainHTTP`),
    /// and the token goes nowhere else. A short timeout: the extension has about 30 seconds in all, and a plain alert is
    /// already on the screen if this fails.
    static func fetch(id: String, connection: SharedConnection?, session: URLSession = .shared, timeout: TimeInterval = 10) async throws -> FetchedNotification {
        guard let connection else { throw Failure.noConnection }
        guard id.count <= 64, id.allSatisfy({ $0.isASCII && ($0.isLetter || $0.isNumber || $0 == "_" || $0 == "-") }) else { throw Failure.badAnswer }
        guard var base = URL(string: connection.server), let scheme = base.scheme?.lowercased(), let host = base.host(), !host.isEmpty,
              scheme == "https" || (scheme == "http" && allowsBackgroundPlainHTTP(host: host)) else { throw Failure.badAddress }
        base.append(path: "v1/notifications/\(id)")
        var request = URLRequest(url: base, timeoutInterval: timeout)
        request.setValue("Bearer \(connection.token)", forHTTPHeaderField: "Authorization")
        request.setValue("application/json", forHTTPHeaderField: "Accept")
        let (data, response) = try await session.data(for: request)
        guard let http = response as? HTTPURLResponse else { throw Failure.badAnswer }
        // 404 once it is older than 24 hours (or never was), 401 when the token is gone: the plain alert stays.
        guard http.statusCode == 200 else { throw Failure.notAvailable }
        let decoder = JSONDecoder()
        decoder.keyDecodingStrategy = .convertFromSnakeCase
        guard let fetched = try? decoder.decode(FetchedNotification.self, from: data), fetched.id == id else { throw Failure.badAnswer }
        return fetched
    }

    /// The same rule as the app's: plain http only over Tailscale or to this phone itself.
    static func allowsPlainHTTP(host: String) -> Bool {
        var h = host.lowercased()
        if h.hasPrefix("["), h.hasSuffix("]") { h = String(h.dropFirst().dropLast()) }
        if h == "localhost" || h.hasSuffix(".localhost") || h == "::1" || h.hasSuffix(".ts.net") || h.hasPrefix("fd7a:115c:a1e0:") { return true }
        let parts = h.split(separator: ".", omittingEmptySubsequences: false).map { Int($0) }
        guard parts.count == 4, parts.allSatisfy({ ($0 ?? -1) >= 0 && ($0 ?? 256) <= 255 }) else { return false }
        let o = parts.compactMap { $0 }
        return o[0] == 127 || (o[0] == 100 && (64...127).contains(o[1]))
    }

    /// Puts the fetched words in, keeping what the push already said about what to open and which revision it was.
    /// Whatever the server's `june` says wins for each key it has (its revision is the current one); the push's keys it
    /// doesn't have stay.
    static func apply(_ fetched: FetchedNotification, to content: UNMutableNotificationContent) {
        content.title = fetched.title
        content.body = fetched.body
        var june = content.userInfo["june"] as? [String: Any] ?? [:]
        for (key, value) in fetched.june ?? [:] { june[key] = value.any }
        var info = content.userInfo
        info["june"] = june
        info[fetchedKey] = true
        content.userInfo = info
    }
}
