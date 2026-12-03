import Foundation
import Testing
@testable import June

/// The icons you can pick in Settings: the list in code, the icons built into the app, and changing between them.
@MainActor
struct AppIconTests {

    /// Stands in for `UIApplication`: remembers the icon, or refuses to change it.
    private final class FakeApp: AppIconSwitching {
        var supportsAlternateIcons = true
        var alternateIconName: String?
        var refuses = false
        struct Refused: Error {}

        init(iconName: String? = nil) { alternateIconName = iconName }

        func setAlternateIconName(_ alternateIconName: String?) async throws {
            if refuses { throw Refused() }
            self.alternateIconName = alternateIconName
        }
    }

    /// `project.yml` and the icon files have to offer exactly the icons the picker shows. A name that is in one
    /// place only would make iOS refuse the change, or leave an icon nobody can pick.
    @Test func theAppCarriesEveryIconThePickerOffers() throws {
        let icons = try #require(Bundle.main.object(forInfoDictionaryKey: "CFBundleIcons") as? [String: Any])
        let alternates = try #require(icons["CFBundleAlternateIcons"] as? [String: Any])
        #expect(Set(alternates.keys) == Set(AppIconChoice.allCases.compactMap(\.iconName)))
        let primary = try #require(icons["CFBundlePrimaryIcon"] as? [String: Any])
        #expect(primary["CFBundleIconName"] as? String == "AppIcon")
    }

    @Test func everyColorHasItsOwnIconAndPebble() {
        #expect(AppIconChoice.clay.iconName == nil)
        let names = AppIconChoice.allCases.compactMap(\.iconName)
        #expect(names.count == AppIconChoice.allCases.count - 1 && Set(names).count == names.count)
        for choice in AppIconChoice.allCases {
            #expect(AppIconChoice(iconName: choice.iconName) == choice)
            #expect(choice.pebble.rawValue == choice.rawValue)
        }
    }

    /// An icon from a build that had more of them must not leave the picker with nothing selected.
    @Test func anUnknownIconReadsAsClay() {
        #expect(AppIconChoice(iconName: "AppIconGone") == .clay)
        #expect(AppIconModel(app: FakeApp(iconName: "AppIconGone")).current == .clay)
    }

    @Test func itStartsOnTheIconTheHomeScreenShows() {
        #expect(AppIconModel(app: FakeApp()).current == .clay)
        #expect(AppIconModel(app: FakeApp(iconName: "AppIconLilac")).current == .lilac)
    }

    @Test func pickingAColorChangesTheIcon() async {
        let app = FakeApp()
        let model = AppIconModel(app: app)
        await model.select(.ochre)
        #expect(app.alternateIconName == "AppIconOchre")
        #expect(model.current == .ochre && !model.failed && !model.isChanging)

        await model.select(.clay)
        #expect(app.alternateIconName == nil)
        #expect(model.current == .clay)
    }

    @Test func aRefusedChangeKeepsTheIconAndSaysSo() async {
        let app = FakeApp(iconName: "AppIconSage")
        app.refuses = true
        let model = AppIconModel(app: app)
        await model.select(.mist)
        #expect(model.current == .sage)
        #expect(model.failed)
        #expect(app.alternateIconName == "AppIconSage")
    }

    @Test func aPhoneThatCannotChangeIconsGetsNoPicker() {
        let app = FakeApp()
        app.supportsAlternateIcons = false
        #expect(!AppIconModel(app: app).canChange)
    }
}
