import Foundation
import Testing
@testable import June

/// What App Store Connect and App Review read out of the built app: the Info.plist and the privacy manifest.
struct ReleaseSettingsTests {

    private func info(_ key: String) -> Any? { Bundle.main.object(forInfoDictionaryKey: key) }

    @Test func versionAndBuildAreFilledIn() throws {
        for key in ["CFBundleShortVersionString", "CFBundleVersion"] {
            let value = try #require(info(key) as? String)
            #expect(!value.isEmpty && !value.contains("$("), "\(key) is \(value)")
        }
    }

    /// The app uses only the system's HTTPS and the Keychain, so it is exempt from export rules and App Store
    /// Connect doesn't ask about it. Add real cryptography and this has to change.
    @Test func exportComplianceIsAnswered() {
        #expect(info("ITSAppUsesNonExemptEncryption") as? Bool == false)
    }

    /// Every permission the app can ask for has a reason, written for the person.
    @Test func everyPermissionHasAReason() {
        let keys = ["NSCameraUsageDescription", "NSMicrophoneUsageDescription", "NSSpeechRecognitionUsageDescription",
                    "NSCalendarsFullAccessUsageDescription", "NSRemindersFullAccessUsageDescription",
                    "NSContactsUsageDescription", "NSPhotoLibraryUsageDescription",
                    "NSLocationWhenInUseUsageDescription", "NSLocalNetworkUsageDescription", "NSFaceIDUsageDescription"]
        for key in keys {
            let text = info(key) as? String ?? ""
            #expect(text.count > 20 && text.hasPrefix("June"), "\(key): \(text)")
        }
    }

    @Test func privacyManifestSaysNoTrackingAndNoCollection() throws {
        let url = try #require(Bundle.main.url(forResource: "PrivacyInfo", withExtension: "xcprivacy"))
        let manifest = try #require(NSDictionary(contentsOf: url) as? [String: Any])
        #expect(manifest["NSPrivacyTracking"] as? Bool == false)
        #expect((manifest["NSPrivacyTrackingDomains"] as? [Any])?.isEmpty == true)
        #expect((manifest["NSPrivacyCollectedDataTypes"] as? [Any])?.isEmpty == true)
    }

    /// The required-reason APIs the code uses: UserDefaults (settings) and the system uptime (call timing).
    @Test func privacyManifestNamesTheAPIsTheCodeUses() throws {
        let url = try #require(Bundle.main.url(forResource: "PrivacyInfo", withExtension: "xcprivacy"))
        let manifest = try #require(NSDictionary(contentsOf: url) as? [String: Any])
        let apis = try #require(manifest["NSPrivacyAccessedAPITypes"] as? [[String: Any]])
        var reasons: [String: [String]] = [:]
        for api in apis {
            if let type = api["NSPrivacyAccessedAPIType"] as? String {
                reasons[type] = api["NSPrivacyAccessedAPITypeReasons"] as? [String]
            }
        }
        #expect(reasons["NSPrivacyAccessedAPICategoryUserDefaults"] == ["CA92.1"])
        #expect(reasons["NSPrivacyAccessedAPICategorySystemBootTime"] == ["35F9.1"])
        #expect(reasons.count == 2)
    }

    @Test func linksPointAtTheDocsFolder() {
        for url in [AppLinks.setupGuide, AppLinks.privacyPolicy, AppLinks.support] {
            #expect(url.scheme == "https" && url.path.hasSuffix(".md") && url.path.contains("/docs/"))
        }
    }
}
