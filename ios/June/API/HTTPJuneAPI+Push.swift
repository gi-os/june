import Foundation

/// Notifications and What June did (contract 0.9).
extension HTTPJuneAPI {
    func registerPush(_ registration: PushRegistration) async throws {
        try await sendEmpty(makeRequest("PUT", "devices/push", body: registration))   // 204
    }

    func unregisterPush() async throws {
        try await sendEmpty(makeRequest("DELETE", "devices/push"))   // 204
    }

    func notificationSettings() async throws -> NotificationSettings {
        try await send(NotificationSettings.self, makeRequest("GET", "notifications"))
    }

    func patchNotificationSettings(_ patch: NotificationSettingsPatch) async throws -> NotificationSettings {
        try await send(NotificationSettings.self, makeRequest("PATCH", "notifications", body: patch))
    }

    func activity(before: String?, limit: Int) async throws -> ActivityPage {
        try await send(ActivityPage.self, makeRequest("GET", "activity", query: [
            .init(name: "before", value: before),
            .init(name: "limit", value: String(limit))]))
    }

    func undoActivity(id: String) async throws -> Activity {
        struct Empty: Codable, Sendable {}
        return try await send(Activity.self, makeRequest("POST", "activity/\(id)/undo", body: Empty()))
    }
}
