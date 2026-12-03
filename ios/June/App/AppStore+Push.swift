import CryptoKit
import Foundation
import UserNotifications

/// Which server and pairing the app talks to, as far as notifications are concerned. A notification belongs to the
/// connection that sent it: after the phone switches servers, an old Approve or Deny must not reach the new one
/// (ids and revisions can repeat across servers). The payload carries no server identity, so the app keeps the time
/// the current connection began and acts in the background only on notifications delivered after it.
enum PushConnection {
    static let identityKey = "JunePushConnection"
    static let sinceKey = "JunePushConnectionSince"

    /// One string per server and pairing. The token is hashed, so it isn't stored.
    static func identity(server: String, token: String?, sample: Bool) -> String {
        if sample { return "sample" }
        let digest = SHA256.hash(data: Data((token ?? "").utf8))
        return server + "|" + digest.prefix(6).map { String(format: "%02x", $0) }.joined()
    }

    /// Notes the connection in use. Returns true when it is a different one from last time (not the very first).
    @discardableResult
    static func mark(identity: String, defaults: UserDefaults, now: Date = .now) -> Bool {
        let previous = defaults.string(forKey: identityKey)
        guard previous != identity else { return false }
        defaults.set(identity, forKey: identityKey)
        defaults.set(now.timeIntervalSince1970, forKey: sinceKey)
        return previous != nil
    }

    static func since(_ defaults: UserDefaults) -> Date? {
        defaults.object(forKey: sinceKey) == nil ? nil : Date(timeIntervalSince1970: defaults.double(forKey: sinceKey))
    }

    /// True when a notification was delivered while this connection was the one in use.
    static func isCurrent(sent: Date?, since: Date?) -> Bool {
        guard let sent, let since else { return false }
        return sent >= since
    }
}

/// Where notifications and the `june://activity` and `june://settings/notifications` links lead.
extension AppStore {
    /// Shows What June Did. Settings closes first, so the page isn't hidden behind it.
    func openActivity() {
        if showSettings { applyServerAddress() }
        showSettings = false
        notificationSettingsRoute = false
        activityRoute = true
    }

    /// `june://settings` opens Settings; `june://settings/notifications` opens the notification settings.
    func openSettings(_ screen: String? = nil) {
        if showSettings { applyServerAddress() }
        activityRoute = false
        if screen?.lowercased() == "notifications" {
            showSettings = false
            notificationSettingsRoute = true
        } else {
            notificationSettingsRoute = false
            showSettings = true
        }
    }

    /// Called whenever the client is rebuilt. When the connection changed, notifications from the old one are cleared, and
    /// the old server is told to stop pushing to this phone (best effort: the payload names no server, so a push that
    /// still came from it could not be told apart from the new one's).
    func notePushConnection(server: String, token: String?, previous: (any JuneAPI)?) {
        let identity = PushConnection.identity(server: server, token: token, sample: useSampleData)
        if PushConnection.mark(identity: identity, defaults: defaults) {
            UNUserNotificationCenter.current().removeAllDeliveredNotifications()
            if let old = previous as? HTTPJuneAPI, old.token != nil { Task { try? await old.unregisterPush() } }
        }
    }

    var pushConnectionSince: Date? { PushConnection.since(defaults) }

    /// Closes whatever would cover where a notification leads: Settings, What June Did, the notification settings, and on a
    /// phone a proposal, money or browser sheet. A wiki page or a draft stays: they can hold text that isn't saved, so a
    /// notification waits for them (`pendingNotification`). Only notifications do this; moving around keeps its backs.
    private func closeCoveringScreens() {
        if showSettings { applyServerAddress() }
        showSettings = false
        activityRoute = false
        notificationSettingsRoute = false
        proposalRoute = nil; moneyRoute = false; browserRoute = false; meetingRoute = nil
        // The Reminders and Apps sheets too: a notification that goes to a tab would otherwise open it behind them.
        remindersRoute = false; appsRoute = nil
    }

    /// Opens the notification that waited for a wiki page or a draft, once both are closed.
    func openPendingNotification() {
        guard wikiRoute == nil, draftRoute == nil, let payload = pendingNotification else { return }
        pendingNotification = nil
        open(notification: payload)
    }

    /// A tap on a notification. An approval (`june.needs_you` and its cost twin, or one the app posted itself) opens the
    /// proposal, where you approve it (Face ID runs there when it costs money). Everything else (a finished proposal, a
    /// reminder, the recap, browser help) opens its link, even when it also names a proposal.
    func open(notification payload: PushPayload?) {
        guard let payload else { return }
        if wikiRoute != nil || draftRoute != nil { pendingNotification = payload; return }
        let category = payload.category.flatMap(PushCategory.init(rawValue:))
        let isApproval = category == nil || category == .needsYou || category == .needsYouCost
        if let id = payload.proposalId, isApproval || payload.link == nil {
            closeCoveringScreens()
            perform(Action(id: "push", label: "", kind: .approve, target: id))
        } else if let link = payload.link {
            closeCoveringScreens()   // links that open a sheet of their own set it again
            openLink(link)
        }
    }
}
