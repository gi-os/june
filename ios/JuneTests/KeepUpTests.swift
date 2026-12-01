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

/// Place names: how a spot is keyed and how a name is put together.
@MainActor
struct PlaceNameTests {

    @Test func spotsAreAboutAHundredMetres() {
        #expect(PlaceNames.cell(lat: 40.71234, lon: -74.00612) == "40.712,-74.006")
    }

    @Test func aNameWithItsCity() {
        #expect(PlaceNames.compose(name: "Corner Cafe", city: "Brooklyn") == "Corner Cafe, Brooklyn")
        #expect(PlaceNames.compose(name: "Brooklyn", city: "Brooklyn") == "Brooklyn")
        #expect(PlaceNames.compose(name: nil, city: "Brooklyn") == "Brooklyn")
        #expect(PlaceNames.compose(name: " ", city: nil) == nil)
    }

    @Test func knownNamesAreUsedWithoutLookingUp() async {
        let defaults = UserDefaults(suiteName: "PlaceNameTests")!
        defaults.set(["40.712,-74.006": "Corner Cafe, Brooklyn", "1.000,1.000": ""], forKey: "JunePlaceNames")
        let names = PlaceNames(defaults: defaults)
        #expect(names.known(lat: 40.712, lon: -74.006) == "Corner Cafe, Brooklyn")
        #expect(names.known(lat: 1, lon: 1) == nil)   // looked up before: no name
    }

    @Test func historyGoesBackThreeYearsInNinetyDaySteps() {
        #expect(PhoneReaders.historyYears == 3 && PhoneReaders.historyStepDays == 90)
        #expect(PhoneReaders.hasHistory(.calendar) && PhoneReaders.hasHistory(.photos))
        #expect(!PhoneReaders.hasHistory(.contacts) && !PhoneReaders.hasHistory(.location))
    }
}
