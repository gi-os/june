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

    /// Called whenever the client is rebuilt. When the connection changed, notifications from the old one are cleared.
    func notePushConnection(server: String, token: String?) {
        updateSharedConnection(server: server, token: token)
        let identity = PushConnection.identity(server: server, token: token, sample: useSampleData)
        if PushConnection.mark(identity: identity, defaults: defaults) {
            UNUserNotificationCenter.current().removeAllDeliveredNotifications()
        }
    }

    /// Tells the notification extension which server to ask for a private notification's words, and with which token.
    /// Sample mode, an unpaired phone and an address the extension can't use (plain http on a home network) clear it. If it can't be saved (no shared Keychain group, as in an unsigned
    /// build), the app doesn't say it can fetch, and the server sends the plain alert instead.
    func updateSharedConnection(server: String, token: String?) {
        // Only a connection the extension may use: its rule for the address is the same one it checks before a request.
        guard !useSampleData, let token, !server.isEmpty, PrivatePush.canFetch(server: server) else {
            PrivatePushConnection.store.clear()
            canFetchPrivateNotifications = false
            return
        }
        canFetchPrivateNotifications = PrivatePushConnection.store.save(SharedConnection(server: server, token: token))
    }

    var pushConnectionSince: Date? { PushConnection.since(defaults) }

    /// A tap on a notification. A proposal opens where you approve it (Face ID runs there when it costs money);
    /// anything else opens its link.
    func open(notification payload: PushPayload?) {
        guard let payload else { return }
        if let id = payload.proposalId {
            if showSettings { applyServerAddress() }
            showSettings = false
            activityRoute = false
            notificationSettingsRoute = false
            perform(Action(id: "push", label: "", kind: .approve, target: id))
        } else if let link = payload.link {
            // Whatever is open would cover where the link leads. The ones that open a sheet of their own set it again.
            if showSettings { applyServerAddress() }
            showSettings = false
            activityRoute = false
            notificationSettingsRoute = false
            openLink(link)
        }
    }
}

/// The one place the app keeps the connection the notification extension reads. Tests put a store of their own here.
enum PrivatePushConnection {
    nonisolated(unsafe) static var store: any SharedConnectionStore = KeychainSharedConnectionStore()
}
