import SwiftUI

@main
struct JuneApp: App {
    @State private var store = AppStore()

    var body: some Scene {
        WindowGroup {
            RootView()
                .environment(store)
                .task { await store.loadAll() }
        }
    }
}
