import Foundation
import Testing
@testable import June

struct WritingStyleTests {
    private func decode<T: Decodable>(_ type: T.Type, _ json: String) throws -> T {
        try JuneCoding.makeDecoder().decode(type, from: Data(json.utf8))
    }

    @MainActor @Test func autosavedRecipientsRefreshTheCachedDraftStyleNote() async throws {
        let suite = "DraftStyleNoteTests"
        let defaults = UserDefaults(suiteName: suite)!
        defer { defaults.removePersistentDomain(forName: suite) }
        defaults.set(true, forKey: "useSampleData")
        let app = AppStore(defaults: defaults, sampleAPI: MockJuneAPI(draftState: MockState()))
        let actions = ActionsStore(app: app)
        let draft = try #require(await actions.loadDraft("draft_1"))
        let note = try #require(draft.styleNote)

        let saved = try #require(await actions.updateDraft(draft.id, text: draft.text, subject: draft.subject,
                                                          to: ["team@example.com"]))
        #expect(saved.styleNote == nil)
        #expect(actions.drafts[draft.id] == saved)

        let restored = try #require(await actions.updateDraft(draft.id, text: draft.text, subject: draft.subject, to: draft.to))
        #expect(restored.styleNote == note)
        #expect(actions.drafts[draft.id] == restored)
    }

    @MainActor @Test func refreshingNightsReplacesMissingAndStaleDraftScores() async throws {
        let suite = "WritingStyleTests"
        let defaults = UserDefaults(suiteName: suite)!
        defer { defaults.removePersistentDomain(forName: suite) }
        defaults.set(true, forKey: "useSampleData")
        let app = AppStore(defaults: defaults)

        await app.refreshNights()
        let index = try #require(app.nights.lastIndex(where: { $0.draftEditScore != nil }))
        app.nights[index].draftEditScore = DraftEditScore(percent: 81, drafts: 1)

        await app.refreshNights()
        #expect(app.nights.last(where: { $0.draftEditScore != nil })?.draftEditScore == DraftEditScore(percent: 12, drafts: 3))
    }

    @Test func decodesOptionalNightScoreAndDraftNote() throws {
        let night = try decode(Night.self, """
        {"date":"2026-11-29","pebble":"clay","note":"Learned","changes":[],"draft_edit_score":{"percent":0,"drafts":1}}
        """)
        #expect(night.draftEditScore?.summary == "You changed about 0% of each draft · 1 draft approved")
        let oldNight = try decode(Night.self, """
        {"date":"2026-11-29","pebble":"clay","note":"Learned","changes":[]}
        """)
        #expect(oldNight.draftEditScore == nil)

        let draft = try decode(Draft.self, """
        {"id":"d1","kind":"note","text":"See you at two.","updated_at":"2026-11-29T10:00:00Z","style_note":"Short and direct."}
        """)
        #expect(draft.styleNote == "Short and direct.")
        let oldDraft = try decode(Draft.self, """
        {"id":"d1","kind":"note","text":"See you at two.","updated_at":"2026-11-29T10:00:00Z"}
        """)
        #expect(oldDraft.styleNote == nil)
    }

    @Test func decodesStyleItemsAndChoices() throws {
        let items = try decode([StyleItem].self, """
        [{"id":"s1","text":"Lead with the point","scope":"general","status":"learned"},
         {"id":"s2","text":"Use a greeting","scope":"person","label":"Avery","status":"fixed"},
         {"id":"s3","text":"Use bullet points","scope":"place","label":"Workshop","status":"hidden"}]
        """)
        #expect(items.map(\.scope) == [.general, .person, .place])
        #expect(items.map(\.status) == [.learned, .fixed, .hidden])
        #expect(items.map(\.label) == [nil, "Avery", "Workshop"])
        let check = try decode(StyleCheck.self, """
        {"id":"c1","choices":[{"id":"a","text":"See you at two."},{"id":"b","text":"Looking forward to seeing you at two!"}]}
        """)
        #expect(check.choices.map(\.id) == ["a", "b"])
    }

    @Test func sampleDecisionsChangeTheStoredStyle() throws {
        let state = MockState()
        let item = try #require(state.currentStyleItems().first)
        let hidden = try state.updateStyleItem(item.id, .init(decision: .hide))
        #expect(hidden?.status == .hidden)
        #expect(hidden?.text == item.text)
        #expect(throws: JuneAPIError.self) {
            try state.updateStyleItem(item.id, .init(decision: .fix, text: "  "))
        }
        let fixed = try state.updateStyleItem(item.id, .init(decision: .fix, text: " Start with the answer. "))
        #expect(fixed?.status == .fixed)
        #expect(fixed?.text == "Start with the answer.")
        #expect(state.currentStyleItems().first == fixed)
    }

    @Test func sampleStyleCheckDisappearsOnlyAfterAValidAnswer() throws {
        let state = MockState()
        let check = try #require(state.currentStyleCheck())
        #expect(check.choices.count == 2)
        #expect(!state.answerStyleCheck(check.id, "unknown"))
        #expect(state.currentStyleCheck() == check)
        #expect(state.answerStyleCheck(check.id, check.choices[0].id))
        #expect(state.currentStyleCheck() == nil)
    }
}
