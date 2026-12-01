import SwiftUI
import Observation

/// The Today cards. While Today is visible, `start()` keeps them live through `/today/stream`;
/// when streaming isn't available the store falls back to loading `today()` once and again on demand.
@MainActor
@Observable
final class LiveCardsStore {
    private(set) var date = ""
    private(set) var greeting = ""
    private(set) var summary = ""
    private(set) var cards: [Card] = []
    private(set) var isLoading = false
    /// True while the stream is connected.
    private(set) var isLive = false
    /// Card ids with a server action in flight.
    private(set) var busy: Set<String> = []
    var errorMessage: String?

    @ObservationIgnored private unowned let app: AppStore
    @ObservationIgnored private var runner: Task<Void, Never>?
    init(app: AppStore) { self.app = app }

    func reset() { stop(); date = ""; greeting = ""; summary = ""; cards = []; busy = []; errorMessage = nil }

    private func client() throws -> any JuneAPI {
        guard let api = app.api else { throw JuneAPIError.notConfigured }
        return api
    }

    private func fail(_ error: Error) {
        if error is CancellationError { return }
        errorMessage = error.localizedDescription
    }

    /// One plain load of the cards.
    func load() async {
        isLoading = true
        defer { isLoading = false }
        do {
            let today = try await client().today()
            date = today.date; greeting = today.greeting; summary = today.summary; cards = today.cards
            errorMessage = nil
        } catch { fail(error) }
    }

    /// Call from Today's `onAppear`. Safe to call again.
    func start() {
        guard runner == nil else { return }
        runner = Task { [weak self] in await self?.run() }
    }

    /// Call from Today's `onDisappear`.
    func stop() {
        runner?.cancel()
        runner = nil
        isLive = false
    }

    private func run() async {
        await load()
        var failures = 0
        while !Task.isCancelled {
            guard let api = app.api else { return }
            do {
                for try await event in api.todayStream() {
                    isLive = true
                    failures = 0
                    apply(event)
                }
                isLive = false
            } catch {
                isLive = false
                if Task.isCancelled || error is CancellationError { return }
                // An older server has no stream: stay on the plain load.
                if case JuneAPIError.server(let status, _, _) = error, status == 404 || status == 405 { return }
                if let api = error as? JuneAPIError, api.isUnauthorized { return }
                failures += 1
                if failures > 5 { return }
            }
            try? await Task.sleep(for: .seconds(Double(min(failures + 1, 5)) * 2))
            if !isLive, failures > 0 { await load() }
        }
    }

    private func apply(_ event: TodayEvent) {
        switch event {
        case .card(let card):
            withAnimation(.easeInOut(duration: 0.35)) {
                if let i = cards.firstIndex(where: { $0.id == card.id }) { cards[i] = card } else { cards.insert(card, at: 0) }
            }
        case .remove(let id):
            withAnimation(.easeInOut(duration: 0.35)) { cards.removeAll { $0.id == id } }
        }
    }

    /// Runs a `server` action (a choice or a media control); the updated card replaces the old one.
    /// Other kinds go through `AppStore.perform(_:card:)`.
    func perform(_ action: Action, on card: Card) async {
        guard action.kind == .server, !busy.contains(card.id) else { return }
        busy.insert(card.id)
        defer { busy.remove(card.id) }
        do {
            let updated = try await client().cardAction(cardId: card.id, actionId: action.id)
            apply(.card(updated))
        } catch { fail(error) }
    }
}
