import Foundation

/// A pairing link from the server (contract 0.3.2): the address to use and the pairing code, in one step.
///
/// - App link: `june://pair?server=<base>&code=<code>`
/// - Web link: `<base>/pair#code=<code>`, the page the server serves; pasted into Settings or opened in the app.
struct PairingLink: Equatable, Sendable {
    /// The server's address without `/v1`, normalized the way Settings stores it.
    let server: String
    let code: String

    /// What the confirmation shows: the host, its port and the path June is served under.
    var serverName: String {
        guard let comps = URLComponents(string: server), let host = comps.host else { return server }
        var name = host
        if let port = comps.port { name += ":\(port)" }
        if !comps.path.isEmpty, comps.path != "/" { name += comps.path }
        return name
    }

    init?(url: URL) {
        guard let comps = URLComponents(url: url, resolvingAgainstBaseURL: false),
              let scheme = comps.scheme?.lowercased() else { return nil }
        switch scheme {
        case "june":
            // june://pair?server=…&code=…
            guard comps.host?.lowercased() == "pair" else { return nil }
            let items = comps.queryItems ?? []
            guard let server = items.first(where: { $0.name == "server" })?.value,
                  let code = items.first(where: { $0.name == "code" })?.value else { return nil }
            self.init(server: server, code: code)
        case "http", "https":
            // <base>/pair#code=…
            var path = comps.path
            while path.hasSuffix("/") { path.removeLast() }
            guard path.lowercased().hasSuffix("/pair"), let code = Self.code(fromFragment: comps.fragment) else { return nil }
            path.removeLast("/pair".count)
            var base = comps
            base.path = path
            base.query = nil
            base.fragment = nil
            guard let server = base.string else { return nil }
            self.init(server: server, code: code)
        default:
            return nil
        }
    }

    /// Reads a link pasted as text. Plain addresses aren't links, so they return nil.
    init?(text: String) {
        let trimmed = text.trimmingCharacters(in: .whitespacesAndNewlines)
        guard trimmed.contains("://"), let url = URL(string: trimmed) else { return nil }
        self.init(url: url)
    }

    /// The link in `new` when the edit from `old` put in more than one character at once (a paste),
    /// so typing an address never stops halfway at "…#code=1". Compares what was inserted, not the
    /// length, so pasting a short link over a longer address still counts.
    static func pasted(replacing old: String, with new: String) -> PairingLink? {
        let a = Array(old), b = Array(new)
        var prefix = 0
        while prefix < a.count, prefix < b.count, a[prefix] == b[prefix] { prefix += 1 }
        var suffix = 0
        while suffix < a.count - prefix, suffix < b.count - prefix,
              a[a.count - 1 - suffix] == b[b.count - 1 - suffix] { suffix += 1 }
        guard b.count - prefix - suffix > 1 else { return nil }
        return PairingLink(text: new)
    }

    /// Only full http or https addresses with a host, and plain http only where Settings allows it.
    private init?(server: String, code: String) {
        let trimmedCode = code.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmedCode.isEmpty, trimmedCode.count <= 64,
              trimmedCode.allSatisfy({ $0.isASCII && ($0.isLetter || $0.isNumber || $0 == "-") }) else { return nil }
        let raw = server.trimmingCharacters(in: .whitespacesAndNewlines)
        guard let comps = URLComponents(string: raw), let scheme = comps.scheme?.lowercased(),
              scheme == "http" || scheme == "https",
              let host = comps.host, !host.isEmpty, comps.user == nil, comps.password == nil else { return nil }
        if scheme == "http", !HTTPJuneAPI.allowsPlainHTTP(host: host) { return nil }
        self.server = HTTPJuneAPI.normalizedAddress(raw)
        self.code = trimmedCode
    }

    /// `code=123456` (or just `123456`) after the `#`.
    private static func code(fromFragment fragment: String?) -> String? {
        guard let fragment, !fragment.isEmpty else { return nil }
        for part in fragment.split(separator: "&") {
            let pair = part.split(separator: "=", maxSplits: 1).map(String.init)
            if pair.count == 2, pair[0] == "code" { return pair[1].removingPercentEncoding ?? pair[1] }
        }
        return fragment.contains("=") ? nil : fragment
    }
}
