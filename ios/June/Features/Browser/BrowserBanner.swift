import Foundation

/// How long June leaves the browser to you. The server hands it back by itself after this many seconds without input
/// from you (contract 0.5, "Any input from you makes the state yours").
enum BrowserIdle {
    /// `-JuneBrowserIdle 40` makes it 40 seconds (Debug builds only), so the warning can be seen without a wait.
    static let limit: TimeInterval = LaunchFlags.string("JuneBrowserIdle").flatMap(TimeInterval.init) ?? 120
    /// The last stretch of it that the view says out loud.
    static var warning: TimeInterval { min(30, limit / 4) }
}

/// What June asked of you when she stopped, kept while you have the browser so the banner still says what she needs.
/// The server's `yours` state carries no note, and your first tap makes it `yours`.
struct BrowserHandoff: Equatable, Sendable {
    var note: String?
}

extension BrowserHelp {
    /// What June asks, worded from why and where: "shop.example is checking for a person". The site is the server's, so
    /// it goes through `BrowserBanner.asciiHost` like every site on the screen: one that is not ASCII is left out.
    var request: String {
        let site = BrowserBanner.asciiHost(self.site)
        return switch reason {
        case .personCheck: site.map { "\($0) is checking for a person" } ?? "A page is checking for a person"
        case .oneTimeCode: site.map { "\($0) wants a code" } ?? "A page wants a code"
        case .signIn: site.map { "Finish signing in to \($0)" } ?? "Finish signing in"
        case .payment: site.map { "Pay on \($0)" } ?? "Pay on this page"
        case .other: site.map { "June needs you on \($0)" } ?? "June needs you in the browser"
        }
    }
}

/// Whose page it is, as the server says it (new in 0.13): the registered domain, and under it the full host. An older
/// server says neither, and the host is read from the page's address.
struct BrowserPlace: Equatable, Sendable {
    var site: String?
    var host: String

    /// The first line: the registered domain, or the host when the server didn't say it.
    var headline: String { site ?? host }
    /// The second line: the full host, when it says more than the first.
    var detail: String? {
        guard let site, site != host else { return nil }
        return host
    }

    /// From what the server said about the page, or else from the page's own address. Nil when there is no page. What
    /// the server said goes through `BrowserBanner.asciiHost`: a name that is not ASCII is not shown, and the host of
    /// the address (which is in ASCII) takes its place.
    static func make(site: String?, host: String?, url: String) -> BrowserPlace? {
        guard let host = BrowserBanner.asciiHost(host) ?? BrowserBanner.host(of: url) else { return nil }
        return BrowserPlace(site: BrowserBanner.asciiHost(site), host: host)
    }
}

/// What the banner above the page says and offers. Plain values, so every state can be tested without a screen.
struct BrowserBanner: Equatable, Sendable {
    enum Kind: Equatable, Sendable {
        /// June stopped and waits for you.
        case needsYou
        /// You have the browser.
        case yours
        /// You gave it back.
        case carryingOn
    }

    var kind: Kind
    /// June's own words about what she needs (the server's `note`).
    var note: String?
    /// While you have the browser and have not touched it for a while: whole seconds until June takes it back.
    var takesBackIn: Int?
    /// True when June asked for you, so the button says what it does for her.
    var asked: Bool
    /// Whose page it is, where the browser is now. It is shown the whole time you have the browser, because a page that
    /// looks like a check is the easiest way to get you to type into it.
    var place: BrowserPlace? = nil
    /// What the server said about the request (new in 0.13), while she waits for you and while you have the browser.
    var help: BrowserHelp? = nil

    /// The words that say what she needs: the request, worded from why and where, when the server said it; her note
    /// when it didn't (an older server).
    var message: String? {
        if let help { return help.request }
        guard let note, !note.isEmpty else { return nil }
        return note
    }

    /// Her own words as well, when they say more than the request does.
    var detail: String? {
        guard let help, let note, !note.isEmpty, note != help.request else { return nil }
        return note
    }

    /// A line of warning where one is due: a password or a card field is on a page that is checking for a person.
    var caution: String? {
        guard kind != .carryingOn else { return nil }
        return Self.caution(for: help)
    }

    static func caution(for help: BrowserHelp?) -> String? {
        guard let help, help.reason == .personCheck, let warning = help.warning else { return nil }
        switch warning {
        case .passwordField: return "A person check never needs your password."
        case .cardField: return "A person check never needs your card."
        case .other: return "A person check never needs a password or a card."
        }
    }

    /// How to slide or drag something on a person check: a finger that stays down. Only where the server said it asked
    /// for a check, so a server that can't take a drag doesn't promise one.
    var dragHint: String? {
        guard kind != .carryingOn, help?.reason == .personCheck else { return nil }
        return "To slide something, press and hold, then drag."
    }

    /// "The check looks done": the server sees the check is gone, so the browser can go back to her at once.
    var doneLine: String? {
        guard kind != .carryingOn, let help, help.done == true else { return nil }
        return help.reason == .personCheck ? "The check looks done" : "Looks done"
    }

    /// How long "June is carrying on" stays after you hand the browser back.
    static let carryingOnFor: TimeInterval = 6

    /// The state line: what the browser is doing, in a few words.
    var heading: String {
        switch kind {
        case .needsYou: "June needs you"
        case .yours: "You have it"
        case .carryingOn: "June is carrying on"
        }
    }

    /// The one button, which hands the browser back. Its words are the app's own ("Let June continue" when she asked,
    /// "Hand back" when you took it).
    var buttonTitle: String? {
        switch kind {
        case .needsYou, .yours: asked ? "Let June continue" : "Hand back"
        case .carryingOn: nil
        }
    }

    /// "June takes it back in 20 seconds", for the last stretch of the idle time.
    var idleLine: String? {
        guard kind == .yours, let seconds = takesBackIn else { return nil }
        if seconds <= 0 { return "June is taking it back" }
        return "June takes it back in \(seconds) \(seconds == 1 ? "second" : "seconds")"
    }

    /// The host of an address as the page's own address says it, or nil when there is none (a blank page). What comes
    /// before an at sign in the address is not the host: a page can put a familiar name there and be on another site.
    /// It is the host as the address has it, in ASCII: a name with other letters in it stays in its `xn--` form, and
    /// nothing in it is decoded.
    static func host(of address: String) -> String? {
        asciiHost(URLComponents(string: address)?.encodedHost)
    }

    /// A host or site as the banner may show it: lowercase, without a dot at the end, and printable ASCII only (no
    /// letters of other alphabets, no space, no control character), or nil. Whatever names the site goes through here,
    /// the address of the page or, once the app reads them, the `site` and `host` the server sends, so none of them
    /// can pass for another name by its letters.
    static func asciiHost(_ host: String?) -> String? {
        // ASCII is checked before the case is changed: a letter that lowercases to ASCII is still not ASCII.
        guard let host, host.unicodeScalars.allSatisfy({ $0.value > 0x20 && $0.value < 0x7F }) else { return nil }
        let lower = host.lowercased()
        let trimmed = lower.hasSuffix(".") ? String(lower.dropLast()) : lower
        return trimmed.isEmpty ? nil : trimmed
    }

    /// The banner for the browser as it stands, or nil when there is nothing to say (June is working, or idle).
    /// - `handoff`: what she asked, while it lasts: from her asking until she has the browser again.
    /// - `handedBackAt`: when you gave it back, for the line that says she goes on.
    /// - `lastInput`: your last tap, scroll or key while you have it, which the server's idle time counts from.
    /// - `place`: whose page the browser is on now.
    /// - `help`: what the server said June asked (why, and of which site), from a server that says it.
    static func make(state: BrowserState, handoff: BrowserHandoff?, help: BrowserHelp? = nil, handedBackAt: Date?,
                     lastInput: Date?, now: Date, place: BrowserPlace? = nil, idleLimit: TimeInterval = BrowserIdle.limit,
                     warning: TimeInterval = BrowserIdle.warning) -> BrowserBanner? {
        if let handedBackAt, now.timeIntervalSince(handedBackAt) < carryingOnFor {
            return BrowserBanner(kind: .carryingOn, note: nil, takesBackIn: nil, asked: false)
        }
        switch state {
        case .needsYou:
            return BrowserBanner(kind: .needsYou, note: handoff?.note, takesBackIn: nil, asked: true, place: place, help: help)
        case .yours:
            var left: Int?
            if let lastInput {
                let idle = now.timeIntervalSince(lastInput)
                if idle >= idleLimit - warning { left = max(0, Int((idleLimit - idle).rounded(.up))) }
            }
            return BrowserBanner(kind: .yours, note: handoff?.note, takesBackIn: left, asked: handoff != nil || help != nil,
                                 place: place, help: help)
        case .idle, .working:
            return nil
        }
    }
}
