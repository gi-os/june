import SwiftUI

/// The Mac's menu bar (and the keyboard on an iPad): go to a tab with ⌘1 to ⌘6, and Settings with ⌘,. The choices are data,
/// away from the menu, so they can be tested.
enum JuneMenu {
    enum Action: Equatable {
        case show(JuneTab)
        case settings
    }

    struct Item: Identifiable, Equatable {
        var title: String
        var key: Character
        var action: Action
        var id: String { title }
    }

    /// Today, Days, Chat, Map, Learned and Desk on ⌘1 to ⌘6, in the order of the tab bar.
    static let goItems: [Item] = JuneTab.allCases.enumerated().map { index, tab in
        Item(title: tab.title, key: Character(String(index + 1)), action: .show(tab))
    }

    static let settingsItem = Item(title: "Settings…", key: ",", action: .settings)

    @MainActor static func perform(_ action: Action, on store: AppStore) {
        switch action {
        case .show(let tab):
            // A tab's page is what the person asked for: whatever sheet was open goes.
            store.showTabFromMenu(tab)
        case .settings:
            store.showSettings = true
        }
    }
}

struct JuneCommands: Commands {
    let store: AppStore

    var body: some Commands {
        CommandGroup(replacing: .appSettings) {
            Button(JuneMenu.settingsItem.title) { JuneMenu.perform(JuneMenu.settingsItem.action, on: store) }
                .keyboardShortcut(KeyEquivalent(JuneMenu.settingsItem.key), modifiers: .command)
        }
        CommandMenu("Go") {
            ForEach(JuneMenu.goItems) { item in
                Button(item.title) { JuneMenu.perform(item.action, on: store) }
                    .keyboardShortcut(KeyEquivalent(item.key), modifiers: .command)
                    // Desk is a page of the spread: a narrow window has no Desk to go to.
                    .disabled(item.action == .show(.desk) && !store.isWide)
            }
        }
    }
}

/// How the window looks on a Mac: a size June can still lay out in, and no smaller.
enum MacWindow {
    static let minimumSize = CGSize(width: 720, height: 560)

    @MainActor static func configure() {
        #if targetEnvironment(macCatalyst)
        for scene in UIApplication.shared.connectedScenes {
            (scene as? UIWindowScene)?.sizeRestrictions?.minimumSize = minimumSize
        }
        #endif
    }
}
