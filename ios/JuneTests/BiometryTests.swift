import LocalAuthentication
import Testing
@testable import June

/// One word for approving with the device's lock, taken from the system and never from the model (issue 654).
struct BiometryTests {
    @Test func eachKindOfBiometryHasItsOwnWord() {
        #expect(Biometry(.faceID, usable: true) == .faceID)
        #expect(Biometry(.touchID, usable: true) == .touchID)
        #expect(Biometry(.opticID, usable: true) == .opticID)
        #expect(Biometry(.none, usable: true) == .passcode)
        #expect(Biometry.faceID.name == "Face ID" && Biometry.touchID.name == "Touch ID")
        #expect(Biometry.opticID.name == "Optic ID" && Biometry.passcode.name == "your passcode")
    }

    @Test func aBiometryThatCannotBeUsedIsTheDevicesPasscode() {
        // None on the device, or none set up: the system asks for the passcode.
        for type in [LABiometryType.faceID, .touchID, .opticID, .none] {
            #expect(Biometry(type, usable: false) == .passcode)
        }
    }

    @Test func theSystemAnswersOnThisDevice() {
        #expect(Biometry.allCases.contains(Biometry.current))
    }

    // MARK: The lines

    private let unsignedDevice = Device(id: "dev_d", name: "Old phone", scope: "app", signs: false, canApprove: true)

    /// Every line that names how this device approves, for one of the words.
    private func lines(_ biometry: Biometry) -> [String] {
        [AutonomyText.signedOnlyTitle(biometry),
         AutonomyText.moreFooter(biometry),
         GateText.pauseFooter(paused: false, biometry: biometry),
         GateText.unsignedLine(1, biometry: biometry),
         GateText.unsignedLine(4, biometry: biometry),
         GateText.limitRows(Gate(paused: false, signedOnly: true), biometry: biometry).last?.label ?? "",
         DeviceText.warning(unsignedDevice, biometry: biometry) ?? "",
         ProposalCheck.message(code: "signature_required", serverText: "", hasKeys: false, biometry: biometry) ?? ""]
    }

    @Test func everyLineSaysTheDevicesWord() {
        for biometry in Biometry.allCases {
            for line in lines(biometry) { #expect(line.contains(biometry.name), "\"\(line)\" does not say \(biometry.name)") }
        }
    }

    @Test func noLineNamesAnotherWord() {
        for biometry in Biometry.allCases {
            for other in Biometry.allCases where other != biometry {
                for line in lines(biometry) { #expect(!line.contains(other.name), "\"\(line)\" says \(other.name)") }
            }
        }
    }

    @Test func theSwitchAndTheLinesAroundIt() {
        #expect(AutonomyText.signedOnlyTitle(.faceID) == "Approve only with Face ID")
        #expect(AutonomyText.signedOnlyTitle(.touchID) == "Approve only with Touch ID")
        #expect(AutonomyText.signedOnlyTitle(.passcode) == "Approve only with your passcode")
        #expect(AutonomyText.moreFooter(.touchID) == "Letting June do more asks for Touch ID. Making her ask more doesn't.")
        #expect(GateText.pauseFooter(paused: false, biometry: .touchID) == "Pausing stops June at once. Resuming asks for Touch ID.")
        #expect(GateText.pauseFooter(paused: true, biometry: .touchID).hasPrefix("June will not act until you resume"))
    }

    @Test func noLineTalksOfSignaturesOrSigning() {
        var all: [String] = []
        for biometry in Biometry.allCases { all += lines(biometry) }
        let codes = ["conflict", "expired", "paused", "bad_signature", "signature_required", "wrong_scope", "over_limit", "forbidden"]
        for biometry in Biometry.allCases {
            for code in codes {
                for hasKeys in [false, true] {
                    all.append(ProposalCheck.message(code: code, serverText: "", hasKeys: hasKeys, biometry: biometry) ?? "")
                }
            }
        }
        for failure in [PhoneKeys.Failure.cancelled, .noPasscode, .unavailable, .couldNotMake, .couldNotSign] {
            all.append(ProposalCheck.message(for: failure))
        }
        for line in all {
            for word in ["signature", "signing", "signed", " sign "] {
                #expect(!line.localizedCaseInsensitiveContains(word), "\"\(line)\" says \"\(word)\"")
            }
        }
    }
}

/// An approval for a settings change names the setting as its screen does (issue 654).
struct SettingNameTests {
    @Test func aSettingIsNamedAsItsScreenIs() {
        #expect(IntentWords.target("policy.change", "autonomy") == "What June may do on her own")
        #expect(IntentWords.target("policy.change", "gate") == "Safety")
    }

    @Test func aKeyThatIsNotKnownIsShownAsItCame() {
        #expect(IntentWords.target("policy.change", "app_example") == "app_example")
    }

    @Test func onlyAPolicyChangeIsRenamed() {
        #expect(IntentWords.target("mail.send", "autonomy") == "autonomy")
        #expect(IntentWords.target("purchase", "gate") == "gate")
    }
}
