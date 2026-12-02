import Foundation
import Testing
@testable import June

struct MeetingServicesTests {
    private let decoder = JuneCoding.makeDecoder()

    @Test @MainActor func onlyLinksToHTTPSMeetingServices() {
        let secure = "https://example.com/meeting"
        #expect(MeetingView.serviceLink(secure)?.absoluteString == secure)
        #expect(MeetingView.serviceLink("http://example.com/meeting") == nil)
        #expect(MeetingView.serviceLink("https:///meeting") == nil)
        #expect(MeetingView.serviceLink(nil) == nil)
    }

    private func meeting(_ extra: String = "") throws -> Meeting {
        try decoder.decode(Meeting.self, from: Data("""
            {"id":"mtg_test","title":"Check-in",
             "starts_at":"2026-12-03T08:00:00Z","ends_at":"2026-12-03T08:30:00Z"\(extra)}
            """.utf8))
    }

    @Test func readsMeetingServiceAndOwedItems() throws {
        let value = try meeting("""
            ,"space":"work","service":{"source_id":"svc_notes","name":"Notes","url":"https://example.com/meeting"},
            "notes":{"decisions":["Start a pilot"],"owed":[{"text":"Send the quote","due":"2026-12-04","to":"Robin"}]}
            """)
        #expect(value.space == "work")
        #expect(value.service?.sourceId == "svc_notes")
        #expect(value.service?.name == "Notes")
        #expect(value.service?.url == "https://example.com/meeting")
        #expect(value.notes?.owed == [.init(text: "Send the quote", due: "2026-12-04", to: "Robin")])
        #expect(value.notes?.decisions == ["Start a pilot"])
    }

    @Test func newFieldsAreOptional() throws {
        let value = try meeting(#","notes":{"summary":"Old notes"}"#)
        #expect(value.space == nil)
        #expect(value.service == nil)
        #expect(value.notes?.owed == nil)
        #expect(try decoder.decode(Privacy.self, from: Data("{}".utf8)).spaces == nil)
    }

    @Test func malformedOptionalFieldsDoNotDropTheSourceOrMeeting() throws {
        let source = try decoder.decode(Source.self, from: Data("""
            {"id":"svc_notes","name":"Notes","where":"server","status":"on","kind":"meetings","space":42}
            """.utf8))
        #expect(source.kind == "meetings")
        #expect(source.space == nil)

        let value = try meeting("""
            ,"space":{},"service":{"source_id":"svc_notes","name":"Notes","url":false},
            "notes":{"owed":[{"text":"Send the quote","due":42},{"text":"Share the schedule"}]}
            """)
        #expect(value.space == nil)
        #expect(value.service?.name == "Notes")
        #expect(value.service?.url == nil)
        #expect(value.notes?.owed == [.init(text: "Send the quote"), .init(text: "Share the schedule")])
        let badContainers = try meeting(#","service":false,"notes":{"owed":false,"decisions":["Start a pilot"]}"#)
        #expect(badContainers.service == nil)
        #expect(badContainers.notes?.owed == nil)
        #expect(badContainers.notes?.decisions == ["Start a pilot"])
    }

    @Test func workPrivacyHasIndependentDefaultsAndPartialPatches() throws {
        let privacy = try decoder.decode(Privacy.self, from: Data("""
            {"cloud":"allowed","spaces":[
              {"id":"work","label":"Work","cloud":"future_value","keep_action_items":null,"sources":["svc_notes"]}
            ]}
            """.utf8))
        #expect(privacy.cloud == .allowed)
        #expect(privacy.spaces == [.init(id: "work", label: "Work", cloud: .never, keepActionItems: false, sources: ["svc_notes"])])
        let patch = PrivacyPatch(spaces: [.init(id: "work", keepActionItems: false)])
        let data = try JuneCoding.makeEncoder().encode(patch)
        let json = try #require(JSONSerialization.jsonObject(with: data) as? NSDictionary)
        #expect(json == ["spaces": [["id": "work", "keep_action_items": false]]] as NSDictionary)
    }
}
