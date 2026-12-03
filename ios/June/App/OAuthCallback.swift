import Foundation

/// What a sign-in brings back to the app (contract 0.11, "Sign-in with a metadata document"): the service sends the person
/// back to `june://oauth/callback?state=…&code=…`, or `…&error=…` when they said no or it failed.
///
/// This is the only reader of that address. The sign-in sheet hands over the address it ended with, and anything that is not
/// exactly this callback is dropped, so a page that sends the sheet to another `june://` link gets nothing from the app.
/// The app never sees a token: it only passes `state` and `code` (or `error`) to the server, which holds the PKCE verifier,
/// and the server refuses a callback from any device but the one that started the sign-in.
struct OAuthCallback: Equatable, Sendable {
    let state: String
    let code: String?
    let error: String?

    /// The callback in `url`, or nil for anything else.
    ///
    /// Accepted: scheme `june`, host `oauth`, path `/callback` (case does not matter in the scheme or the host), with
    /// one `state` and either one `code` or one `error`. Refused: a user, password, port or fragment; any other host or
    /// path (`/callback/`, `/callback/x`); a `state`, `code` or `error` that is missing, empty, too long or there twice;
    /// a `code` and an `error` together. Other query items (an `iss`, an `error_description`) are ignored and never sent.
    init?(url: URL) {
        guard url.scheme?.lowercased() == "june",
              let parts = URLComponents(url: url, resolvingAgainstBaseURL: false),
              parts.host?.lowercased() == "oauth",
              parts.path == "/callback",
              parts.user == nil, parts.password == nil, parts.port == nil, parts.fragment == nil else { return nil }
        let items = parts.queryItems ?? []
        func times(_ name: String) -> Int { items.filter { $0.name == name }.count }
        func value(_ name: String, limit: Int) -> String? {
            guard let text = items.first(where: { $0.name == name })?.value, !text.isEmpty, text.utf8.count <= limit else { return nil }
            return text
        }
        guard times("state") == 1, times("code") + times("error") == 1,
              let state = value("state", limit: 2_048) else { return nil }
        let code = value("code", limit: 8_192)
        let error = value("error", limit: 512)
        guard code != nil || error != nil else { return nil }
        self.state = state
        self.code = code
        self.error = error
    }
}
