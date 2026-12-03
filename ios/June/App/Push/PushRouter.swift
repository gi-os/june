import Foundation
import UIKit
import UserNotifications

/// What Approve and Deny on a notification do, without opening June.
struct PushActionRunner: Sendable {
    enum Outcome: Equatable, Sendable {
        /// The decision is recorded.
        case done
        /// Needs the app (a cost to confirm with Face ID, or nothing to go on).
        case needsApp
        /// The proposal changed or was decided since the notification went out.
        case changed
        case failed
    }

    var fetch: @Sendable (_ id: String) async throws -> Proposal
    var decide: @Sendable (_ id: String, _ decision: ProposalDecisionRequest.Decision, _ revision: Int?) async throws -> Proposal
    /// True when this phone signs its approvals on this connection (contract 0.10). The server turns an unsigned approval
    /// down, and a signed one needs the approval screen's check of what is being approved, so those go to the app.
    var phoneSigns: Bool

    init(phoneSigns: Bool = false,
         fetch: @escaping @Sendable (String) async throws -> Proposal,
         decide: @escaping @Sendable (String, ProposalDecisionRequest.Decision, Int?) async throws -> Proposal) {
        self.phoneSigns = phoneSigns; self.fetch = fetch; self.decide = decide
    }

    init(api: any JuneAPI, phoneSigns: Bool = false) {
        self.init(phoneSigns: phoneSigns,
                  fetch: { try await api.proposal(id: $0) },
                  decide: { try await api.decideProposal(id: $0, decision: $1, revision: $2) })
    }

    func run(_ action: PushAction, payload: PushPayload?) async -> Outcome {
        guard let id = payload?.proposalId, let payload else { return .needsApp }
        // The alert's proposal id could belong to another server (the phone switched servers and an old alert came late),
        // so a button acts only on a proposal that still looks like what the alert said: same title, still waiting, and the
        // revision the alert named. Anything else is shown in the app.
        guard let alertTitle = payload.title else { return .needsApp }
        guard let proposal = try? await fetch(id) else { return .failed }
        guard proposal.status == .waiting,
              PushPayload.normalizedTitle(proposal.title) == PushPayload.normalizedTitle(alertTitle),
              payload.revision == nil || proposal.revision == nil || proposal.revision == payload.revision else { return .changed }
        switch action {
        case .deny:
            return await send(id, .deny, revision: payload.revision)
        case .approve:
            // Approving goes through only for the revision the notification told about, and never for anything that costs
            // money (that needs the app and Face ID, whatever category the notification came in), nor for a phone that signs.
            guard let revision = payload.revision else { return .needsApp }
            if proposal.cost != nil || proposal.intent != nil || phoneSigns { return .needsApp }
            return await send(id, .approve, revision: revision)
        }
    }

    private func send(_ id: String, _ decision: ProposalDecisionRequest.Decision, revision: Int?) async -> Outcome {
        do {
            _ = try await decide(id, decision, revision)
            return .done
        } catch {
            if case JuneAPIError.server(_, let code, _) = error, code == "conflict" || code == "not_found" { return .changed }
            return .failed
        }
    }
}

/// Where taps and buttons on notifications, and the device token, go. Set up at launch, before the app's screens exist.
@MainActor
final class PushRouter {
    static let shared = PushRouter()

    private weak var app: AppStore?
    private weak var notifications: NotificationsStore?
    /// What arrived before the stores did (a launch from a tap).
    private var waiting: [(action: String, payload: PushPayload?, sent: Date?)] = []
    private var waitingToken: Data?

    func attach(app: AppStore, notifications: NotificationsStore) {
        self.app = app
        self.notifications = notifications
        if let data = waitingToken {
            waitingToken = nil
            Task { await notifications.deviceToken(data) }
        }
        let queued = waiting
        waiting = []
        for item in queued { Task { await handle(action: item.action, payload: item.payload, sent: item.sent) } }
    }

    func tokenArrived(_ data: Data) {
        guard let notifications else { waitingToken = data; return }
        Task { await notifications.deviceToken(data) }
    }

    /// `-JuneNotificationTap browser` does what a tap on the notification for the browser does, as the app starts: the
    /// payload the server sends goes through the same reading and routing a real tap takes. For UI tests and
    /// screenshots. Debug builds only: in a Release build the flag reads as off.
    func tapFromLaunchFlag() {
        guard LaunchFlags.string("JuneNotificationTap") == "browser",
              let payload = PushPayload(userInfo: ["aps": ["category": PushCategory.needsYou.rawValue],
                                                   "june": ["card_id": "card_browser", "link": "june://browser"]])
        else { return }
        Task { await handle(action: UNNotificationDefaultActionIdentifier, payload: payload, sent: .now) }
    }

    /// A tap on a notification or one of its buttons.
    func handle(action identifier: String, payload: PushPayload?, sent: Date?) async {
        guard let app else { waiting.append((identifier, payload, sent)); return }
        switch identifier {
        case UNNotificationDismissActionIdentifier:
            return
        case UNNotificationDefaultActionIdentifier:
            app.open(notification: payload)
        default:
            guard let action = PushAction(rawValue: identifier) else { app.open(notification: payload); return }
            guard let api = app.api else { await followUp(.needsApp, payload: payload); return }
            // A notification from before the phone switched servers or pairings must not decide anything on this one.
            guard PushConnection.isCurrent(sent: sent, since: app.pushConnectionSince) else {
                await followUp(.changed, payload: payload)
                return
            }
            let outcome = await PushActionRunner(api: api, phoneSigns: app.signingKeys() != nil).run(action, payload: payload)
            if outcome != .done { await followUp(outcome, payload: payload) }
        }
    }

    /// Tells the person when a button on a notification couldn't do its job, with a notification that opens the proposal.
    private func followUp(_ outcome: PushActionRunner.Outcome, payload: PushPayload?) async {
        let content = UNMutableNotificationContent()
        switch outcome {
        case .done: return
        case .needsApp:
            content.title = "Open June to approve"
            content.body = "This one needs the app."
        case .changed:
            content.title = "This changed"
            content.body = "Open June to look at it again."
        case .failed:
            content.title = "Could not send that"
            content.body = "Open June to try again."
        }
        content.sound = .default
        content.userInfo = (payload ?? PushPayload()).userInfo
        let id = "june.follow-up.\(payload?.proposalId ?? UUID().uuidString)"
        try? await UNUserNotificationCenter.current().add(UNNotificationRequest(identifier: id, content: content, trigger: nil))
    }
}

/// Silent pushes (`{"aps": {"content-available": 1}, ...}`) wake the app in the background. The server uses them to say
/// "there is work for the phone". Features hook in here with one line, so this file doesn't need to know them.
/// Reminders (#161) sets it once at launch:
/// `PushWake.handler = { info in
///     guard PhoneTasks.wants(info) else { return .noData }
///     let outcome = await PhoneTasks.run()
///     return outcome.failed > 0 ? .failed : (outcome.done > 0 ? .newData : .noData)
/// }`
@MainActor
enum PushWake {
    /// Gets the notification's `userInfo` and says what came of it: `.newData`, `.noData` or `.failed`. Runs while iOS
    /// keeps the app awake, so it should finish within about 30 seconds.
    static var handler: (@MainActor ([AnyHashable: Any]) async -> UIBackgroundFetchResult)?

    /// What iOS is told. With no handler nothing was done, so `.noData`.
    static func run(_ userInfo: [AnyHashable: Any]) async -> UIBackgroundFetchResult {
        guard let handler else { return .noData }
        return await handler(userInfo)
    }
}

/// UIKit's side: the token, and what happens when a notification arrives or is tapped.
@MainActor
final class PushAppDelegate: NSObject, UIApplicationDelegate, UNUserNotificationCenterDelegate {
    func application(_ application: UIApplication,
                     didFinishLaunchingWithOptions launchOptions: [UIApplication.LaunchOptionsKey: Any]? = nil) -> Bool {
        // Before launch finishes, so a tap that started the app is delivered.
        let center = UNUserNotificationCenter.current()
        center.delegate = self
        center.setNotificationCategories(PushCategory.registered())
        return true
    }

    func application(_ application: UIApplication, didRegisterForRemoteNotificationsWithDeviceToken deviceToken: Data) {
        PushRouter.shared.tokenArrived(deviceToken)
    }

    /// A silent push, or a visible one while the app is in the background. Hands it to `PushWake.handler`.
    func application(_ application: UIApplication,
                     didReceiveRemoteNotification userInfo: [AnyHashable: Any]) async -> UIBackgroundFetchResult {
        return await PushWake.run(userInfo)
    }

    func application(_ application: UIApplication, didFailToRegisterForRemoteNotificationsWithError error: Error) {
        // No token (no network, or this build has no push entitlement). The next launch tries again.
    }

    /// While June is open, a notification still shows as a banner.
    nonisolated func userNotificationCenter(_ center: UNUserNotificationCenter, willPresent notification: UNNotification,
                                            withCompletionHandler completionHandler: @escaping @Sendable (UNNotificationPresentationOptions) -> Void) {
        completionHandler([.banner, .list, .sound])
    }

    /// A tap on a notification or one of its buttons. The completion handler is called on the main actor: UIKit takes the
    /// end of this callback back on the main thread, and stops the app (an assertion) if it comes from another one. That is
    /// why this is not the `async` version of the method, which answers from a background thread.
    nonisolated func userNotificationCenter(_ center: UNUserNotificationCenter, didReceive response: UNNotificationResponse,
                                            withCompletionHandler completionHandler: @escaping @Sendable () -> Void) {
        let action = response.actionIdentifier
        let payload = PushPayload(userInfo: response.notification.request.content.userInfo)
        let sent = response.notification.date
        Task { @MainActor in
            await PushRouter.shared.handle(action: action, payload: payload, sent: sent)
            completionHandler()
        }
    }
}
