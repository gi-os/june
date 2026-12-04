import Foundation

/// Which server addresses June will talk to. One rule, used by Settings, pairing links, redirects and the client:
/// `https` anywhere, plain `http` only over Tailscale or to this phone itself. Never plain `http` across a network.
enum ServerAddress {
    enum Problem: Error, Equatable, Sendable {
        case empty
        case unreadable
        /// Plain `http` to a host that is not Tailscale or this phone.
        case plainHTTP(host: String)

        /// Short words for under the address field.
        var message: String {
            switch self {
            case .empty: "Enter your server's address."
            case .unreadable: "That does not look like an address."
            case .plainHTTP: "Plain http is not safe here. Use https or a Tailscale address."
            }
        }
    }

    /// What June would use for `text`, or what is wrong with it.
    static func check(_ text: String) -> Result<String, Problem> {
        let normalized = HTTPJuneAPI.normalizedAddress(text)
        guard !normalized.isEmpty else { return .failure(.empty) }
        guard let url = URL(string: normalized), let scheme = url.scheme?.lowercased(),
              let host = url.host(), !host.isEmpty, url.user == nil, url.password == nil,
              scheme == "http" || scheme == "https" else { return .failure(.unreadable) }
        if scheme == "http", !allowsPlainHTTP(host: host) { return .failure(.plainHTTP(host: host)) }
        return .success(normalized)
    }

    /// True when a request to `url` may go out: `https`, or `http` to a host that passes `allowsPlainHTTP`.
    static func isSafe(_ url: URL) -> Bool {
        switch url.scheme?.lowercased() {
        case "https": return !(url.host() ?? "").isEmpty
        case "http": return url.host().map(allowsPlainHTTP(host:)) ?? false
        default: return false
        }
    }

    /// Tailscale's own names and addresses: names that end in ts.net, the 100.64 to 100.127 block, and fd7a:115c:a1e0::/48.
    static func isTailscale(host: String) -> Bool {
        var h = host.lowercased()
        if h.hasPrefix("["), h.hasSuffix("]") { h = String(h.dropFirst().dropLast()) }
        if h.hasSuffix(".ts.net") || h.hasPrefix("fd7a:115c:a1e0:") || h == "fd7a:115c:a1e0::" { return true }
        let parts = h.split(separator: ".", omittingEmptySubsequences: false).map { Int($0) }
        guard parts.count == 4, parts.allSatisfy({ ($0 ?? -1) >= 0 && ($0 ?? 256) <= 255 }) else { return false }
        let octets = parts.compactMap { $0 }
        return octets[0] == 100 && (64...127).contains(octets[1])
    }

    /// Tailscale names and addresses, and this phone itself. Home-network addresses, `.local` names and one-word
    /// names don't count: anyone on that network could read the traffic or answer for the name.
    static func allowsPlainHTTP(host: String) -> Bool {
        var h = host.lowercased()
        if h.hasPrefix("["), h.hasSuffix("]") { h = String(h.dropFirst().dropLast()) }
        if h == "localhost" || h.hasSuffix(".localhost") || h == "::1" || h.hasSuffix(".ts.net") { return true }
        // Tailscale's IPv6 range, fd7a:115c:a1e0::/48.
        if h.hasPrefix("fd7a:115c:a1e0:") || h == "fd7a:115c:a1e0::" { return true }
        let parts = h.split(separator: ".", omittingEmptySubsequences: false).map { Int($0) }
        guard parts.count == 4, parts.allSatisfy({ ($0 ?? -1) >= 0 && ($0 ?? 256) <= 255 }) else { return false }
        let octets = parts.compactMap { $0 }
        switch (octets[0], octets[1]) {
        case (127, _): return true                // this phone
        case (100, 64...127): return true         // Tailscale addresses
        default: return false
        }
    }
}

/// Stops a redirect from taking a request to a place `ServerAddress` would not allow (https to http, for one).
final class SecureRedirects: NSObject, URLSessionTaskDelegate, @unchecked Sendable {
    static let shared = SecureRedirects()

    func urlSession(_ session: URLSession, task: URLSessionTask, willPerformHTTPRedirection response: HTTPURLResponse,
                    newRequest request: URLRequest, completionHandler: @escaping (URLRequest?) -> Void) {
        completionHandler(Self.allows(request.url) ? request : nil)
    }

    static func allows(_ url: URL?) -> Bool { url.map(ServerAddress.isSafe) ?? false }
}
