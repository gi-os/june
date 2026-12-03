import Foundation
import Testing
@testable import June

@MainActor
struct MacMenuTests {
    @Test func theTabsGoOnCommandOneToSixInTheOrderOfTheTabBar() {
        #expect(JuneMenu.goItems.map(\.title) == ["Today", "Days", "Chat", "Map", "Learned", "Desk"])
        #expect(JuneMenu.goItems.map(\.key) == ["1", "2", "3", "4", "5", "6"])
        #expect(JuneMenu.goItems.map(\.action) == JuneTab.allCases.map { .show($0) })
    }

    @Test func noTwoItemsShareAKey() {
        let keys = JuneMenu.goItems.map(\.key) + [JuneMenu.settingsItem.key]
        #expect(Set(keys).count == keys.count)
        #expect(JuneMenu.settingsItem.key == "," && JuneMenu.settingsItem.action == .settings)
    }

    @Test func aTabItemShowsThatTabAndClosesSettings() {
        let app = AppStore(defaults: UserDefaults(suiteName: "test.\(UUID().uuidString)")!)
        app.tab = .today
        app.showSettings = true
        JuneMenu.perform(.show(.chat), on: app)
        #expect(app.tab == .chat && !app.showSettings)
        // Desk is only on the spread: in a narrow window the menu doesn't take you to Today instead.
        app.isWide = false
        JuneMenu.perform(.show(.desk), on: app)
        #expect(app.tab == .chat)
        app.isWide = true
        JuneMenu.perform(.show(.desk), on: app)
        #expect(app.tab == .desk)
    }

    @Test func aTabItemClosesTheSheetsOnTheNarrowLayoutOnly() {
        let app = AppStore(defaults: UserDefaults(suiteName: "test.\(UUID().uuidString)")!)
        app.isWide = false
        app.openApps("app_budget")
        app.meetingRoute = "meet_1"
        JuneMenu.perform(.show(.chat), on: app)
        #expect(app.tab == .chat && app.appsRoute == nil && app.meetingRoute == nil)
        // On the spread the right page stays while you move between tabs.
        app.isWide = true
        app.openApps("app_budget")
        JuneMenu.perform(.show(.today), on: app)
        #expect(app.tab == .today && app.appsRoute != nil)
    }

    @Test func settingsOpensSettings() {
        let app = AppStore(defaults: UserDefaults(suiteName: "test.\(UUID().uuidString)")!)
        JuneMenu.perform(.settings, on: app)
        #expect(app.showSettings)
    }

    @Test func theWindowHasAMinimumJuneCanStillLayOutIn() {
        #expect(MacWindow.minimumSize.width >= 600 && MacWindow.minimumSize.height >= 480)
        MacWindow.configure()      // nothing to do off a Mac, and it must not crash
    }
}

struct MacBuildSettingsTests {
    @Test func theMacEntitlementsAskForWhatJuneUses() throws {
        // The file is read from the source tree, since a test host's bundle has no copy of it.
        let url = URL(fileURLWithPath: #filePath).deletingLastPathComponent().deletingLastPathComponent().appending(path: "June/June.mac.entitlements")
        let data = try Data(contentsOf: url)
        let plist = try #require(try PropertyListSerialization.propertyList(from: data, format: nil) as? [String: Any])
        for key in ["com.apple.security.app-sandbox", "com.apple.security.network.client", "com.apple.security.device.camera",
                    "com.apple.security.device.audio-input", "com.apple.security.personal-information.calendars"] {
            #expect(plist[key] as? Bool == true, "\(key) should be on")
        }
        // Nothing wider than the app needs: no file access, no network server.
        #expect(plist["com.apple.security.files.all"] == nil && plist["com.apple.security.network.server"] == nil)
    }
}
