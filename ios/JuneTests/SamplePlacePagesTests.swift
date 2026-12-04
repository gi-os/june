import Foundation
import Testing
@testable import June

/// In sample mode Open on a place's card shows the place's page, and the pages it links to (issue 622).
struct SamplePlacePagesTests {
    @Test func everySamplePlaceHasASamplePage() async throws {
        let api = MockJuneAPI()
        let places = try await api.places()
        #expect(!places.isEmpty)
        for place in places {
            let page = try await api.wikiPage(id: place.pageId)
            #expect(page.title == place.name)
            #expect(!page.facts.isEmpty, "\(place.name) has no facts")
        }
    }

    @Test func everyLinkOnASamplePlacePageLeadsToASamplePage() async throws {
        let api = MockJuneAPI()
        for place in MockJuneAPI.samplePlaces {
            let page = try await api.wikiPage(id: place.pageId)
            for link in page.links {
                let target = try await api.wikiPage(id: link.id)
                #expect(target.title == link.title)
            }
        }
    }
}
