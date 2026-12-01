import Foundation
import Observation

@MainActor
@Observable
final class MeetingsStore {
    private(set) var meetings: [Meeting] = []
    /// Meetings opened one by one, newest read of each.
    private(set) var details: [String: Meeting] = [:]
    private(set) var isLoading = false
    private(set) var uploading: Set<String> = []
    var errorMessage: String?

    @ObservationIgnored private unowned let app: AppStore
    init(app: AppStore) { self.app = app }

    func reset() { meetings = []; details = [:]; uploading = []; errorMessage = nil }

    private func client() throws -> any JuneAPI {
        guard let api = app.api else { throw JuneAPIError.notConfigured }
        return api
    }

    private func fail(_ error: Error) {
        if error is CancellationError { return }
        errorMessage = error.localizedDescription
    }

    /// `date` is `YYYY-MM-DD`; nil asks for the server's default day.
    func load(date: String? = nil) async {
        isLoading = true
        defer { isLoading = false }
        do {
            meetings = try await client().meetings(date: date).sorted { $0.startsAt < $1.startsAt }
            errorMessage = nil
        } catch { fail(error) }
    }

    @discardableResult
    func load(meeting id: String) async -> Meeting? {
        do {
            let m = try await client().meeting(id: id)
            details[id] = m
            if let i = meetings.firstIndex(where: { $0.id == id }) { meetings[i] = m }
            return m
        } catch { fail(error); return nil }
    }

    /// Sends the finished recording (an AAC `.m4a` file). Notes arrive later on the meeting, so
    /// call `load(meeting:)` again while its `recording` is `processing`.
    func uploadRecording(meeting id: String, fileURL: URL) async -> Bool {
        uploading.insert(id)
        defer { uploading.remove(id) }
        do {
            try await client().uploadRecording(meetingId: id, fileURL: fileURL)
            await load(meeting: id)
            return true
        } catch { fail(error); return false }
    }
}
