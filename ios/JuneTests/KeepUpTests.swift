import Foundation
import Testing
@testable import June

@MainActor
struct SetupPresentationTests {
    @Test func firstSourceDoesNotEndFirstRunSetup() {
        let suite = "SetupPresentationTests"
        let defaults = UserDefaults(suiteName: suite)!
        defer { defaults.removePersistentDomain(forName: suite) }
        defaults.set(false, forKey: "useSampleData")
        let app = AppStore(defaults: defaults)

        app.setup = Setup(stage: .done, sources: [], phases: [], progress: nil)
        #expect(!app.needsSetup)

        app.setup?.stage = .connect
        #expect(app.needsSetup)
        for stage in [Setup.Stage.reading, .review, .done] {
            app.setup?.stage = stage
            #expect(app.needsSetup)
        }
    }
}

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

/// Photos whose spot wasn't looked up keep their history stretch for another try.
@MainActor
struct LookedUpTests {

    private func photo(_ lat: Double, _ lon: Double) -> IngestItem {
        IngestItem(id: "p\(lat)", kind: .photo, at: .now, deleted: nil, title: nil, text: nil, place: nil, people: nil,
                   imageId: nil, data: ["lat": .number(lat), "lon": .number(lon)])
    }

    @Test func onlyWhenEverySpotWasLookedUp() {
        let defaults = UserDefaults(suiteName: "LookedUpTests")!
        defaults.set(["40.712,-74.006": "Corner Cafe, Brooklyn", "1.000,1.000": ""], forKey: "JunePlaceNames")
        let names = PlaceNames(defaults: defaults)
        #expect(names.allLookedUp([photo(40.712, -74.006), photo(1, 1)]))
        #expect(!names.allLookedUp([photo(40.712, -74.006), photo(2, 2)]))
    }
}

/// A spot that can't be looked up is given up on after a few tries, so it never holds history back.
@MainActor
struct GiveUpTests {
    @Test func threeFailuresAndItCountsAsLookedUp() {
        let defaults = UserDefaults(suiteName: "GiveUpTests")!
        defaults.removePersistentDomain(forName: "GiveUpTests")
        let names = PlaceNames(defaults: defaults)
        let item = IngestItem(id: "p", kind: .photo, at: .now, deleted: nil, title: nil, text: nil, place: nil, people: nil,
                              imageId: nil, data: ["lat": .number(5), "lon": .number(5)])
        names.recordFailureForTests(lat: 5, lon: 5)
        names.recordFailureForTests(lat: 5, lon: 5)
        #expect(!names.allLookedUp([item]))
        names.recordFailureForTests(lat: 5, lon: 5)
        #expect(names.allLookedUp([item]))
        #expect(names.known(lat: 5, lon: 5) == nil)
    }
}
