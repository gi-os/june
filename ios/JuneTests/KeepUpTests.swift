import Foundation
import Testing
@testable import June

/// Keeping up: resending the phone's sources when the app comes to the front.
@MainActor
struct KeepUpTests {

    @Test func sampleDataNeverSendsAnything() async {
        let app = AppStore()
        app.useSampleData = true
        let setup = SetupStore(app: app)
        await setup.keepUp()
        #expect(setup.setup == nil)   // didn't even ask the server
    }

    @Test func healthIsNeverRead() {
        #expect(PhoneReaders.hasAccess(.health) == false)
    }

    @Test func keepUpWaitsAnHour() {
        #expect(SetupStore.keepUpEvery == 3600)
    }
}
