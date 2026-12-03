import Foundation
import UserNotifications

/// The `june` object in a notification (contract 0.9): what to open, and what a lock screen action decides.
struct PushPayload: Equatable, Sendable {
    var cardId: String?
    var proposalId: String?
    /// The revision the person was told about. Approve and Deny send it back, so a proposal that changed is turned down.
    var revision: Int?
    /// `june://…`, opened through the app's link handling.
    var link: String?
    /// `aps.category`: what kind of notification it is (`PushCategory`). Nil for ones the app posts itself.
    var category: String?
    /// June raised the proposal after reading outside text: it can't be approved from a notification (contract 0.10).
    var readOutside = false
    /// A private notification's id (contract 0.10). Its words are on the home server.
    var notificationId: String?
    /// The extension fetched the words. Without that, the alert on the screen is the plain one, and Approve on it opens the app.
    var wordsFetched = false

    init(cardId: String? = nil, proposalId: String? = nil, revision: Int? = nil, link: String? = nil, category: String? = nil,
         readOutside: Bool = false, notificationId: String? = nil, wordsFetched: Bool = false) {
        self.cardId = cardId; self.proposalId = proposalId; self.revision = revision; self.link = link; self.category = category
        self.readOutside = readOutside; self.notificationId = notificationId; self.wordsFetched = wordsFetched
    }

    /// Reads a notification's `userInfo`. Nil when it carries no `june` object (the app just opens).
    init?(userInfo: [AnyHashable: Any]) {
        guard let june = userInfo["june"] as? [String: Any] else { return nil }
        func text(_ key: String) -> String? {
            guard let value = june[key] as? String, !value.isEmpty else { return nil }
            return value
        }
        category = (userInfo["aps"] as? [String: Any])?["category"] as? String
        cardId = text("card_id")
        proposalId = text("proposal_id")
        link = text("link")
        notificationId = text("notification_id")
        readOutside = june["read_outside"] as? Bool == true
        wordsFetched = PrivatePush.wasFetched(userInfo)
        // JSON numbers arrive as NSNumber; a server that quotes it still works.
        if let number = june["revision"] as? NSNumber, CFGetTypeID(number) != CFBooleanGetTypeID() {
            revision = number.intValue
        } else if let string = june["revision"] as? String {
            revision = Int(string)
        }
        if cardId == nil, proposalId == nil, revision == nil, link == nil, notificationId == nil { return nil }
    }

    /// What a notification we post ourselves carries, so a tap on it opens the same thing.
    var userInfo: [String: Any] {
        var june: [String: Any] = [:]
        if let cardId { june["card_id"] = cardId }
        if let proposalId { june["proposal_id"] = proposalId }
        if let revision { june["revision"] = revision }
        if let link { june["link"] = link }
        if readOutside { june["read_outside"] = true }
        if let notificationId { june["notification_id"] = notificationId }
        var out: [String: Any] = ["june": june]
        if let category { out["aps"] = ["category": category] }
        return out
    }
}

/// A button on a notification. Both work in the background; neither opens the app.
enum PushAction: String, CaseIterable, Sendable {
    case approve = "june.approve"
    case deny = "june.deny"

    var title: String {
        switch self {
        case .approve: "Approve"
        case .deny: "Deny"
        }
    }

    var symbol: String {
        switch self {
        case .approve: "checkmark"
        case .deny: "xmark"
        }
    }

    /// Runs only once the phone is unlocked, so a stranger holding it can't decide for you.
    var requiresUnlock: Bool { true }
    var isDestructive: Bool { self == .deny }
}

/// The categories the server puts in `aps.category` (`server/docs/notifications.md`), and the buttons each one carries.
enum PushCategory: String, CaseIterable, Sendable {
    /// A proposal with nothing to pay and words that may be shown: Approve and Deny right from the lock screen.
    case needsYou = "june.needs_you"
    /// A proposal with a cost, or a private one. Approving needs the app and Face ID, so there are no buttons:
    /// tapping it opens the app on the proposal.
    case needsYouCost = "june.needs_you.cost"
    /// Everything else (reminders, what finished, suggestions, the recap). Tapping opens its link.
    case info = "june.info"

    var actions: [PushAction] {
        switch self {
        case .needsYou: [.approve, .deny]
        case .needsYouCost, .info: []
        }
    }

    /// What a hidden preview says. The same words the server sends when it keeps a push private.
    static let hiddenPreviewsPlaceholder = "June has something for you"

    /// The system's categories, registered once at launch.
    static func registered() -> Set<UNNotificationCategory> {
        Set(allCases.map { category in
            // With previews hidden on the lock screen, the words are replaced by this line: the title and body never show.
            UNNotificationCategory(identifier: category.rawValue,
                                   actions: category.actions.map(\.notificationAction),
                                   intentIdentifiers: [],
                                   hiddenPreviewsBodyPlaceholder: hiddenPreviewsPlaceholder,
                                   options: [])
        })
    }
}

extension PushAction {
    var options: UNNotificationActionOptions {
        var out: UNNotificationActionOptions = []
        if requiresUnlock { out.insert(.authenticationRequired) }
        if isDestructive { out.insert(.destructive) }
        return out
    }

    var notificationAction: UNNotificationAction {
        UNNotificationAction(identifier: rawValue, title: title, options: options,
                             icon: UNNotificationActionIcon(systemImageName: symbol))
    }
}
