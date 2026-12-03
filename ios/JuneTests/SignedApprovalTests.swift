import CryptoKit
import Foundation
import Testing
@testable import June

/// Signed approvals (contract 0.10): the exact bytes, the content check, the keys' encoding and which key signs.
/// Everything here is invented sample data, except the contract's own test vector.
struct SignedApprovalTests {

    // MARK: The contract's test vector

    /// The content: four lines, each ending in a newline.
    static let vectorContent = "Order from Café Rouge at https://shop.example\n1 Latte, 6.75 USD\nTotal 6.75 USD\nPickup 8:10\n"
    static let vectorDigest = "7ca58de368118c39cfcfa57ba7a5e354bf2e08c8f97b03b516e0f3767b1881aa"
    static let vectorBytes = #"{"amount":"6.75","currency":"USD","decision":"approve","digest":"7ca58de368118c39cfcfa57ba7a5e354bf2e08c8f97b03b516e0f3767b1881aa","expires_at":"2026-12-02T09:00:00-05:00","grant":"once","kind":"purchase","nonce":"jzocXnudL0Bho8Xn-bHT5Q","origin":"https://shop.example","proposal_id":"prop_7kq2","revision":2,"target":"Café Rouge","tier":"auth","v":1}"#
    static let vectorBytesHash = "58138f0ae2136cc6056a41e1702cfbdcf3a9b1b9798a18ad84614e94e1f7de63"
    static let vectorKey = "BE6nEVFL3V37KanAyyxPSokX1as8vijcMrcx5ox_gcPNUmUvY3tspDtGJBvJ4ntp4PbdM2-uzbe6tN7hp6Xy_e8"
    static let vectorSignature = "Rta6JMld2pqDivpFmuB7a_m35Nta4UbL00tsBdXUlUxdRlsHsmkuj00bcC-QCTpd9UWTEaVmUL0Kvg3ZPWNo_Q"

    /// The vector's proposal as a server sends it, decoded the way the app decodes every answer.
    static func vectorProposal(intentJSON: String? = nil, extra: String = "") throws -> Proposal {
        let intent = intentJSON ?? """
        {"v": 1, "proposal_id": "prop_7kq2", "revision": 2, "kind": "purchase", "tier": "auth",
         "target": "Café Rouge", "origin": "https://shop.example", "amount": "6.75", "currency": "USD",
         "digest": "\(vectorDigest)", "expires_at": "2026-12-02T09:00:00-05:00", "nonce": "jzocXnudL0Bho8Xn-bHT5Q"}
        """
        let json = """
        {"id": "prop_7kq2", "kind": "order", "title": "Order a latte", "summary": "From Café Rouge", "revision": 2,
         "cost": {"amount": "6.75", "currency": "USD"}, "can_undo": false, "expires_at": "2026-12-02T09:00:00-05:00",
                 "status": "waiting", "tier": "auth", "intent": \(intent)\(extra)}
        """
        return try JuneCoding.makeDecoder().decode(Proposal.self, from: Data(json.utf8))
    }

    @Test func testVectorSignedBytesByteForByte() throws {
        let p = try Self.vectorProposal()
        let intent = try #require(p.intent)
        #expect(intent.problems.isEmpty)
        let bytes = try ApprovalBytes.signedBytes(intent: intent)
        #expect(bytes == Data(Self.vectorBytes.utf8))
        #expect(bytes.count == 352)
        #expect(ApprovalBytes.digest(bytes) == Self.vectorBytesHash)
    }

    @Test func testVectorDigest() {
        #expect(ApprovalBytes.digest(Data(Self.vectorContent.utf8)) == Self.vectorDigest)
    }

    @Test func testVectorSignatureVerifies() throws {
        let bytes = Data(Self.vectorBytes.utf8)
        #expect(Self.vectorKey.count == 87)
        #expect(Self.vectorSignature.count == 86)
        #expect(ApprovalBytes.verify(signature: Self.vectorSignature, publicKey: Self.vectorKey, bytes: bytes))
        // Any byte changed, and it fails.
        var changed = bytes
        changed[changed.count - 2] = UInt8(ascii: "2")
        #expect(!ApprovalBytes.verify(signature: Self.vectorSignature, publicKey: Self.vectorKey, bytes: changed))
    }

    @Test func intentReadsWithAPlainDecoderToo() throws {
        let fields = """
        {"v":1,"proposal_id":"prop_7kq2","revision":2,"kind":"purchase","tier":"auth","target":"Café Rouge",
         "origin":"https://shop.example","amount":"6.75","currency":"USD","digest":"\(Self.vectorDigest)",
         "expires_at":"2026-12-02T09:00:00-05:00","nonce":"jzocXnudL0Bho8Xn-bHT5Q"}
        """
        let intent = try JSONDecoder().decode(Intent.self, from: Data(fields.utf8))
        #expect(try ApprovalBytes.signedBytes(intent: intent) == Data(Self.vectorBytes.utf8))
    }

    // MARK: Canonical JSON

    private func canonical(_ fields: [String: Intent.Value]) throws -> String {
        String(decoding: try ApprovalBytes.canonical(fields), as: UTF8.self)
    }

    @Test func keysSortByTheirBytes() throws {
        let text = try canonical(["ab": .number(1), "a_b": .number(2), "a": .number(3), "b1": .number(4), "b": .number(5)])
        // "_" (0x5F) sorts before "b" (0x62), and a key before any longer key it starts.
        #expect(text == #"{"a":3,"a_b":2,"ab":1,"b":5,"b1":4}"#)
    }

    @Test func refusesKeysThatArentLowercaseASCII() {
        #expect(throws: ApprovalBytes.Failure.badKey("Kind")) { try canonical(["Kind": .string("x")]) }
        #expect(throws: ApprovalBytes.Failure.self) { try canonical(["kïnd": .string("x")]) }
    }

    @Test func numbersArePlainDecimal() throws {
        #expect(try canonical(["n": .number(0)]) == #"{"n":0}"#)
        #expect(try canonical(["n": .number(10)]) == #"{"n":10}"#)
        #expect(try canonical(["n": .number(1_234_567_890_123)]) == #"{"n":1234567890123}"#)
        #expect(throws: ApprovalBytes.Failure.negativeNumber("n")) { try canonical(["n": .number(-1)]) }
    }

    @Test func onlyQuoteAndBackslashAreEscaped() throws {
        #expect(try canonical(["s": .string(#"say "hi" \ bye"#)]) == #"{"s":"say \"hi\" \\ bye"}"#)
        // No escaped slash, unlike JSONEncoder's default.
        #expect(try canonical(["s": .string("https://shop.example/a/b")]) == #"{"s":"https://shop.example/a/b"}"#)
        #expect(try canonical(["s": .string("del\u{7F}")]) == "{\"s\":\"del\u{7F}\"}")
    }

    @Test func refusesControlCharacters() {
        for c in ["\n", "\t", "\r", "\u{0}", "\u{1F}"] {
            #expect(throws: ApprovalBytes.Failure.controlCharacter("s")) { try canonical(["s": .string("a\(c)b")]) }
        }
    }

    @Test func nonASCIIStaysRawUTF8AndUnnormalized() throws {
        let bytes = try ApprovalBytes.canonical(["s": .string("Café ☕️ 日本 \u{2028}")])
        #expect(bytes == Data(#"{"s":""#.utf8) + Data("Café ☕️ 日本 \u{2028}".utf8) + Data(#""}"#.utf8))
        // "é" written as e and a combining accent keeps its own bytes: no normalization.
        let decomposed = try ApprovalBytes.canonical(["s": .string("Cafe\u{301}")])
        let composed = try ApprovalBytes.canonical(["s": .string("Caf\u{E9}")])
        #expect(decomposed != composed)
        #expect(Array(decomposed.suffix(5)) == [0x65, 0xCC, 0x81, 0x22, 0x7D])
        #expect(Array(composed.suffix(4)) == [0xC3, 0xA9, 0x22, 0x7D])
    }

    @Test func grantFieldsAreSignedInOrder() throws {
        let intent = try #require(try Self.vectorProposal().intent)
        let text = String(decoding: try ApprovalBytes.signedBytes(intent: intent, grant: .until,
                                                                  grantUntil: "2026-12-05T09:00:00-05:00", grantCap: "20.00"),
                          as: UTF8.self)
        #expect(text.contains(#","grant":"until","grant_cap":"20.00","grant_until":"2026-12-05T09:00:00-05:00","kind":"#))
    }

    // MARK: What the app won't sign

    @Test func refusesAnUnknownFieldOrVersion() throws {
        let unknown = try Self.vectorProposal(intentJSON: """
        {"v": 1, "proposal_id": "prop_7kq2", "revision": 2, "kind": "purchase", "tier": "auth", "target": "x",
         "digest": "\(Self.vectorDigest)", "expires_at": "2026-12-02T09:00:00-05:00", "nonce": "n", "card_limit": "5"}
        """)
        #expect(unknown.intent?.canSign == false)
        #expect(ProposalCheck.intentState(unknown) == .updateJune)
        #expect(throws: ApprovalBytes.Failure.self) { try ApprovalBytes.signedBytes(intent: unknown.intent!) }

        let v2 = try Self.vectorProposal(intentJSON: """
        {"v": 2, "proposal_id": "prop_7kq2", "revision": 2, "kind": "purchase", "tier": "auth", "target": "x",
         "digest": "\(Self.vectorDigest)", "expires_at": "2026-12-02T09:00:00-05:00", "nonce": "n"}
        """)
        #expect(ProposalCheck.intentState(v2) == .updateJune)
    }

    @Test func refusesValuesOfTheWrongShape() throws {
        for bad in [#""revision": true"#, #""revision": 2.5"#, #""revision": "2""#, #""revision": -2"#,
                    #""revision": null"#, #""revision": {"n": 2}"#, #""revision": [2]"#] {
            let p = try Self.vectorProposal(intentJSON: """
            {"v": 1, "proposal_id": "prop_7kq2", \(bad), "kind": "purchase", "tier": "auth", "target": "x",
             "digest": "\(Self.vectorDigest)", "expires_at": "2026-12-02T09:00:00-05:00", "nonce": "n"}
            """)
            #expect(p.intent?.canSign == false, "\(bad)")
        }
        let notAnObject = try Self.vectorProposal(intentJSON: #""signed""#)
        #expect(notAnObject.intent?.canSign == false)
        let noNonce = try Self.vectorProposal(intentJSON: """
        {"v": 1, "proposal_id": "prop_7kq2", "revision": 2, "kind": "purchase", "tier": "auth", "target": "x",
         "digest": "\(Self.vectorDigest)", "expires_at": "2026-12-02T09:00:00-05:00"}
        """)
        #expect(noNonce.intent?.problems == ["no nonce"])
    }

    @Test func anIntentForAnotherRevisionIsStale() throws {
        var p = try Self.vectorProposal()
        p.revision = 3
        #expect(ProposalCheck.intentState(p) == .stale)
        p.revision = 2
        p.id = "prop_other"
        #expect(ProposalCheck.intentState(p) == .stale)
    }

    @Test func readsEveryNewProposalField() throws {
        let p = try Self.vectorProposal(extra: """
        , "read_outside": true, "grant_options": ["once", "task", "someday"],
          "approved_by": {"device_id": "dev_1", "name": "iPhone", "signed_with": "auth", "at": "2026-12-02T08:10:00-05:00"}
        """)
        #expect(p.tier == .auth)
        #expect(p.readOutside == true)
        #expect(p.grantOptions == [.once, .task])
        #expect(p.approvedBy?.signedWith == "auth")
        // An older server: none of it, and the proposal reads as before.
        let old = try JuneCoding.makeDecoder().decode(Proposal.self, from: Data(#"{"id":"p","kind":"order","title":"t"}"#.utf8))
        #expect(old.intent == nil && old.tier == nil && ProposalCheck.intentState(old) == .none)
    }

    // MARK: The content check

    @Test func contentMatchingTheDigestIsShownInFull() throws {
        let intent = try #require(try Self.vectorProposal().intent)
        #expect(ProposalCheck.check(content: Data(Self.vectorContent.utf8), for: intent) == .matches(Self.vectorContent))
    }

    @Test func contentThatDiffersIsRefused() throws {
        let intent = try #require(try Self.vectorProposal().intent)
        let changed = Self.vectorContent.replacingOccurrences(of: "6.75", with: "7.75")
        #expect(ProposalCheck.check(content: Data(changed.utf8), for: intent) == .changed)
        // One extra byte at the end is enough.
        #expect(ProposalCheck.check(content: Data((Self.vectorContent + " ").utf8), for: intent) == .changed)
        // Bytes that aren't UTF-8 are never shown, even if the digest matched them.
        let notText = Data([0xFF, 0xFE, 0x41])
        var fields = intent.fields
        fields["digest"] = .string(ApprovalBytes.digest(notText))
        #expect(ProposalCheck.check(content: notText, for: Intent(fields: fields)) == .changed)
    }

    @Test func digestsAreLowercaseHex() {
        #expect(ApprovalBytes.isDigest(Self.vectorDigest))
        #expect(!ApprovalBytes.isDigest(Self.vectorDigest.uppercased()))
        #expect(!ApprovalBytes.isDigest(String(Self.vectorDigest.dropLast())))
    }

    // MARK: Which key signs

    private func proposal(tier: ApprovalTier?, intentTier: ApprovalTier?, cost: Money? = nil,
                          readOutside: Bool? = nil, kind: String = "booking") -> Proposal {
        var p = Proposal(id: "prop_t", kind: .other, title: "T", summary: "", revision: 1, cost: cost)
        p.tier = tier
        p.readOutside = readOutside
        if let intentTier {
            p.intent = Intent(fields: ["v": .number(1), "proposal_id": .string("prop_t"), "revision": .number(1),
                                       "kind": .string(kind), "tier": .string(intentTier.rawValue), "target": .string("x"),
                                       "digest": .string(Self.vectorDigest), "expires_at": .string("2026-12-02T09:00:00-05:00"),
                                       "nonce": .string("n")])
        }
        return p
    }

    @Test func tierChoice() {
        #expect(ProposalCheck.tier(for: proposal(tier: .auth, intentTier: .auth)) == .auth)
        #expect(ProposalCheck.tier(for: proposal(tier: .tap, intentTier: .tap)) == .tap)
        // Either one saying auth is enough.
        #expect(ProposalCheck.tier(for: proposal(tier: .auth, intentTier: .tap)) == .auth)
        #expect(ProposalCheck.tier(for: proposal(tier: .tap, intentTier: .auth)) == .auth)
        // The server sets the tier: a tap proposal with a cost is still tap.
        #expect(ProposalCheck.tier(for: proposal(tier: .tap, intentTier: .tap, cost: Money(amount: "1"))) == .tap)
        // An older server: Face ID before anything with a cost, as in 0.9.
        #expect(ProposalCheck.tier(for: proposal(tier: nil, intentTier: nil, cost: Money(amount: "1"))) == .auth)
        #expect(ProposalCheck.tier(for: proposal(tier: nil, intentTier: nil)) == .tap)
    }

    @Test func notificationsApproveOnlyPlainTapProposals() {
        #expect(proposal(tier: .tap, intentTier: .tap).approvableFromNotification)
        #expect(!proposal(tier: .tap, intentTier: .tap, readOutside: true).approvableFromNotification)
        #expect(!proposal(tier: .auth, intentTier: .auth).approvableFromNotification)
        #expect(!proposal(tier: nil, intentTier: nil, cost: Money(amount: "1")).approvableFromNotification)
        var unknown = proposal(tier: .tap, intentTier: .tap)
        unknown.intent = Intent(fields: unknown.intent!.fields.merging(["v": .number(9)]) { $1 })
        #expect(!unknown.approvableFromNotification)
        var decided = proposal(tier: .tap, intentTier: .tap)
        decided.status = .approved
        #expect(!decided.approvableFromNotification)
    }

    @Test func grantsOfferedUnderApprove() {
        var p = proposal(tier: .tap, intentTier: .tap)
        #expect(ProposalCheck.grantChoices(p) == [.once])
        p.grantOptions = [.until, .once, .task]
        #expect(ProposalCheck.grantChoices(p) == [.once, .task, .until])
        // Money needs a cap, which this app doesn't ask for yet: once only.
        var money = proposal(tier: .auth, intentTier: .auth, kind: "purchase")
        money.grantOptions = [.once, .task, .until]
        #expect(ProposalCheck.grantChoices(money) == [.once])
        // No intent, nothing to sign a grant into.
        var old = proposal(tier: nil, intentTier: nil)
        old.grantOptions = [.once, .task]
        #expect(ProposalCheck.grantChoices(old) == [.once])
    }

    @Test func grantTimesHaveANumericOffset() throws {
        let date = Date(timeIntervalSince1970: 1_796_220_000)   // 2026-12-02T14:00:00Z
        #expect(ProposalCheck.timeText(date, timeZone: TimeZone(identifier: "UTC")!) == "2026-12-02T14:00:00+00:00")
        #expect(ProposalCheck.timeText(date, timeZone: TimeZone(secondsFromGMT: -5 * 3600)!) == "2026-12-02T09:00:00-05:00")
    }

    // MARK: Requests

    @Test func signedApprovalBody() throws {
        let body = ProposalDecisionRequest(decision: .approve, revision: 2, signature: "sig", signedWith: .auth,
                                           grant: .until, grantUntil: "2026-12-05T09:00:00-05:00")
        let json = try JSONSerialization.jsonObject(with: JuneCoding.makeEncoder().encode(body)) as? [String: Any]
        #expect(json?["signed_with"] as? String == "auth")
        #expect(json?["grant_until"] as? String == "2026-12-05T09:00:00-05:00")
        #expect(json?["grant"] as? String == "until")
        // An older server's approval stays as it was: no new fields.
        let plain = try JSONSerialization.jsonObject(with: JuneCoding.makeEncoder().encode(
            ProposalDecisionRequest(decision: .approve, revision: 1))) as? [String: Any]
        #expect(Set(plain?.keys.map { $0 } ?? []) == ["decision", "revision"])
    }

    @Test func pairingSendsTheKeys() throws {
        let body = PairRequest(code: "123456", deviceName: "iPhone", keys: DeviceKeys(tap: "t", auth: "a"))
        let json = try JSONSerialization.jsonObject(with: JuneCoding.makeEncoder().encode(body)) as? [String: Any]
        #expect(json?["device_name"] as? String == "iPhone")
        #expect((json?["keys"] as? [String: String]) == ["tap": "t", "auth": "a"])
        let answer = try JuneCoding.makeDecoder().decode(PairResponse.self, from: Data(
            #"{"token":"tok","device_id":"dev_1","scope":"app","can_approve":false,"proposal_id":"prop_1"}"#.utf8))
        #expect(answer.canApprove == false && answer.proposalId == "prop_1" && answer.deviceId == "dev_1")
        #expect(AppStore.pairedNote(answer) != "Paired.")
        let older = try JuneCoding.makeDecoder().decode(PairResponse.self, from: Data(#"{"token":"tok"}"#.utf8))
        #expect(older.deviceId == nil && AppStore.pairedNote(older) == "Paired.")
    }

    // MARK: Errors

    @Test func errorsInPlainWords() {
        let m = { (code: String) in ProposalCheck.message(code: code, serverText: "", hasKeys: true) }
        #expect(m("conflict") == "This changed. Check it again.")
        #expect(m("expired") == "This expired.")
        #expect(m("paused")?.hasPrefix("June is paused") == true)
        #expect(m("bad_signature")?.contains("Pair it again") == true)
        #expect(m("signature_required")?.contains("Allow it on a device you already use") == true)
        #expect(ProposalCheck.message(code: "signature_required", serverText: "", hasKeys: false)?.contains("Pair") == true)
        #expect(ProposalCheck.message(code: "over_limit", serverText: "Over your daily limit", hasKeys: true) == "Over your daily limit")
        #expect(m("not_found") == nil)
        #expect(ProposalCheck.message(for: .cancelled) == "Cancelled. Nothing was approved.")
    }

    // MARK: Where keys are kept

    @Test func aServerIsNamedByItsAddressNormalizedOnce() {
        // Normalizing drops one trailing /v1 per pass: pairing (the address as typed) and approving (the connection's
        // already normalized address) must still name the same slot.
        let typed = "http://june-test.local/v1/v1"
        let active = HTTPJuneAPI.normalizedAddress(typed)
        #expect(PhoneKeyStore.Slot.server(address: typed) == .server(active))
        #expect(PhoneKeyStore.Slot.server(address: typed).account == "approvalKeys|http://june-test.local/v1")
        // A server named "sample" is a server, not sample data.
        #expect(PhoneKeyStore.Slot.server(address: "sample") != .sample)
        #expect(PhoneKeyStore.Slot.sample.account == nil)
    }

    // MARK: Encodings

    @Test func base64urlIsStrict() {
        let data = Data([0xFB, 0xFF, 0xBF, 0x00])
        #expect(ApprovalBytes.base64url(data) == "-_-_AA")
        #expect(ApprovalBytes.fromBase64url("-_-_AA") == data)
        #expect(ApprovalBytes.fromBase64url("-_-_AA==") == nil)   // no padding
        #expect(ApprovalBytes.fromBase64url("+/+/AA") == nil)     // not the url alphabet
        #expect(ApprovalBytes.fromBase64url("A") == nil)
    }
}

#if DEBUG && targetEnvironment(simulator)
/// The keys, with the simulator's test-only software keys (a phone uses the Secure Enclave; only a phone can prove that).
@Suite(.serialized)
struct PhoneKeyTests {
    @Test func makesTestKeysOnTheSimulator() throws {
        let keys = try PhoneKeys.make()
        #expect(keys.kind == .testOnlySoftware)
    }

    @Test func publicKeysAreUncompressedPointsInBase64url() throws {
        let keys = TestOnlySoftwareKeys.make()
        for text in [keys.publicKeys.tap, keys.publicKeys.auth] {
            #expect(text.count == 87)
            let point = try #require(ApprovalBytes.fromBase64url(text))
            #expect(point.count == 65 && point.first == 0x04)
            #expect(ApprovalBytes.fingerprint(point).count == 64)
            #expect((try? P256.Signing.PublicKey(x963Representation: point)) != nil)
        }
        #expect(keys.publicKeys.tap != keys.publicKeys.auth)
    }

    @Test func signsWithTheKeyTheTierNeeds() async throws {
        let keys = TestOnlySoftwareKeys.make()
        UserDefaults.standard.set(true, forKey: "JuneSkipDeviceAuth")
        defer { UserDefaults.standard.removeObject(forKey: "JuneSkipDeviceAuth") }
        let p = try SignedApprovalTests.vectorProposal()
        let intent = try #require(p.intent)
        let body = try await ApprovalSigner.approval(for: p, intent: intent, keys: keys, reason: "Approve")
        #expect(body.signedWith == .auth && body.grant == .once && body.revision == 2 && body.decision == .approve)
        let signature = try #require(body.signature)
        #expect(signature.count == 86)
        let bytes = try ApprovalBytes.signedBytes(intent: intent)
        #expect(ApprovalBytes.verify(signature: signature, publicKey: keys.publicKeys.auth, bytes: bytes))
        #expect(!ApprovalBytes.verify(signature: signature, publicKey: keys.publicKeys.tap, bytes: bytes))
    }

    /// Saved after pairing (the typed address) and found when approving (the connection's normalized address).
    @MainActor @Test func keysSavedAtPairingAreFoundWhenApproving() throws {
        let typed = "http://june-test.local/v1/v1"
        let record = PhoneKeyStore.Record(TestOnlySoftwareKeys.make(), sent: true, waiting: false)
        PhoneKeyStore.save(record, for: .server(address: typed))
        defer { PhoneKeyStore.remove(for: .server(address: typed)) }
        let found = try #require(PhoneKeyStore.record(for: .server(HTTPJuneAPI.normalizedAddress(typed))))
        #expect(found.tapPublic == record.tapPublic)
        #expect(PhoneKeyStore.record(for: .sample)?.tapPublic != record.tapPublic)
    }

    @Test func aCancelledDeviceCheckSignsNothing() async throws {
        let keys = TestOnlySoftwareKeys.make()
        UserDefaults.standard.set("cancel", forKey: "JuneDeviceCheck")
        defer { UserDefaults.standard.removeObject(forKey: "JuneDeviceCheck") }
        await #expect(throws: PhoneKeys.Failure.cancelled) {
            _ = try await keys.sign(Data("x".utf8), with: .auth, reason: "Approve")
        }
        // The tap key asks nothing.
        let raw = try await keys.sign(Data("x".utf8), with: .tap, reason: "Approve")
        #expect(raw.count == 64)
    }
}
#endif
