import Foundation

/// A `june://` link, read once and checked. Anything that isn't on this list is dropped, never guessed at.
///
/// - Screens: `june://today`, `days/<yyyy-mm-dd>`, `chat`, `map/<board>`, `learned`, `desk`
/// - `june://meetings/<id>`, `june://browser`, `june://reminders`, `june://apps` or `june://apps/<id>`
/// - `june://activity` (What June Did), `june://settings/notifications` and `june://settings/autonomy`
/// - `june://gate` (June's gate; a server with no gate opens Autonomy instead)
/// - `june://connect/<source id>` (only from a card: it starts that connector's sign-in)
/// - `june://pair?server=…&code=…` (only from outside the app)
///
/// A link only goes somewhere. It never approves, pays or changes anything; the one that starts a change
/// (`pair`) shows what it would do and waits for a tap (`asksFirst`).
enum DeepLink: Equatable {
    case pair(PairingLink)
    case screen(JuneTab, detail: String?)
    case meeting(String)
    case browser
    /// The Reminders screen (the reminders on the phone, with a checkbox for each).
    case reminders
    /// The apps June made, or one of them. An id that isn't one opens the list.
    case apps(String?)
    /// What June Did.
    case activity
    /// Starts connecting one source, from a Today card's Connect.
    case connect(String)
    /// The notification settings (`june://settings/notifications`). Plain `june://settings` is not a link.
    case notificationSettings
    /// What June does on her own (`june://settings/autonomy`).
    case autonomySettings
    /// June's gate (`june://gate`). On a server with no gate it opens Autonomy.
    case gate

    /// Where a link came from. A pairing link from a card is dropped: only someone outside the app can hand one over,
    /// and then the person still has to confirm it.
    enum Origin { case outside, server }

    /// True when following the link would change something, so the app asks first.
    var asksFirst: Bool {
        if case .pair = self { return true }
        return false
    }

    /// The link, or nil to drop it: wrong scheme, a host or action June doesn't know, extra parts, or odd characters.
    static func parse(_ url: URL, from origin: Origin = .outside) -> DeepLink? {
        guard url.scheme?.lowercased() == "june",
              let comps = URLComponents(url: url, resolvingAgainstBaseURL: false),
              comps.user == nil, comps.password == nil, comps.port == nil,
              let host = comps.host?.lowercased(), !host.isEmpty else { return nil }
        let parts = comps.path.split(separator: "/", omittingEmptySubsequences: true).map(String.init)
        let hasQuery = !(comps.queryItems ?? []).isEmpty

        if host == "pair" {
            guard origin == .outside, parts.isEmpty, let link = PairingLink(url: url) else { return nil }
            return .pair(link)
        }
        if host == "connect" {
            // Connecting is for a card's own button: a link from outside the app is dropped.
            guard origin == .server, !hasQuery, comps.fragment == nil, parts.count == 1, ConnectLink.isValid(parts[0]) else { return nil }
            return .connect(parts[0])
        }
        if host == "apps" {
            guard !hasQuery, comps.fragment == nil else { return nil }
            return .apps(parts.count == 1 && isAppID(parts[0]) ? parts[0] : nil)
        }
        if host == "activity" {
            return !hasQuery && parts.isEmpty && comps.fragment == nil ? .activity : nil
        }
        if host == "settings" {
            guard !hasQuery, comps.fragment == nil else { return nil }
            switch parts {
            case ["notifications"]: return .notificationSettings
            case ["autonomy"]: return .autonomySettings
            default: return nil
            }
        }
        if host == "gate" {
            return !hasQuery && parts.isEmpty && comps.fragment == nil ? .gate : nil
        }
        // Everything else takes no query and at most one path part.
        guard !hasQuery, parts.count <= 1, comps.fragment == nil else { return nil }
        let detail = parts.first
        if let detail, !isSafeID(detail) { return nil }

        switch host {
        case "browser": return detail == nil ? .browser : nil
        case "reminders": return detail == nil ? .reminders : nil
        case "meetings": return detail.map(DeepLink.meeting) ?? nil
        default:
            guard let tab = JuneTab(rawValue: host) else { return nil }
            switch tab {
            case .days:
                // A real day written as yyyy-mm-dd: 2026-13-40 would otherwise roll over into another day.
                if let detail, DayKey.date(detail).map(DayKey.key) != detail { return nil }
            case .map:
                break
            default:
                if detail != nil { return nil }
            }
            return .screen(tab, detail: detail)
        }
    }

    /// App ids are plain words like `app_budget`: letters, digits, `_` and `-`, up to 64.
    static func isAppID(_ text: String) -> Bool {
        !text.isEmpty && text.count <= 64 && text.allSatisfy { $0.isASCII && ($0.isLetter || $0.isNumber || $0 == "_" || $0 == "-") }
    }

    /// Letters, digits, `-`, `_` and `.`, up to 64: what ids, boards and days are made of.
    static func isSafeID(_ text: String) -> Bool {
        !text.isEmpty && text.count <= 64 && text.allSatisfy { $0.isASCII && ($0.isLetter || $0.isNumber || "-_.".contains($0)) }
    }
}
