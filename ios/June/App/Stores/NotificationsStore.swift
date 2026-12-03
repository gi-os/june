import Foundation
import Observation
import UIKit
import UserNotifications

/// What iOS says about notifications for June.
enum PushPermission: Equatable, Sendable {
    /// Not asked yet, or not read yet.
    case notDetermined
    case allowed
    case denied
}

/// The system side of push, so the store can be tried without a phone.
@MainActor
protocol PushSystem {
    func permission() async -> PushPermission
    /// Shows the system's question. True when the answer was yes.
    func requestPermission() async -> Bool
    func registerForRemoteNotifications()
    func openSystemSettings()
}

@MainActor
struct SystemPush: PushSystem {
    func permission() async -> PushPermission {
        switch await UNUserNotificationCenter.current().notificationSettings().authorizationStatus {
        case .notDetermined: .notDetermined
        case .denied: .denied
        default: .allowed   // authorized, provisional, ephemeral
        }
    }

    func requestPermission() async -> Bool {
        (try? await UNUserNotificationCenter.current().requestAuthorization(options: [.alert, .sound, .badge])) ?? false
    }

    func registerForRemoteNotifications() { UIApplication.shared.registerForRemoteNotifications() }

    func openSystemSettings() {
        guard let url = URL(string: UIApplication.openNotificationSettingsURLString) else { return }
        UIApplication.shared.open(url)
    }
}

/// Push for this phone: permission, the token sent to the server, and what June may notify about.
@MainActor
@Observable
final class NotificationsStore {
    private(set) var settings: NotificationSettings?
    private(set) var permission: PushPermission = .notDetermined
    private(set) var isLoading = false
    var errorMessage: String?

    @ObservationIgnored private let resolveAPI: @MainActor () -> (any JuneAPI)?
    @ObservationIgnored private let system: any PushSystem
    @ObservationIgnored private let environment: PushEnvironment
    @ObservationIgnored private let defaults: UserDefaults
    /// Whether the extension can fetch private notifications' words on this connection (said to the server with the token).
    @ObservationIgnored var canFetch: @MainActor () -> Bool = { false }
    @ObservationIgnored private var queue: Task<Void, Never>?
    @ObservationIgnored private var quietTask: Task<Void, Never>?
    /// Counts the edits, so only the last answer replaces the screen.
    @ObservationIgnored private var sequence = 0
    /// Counts the connections. `reset()` starts a new one, and anything still running for an older one is dropped:
    /// it must not write to, or remember things about, the server that took over.
    @ObservationIgnored private var epoch = 0
    /// The token iOS gave us, and the one the server has (for the connection in use).
    @ObservationIgnored private var token: String?
    @ObservationIgnored private var sentToken: String?

    private static let registeredKey = "JunePushRegistered"

    init(app: AppStore, system: any PushSystem = SystemPush(), environment: PushEnvironment = .current,
         defaults: UserDefaults = .standard) {
        resolveAPI = { [unowned app] in app.api }
        self.system = system; self.environment = environment; self.defaults = defaults
        canFetch = { [unowned app] in app.canFetchPrivateNotifications }
    }

    init(api: any JuneAPI, system: any PushSystem, environment: PushEnvironment = .development,
         defaults: UserDefaults = UserDefaults(suiteName: "NotificationsStore-\(UUID().uuidString)") ?? .standard) {
        resolveAPI = { api }
        self.system = system; self.environment = environment; self.defaults = defaults
    }

    /// For a connection that changes: `resolveAPI` answers with whichever client is in use now.
    init(resolveAPI: @escaping @MainActor () -> (any JuneAPI)?, system: any PushSystem,
         environment: PushEnvironment = .development,
         defaults: UserDefaults = UserDefaults(suiteName: "NotificationsStore-\(UUID().uuidString)") ?? .standard) {
        self.resolveAPI = resolveAPI
        self.system = system; self.environment = environment; self.defaults = defaults
    }

    /// A new connection: the server has nothing of ours yet, and what we hold came from the old one.
    func reset() {
        settings = nil; errorMessage = nil; sentToken = nil
        queue = nil; quietTask?.cancel(); quietTask = nil; epoch += 1
    }

    private func client() throws -> any JuneAPI {
        guard let api = resolveAPI() else { throw JuneAPIError.notConfigured }
        return api
    }

    private func fail(_ error: Error) {
        if error.isCancellation { return }
        errorMessage = error.userMessage
    }

    // MARK: Permission and token

    /// Reads iOS's answer and, once allowed, asks for a fresh token (it can change, so each launch does).
    /// If the person turned notifications off for June in iOS, the server hears that too.
    func refresh() async {
        permission = await system.permission()
        switch permission {
        case .allowed:
            system.registerForRemoteNotifications()
        case .denied:
            token = nil; sentToken = nil
            if defaults.bool(forKey: Self.registeredKey) {
                defaults.set(false, forKey: Self.registeredKey)
                try? await resolveAPI()?.unregisterPush()
            }
        case .notDetermined:
            break
        }
    }

    /// Shows the system question. Returns true when allowed.
    @discardableResult
    func requestPermission() async -> Bool {
        let granted = await system.requestPermission()
        await refresh()
        return granted
    }

    func openSystemSettings() { system.openSystemSettings() }

    /// The token arrived from iOS. Sends it to the server once per connection.
    func deviceToken(_ data: Data) async {
        let hex = PushRegistration.hex(data)
        token = hex
        await sendToken()
    }

    private func sendToken() async {
        guard let token, token != sentToken, let api = resolveAPI() else { return }
        let mine = epoch
        do {
            try await api.registerPush(PushRegistration(token: token, environment: environment, fetches: canFetch() ? true : nil))
            // Done for the connection that was asked. If another took over meanwhile, it still needs its own.
            guard epoch == mine else { return }
            sentToken = token
            defaults.set(true, forKey: Self.registeredKey)
        } catch {
            // Quiet: the next time June comes to the front asks iOS again and tries again.
        }
    }

    // MARK: Settings

    func load() async {
        isLoading = true
        defer { isLoading = false }
        let mine = epoch
        do {
            let loaded = try await client().notificationSettings()
            guard epoch == mine else { return }
            settings = loaded; errorMessage = nil
        } catch { if epoch == mine { fail(error) } }
    }

    /// "Private" on: a push carries no words, and this phone fetches them from your server. Off: the push has them.
    /// Turning it on is refused by nothing here; the screen warns when this phone can't fetch yet.
    func setPrivate(_ on: Bool) async {
        settings?.isPrivate = on
        await patch(NotificationSettingsPatch(isPrivate: on))
    }

    func setOn(_ on: Bool) async {
        settings?.on = on
        await patch(NotificationSettingsPatch(on: on))
    }

    /// Turns one kind on or off. Only that kind goes out, so a change made on another phone to a different one stays.
    func setKind(_ keyPath: WritableKeyPath<NotificationSettings.Kinds, Bool>, _ on: Bool) async {
        guard settings != nil, let name = NotificationSettings.Kinds.wireNames[keyPath] else { return }
        settings?.kinds[keyPath: keyPath] = on
        await patch(NotificationSettingsPatch(kinds: [name: on]))
    }

    func setQuietHours(_ on: Bool) async {
        quietTask?.cancel()
        if on {
            let quiet = settings?.quiet ?? .standard
            settings?.quiet = quiet
            await patch(NotificationSettingsPatch(quiet: .set(quiet)))
        } else {
            settings?.quiet = nil
            await patch(NotificationSettingsPatch(quiet: .clear))
        }
    }

    /// A time picker moved. The screen shows it at once; the server hears about it when the picker has been still for a moment.
    func setQuiet(from: String? = nil, to: String? = nil, delay: Duration = .milliseconds(600)) {
        guard var quiet = settings?.quiet else { return }
        if let from { quiet.from = from }
        if let to { quiet.to = to }
        settings?.quiet = quiet
        quietTask?.cancel()
        let mine = epoch
        quietTask = Task { [weak self] in
            try? await Task.sleep(for: delay)
            guard !Task.isCancelled, let self, self.epoch == mine else { return }
            await self.patch(NotificationSettingsPatch(quiet: .set(quiet)))
        }
    }

    /// Sends changes one after another, so two PATCHes are never in flight together. Only the last answer
    /// replaces the screen's state; if one fails, the server's state is loaded again. The client is the one in use
    /// when the change is made: if the connection changes before a queued change gets its turn, it is dropped.
    private func patch(_ change: NotificationSettingsPatch) async {
        guard let api = resolveAPI() else { errorMessage = JuneAPIError.notConfigured.localizedDescription; return }
        let mine = epoch
        sequence += 1
        let seq = sequence
        let previous = queue
        let task = Task { [weak self] in
            await previous?.value
            guard let self, self.epoch == mine else { return }
            do {
                let result = try await api.patchNotificationSettings(change)
                guard self.epoch == mine else { return }
                if self.sequence == seq { self.settings = result; self.errorMessage = nil }
            } catch {
                guard self.epoch == mine else { return }
                self.fail(error)
                if self.sequence == seq, let fresh = try? await api.notificationSettings(), self.epoch == mine { self.settings = fresh }
            }
        }
        queue = task
        await task.value
    }
}

/// `HH:MM` for the time pickers.
enum QuietTime {
    static func date(_ text: String, calendar: Calendar = .current) -> Date {
        let minutes = NotificationSettings.Quiet.minutes(text) ?? 0
        return calendar.date(bySettingHour: minutes / 60, minute: minutes % 60, second: 0, of: .now) ?? .now
    }

    static func text(_ date: Date, calendar: Calendar = .current) -> String {
        let parts = calendar.dateComponents([.hour, .minute], from: date)
        return NotificationSettings.Quiet.text(minutes: (parts.hour ?? 0) * 60 + (parts.minute ?? 0))
    }
}
