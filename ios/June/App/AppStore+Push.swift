import Foundation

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
            openLink(link)
        }
    }
}
