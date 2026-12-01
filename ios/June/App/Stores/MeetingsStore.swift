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
    /// The day `meetings` belongs to (nil is the server's default day).
    @ObservationIgnored private var loadedDate: String?
    init(app: AppStore) { self.app = app }

    func reset() { meetings = []; loadedDate = nil; details = [:]; uploading = []; errorMessage = nil }

    private func client() throws -> any JuneAPI {
        guard let api = app.api else { throw JuneAPIError.notConfigured }
        return api
    }

    private func fail(_ error: Error) {
        if error.isCancellation { return }
        errorMessage = error.localizedDescription
    }

    /// `date` is `YYYY-MM-DD`; nil asks for the server's default day.
    func load(date: String? = nil) async {
        isLoading = true
        defer { isLoading = false }
        // Another day: don't show the last one's meetings while this one loads (or if it fails).
        if date != loadedDate { meetings = [] }
        loadedDate = date
        do {
            meetings = try await client().meetings(date: date).sorted { $0.startsAt < $1.startsAt }
            errorMessage = nil
        } catch {
            if !error.isCancellation { meetings = [] }
            fail(error)
        }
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
            // The server has it now; the temporary file isn't needed any more.
            try? FileManager.default.removeItem(at: fileURL)
            await load(meeting: id)
            return true
        } catch { fail(error); return false }
    }
}
