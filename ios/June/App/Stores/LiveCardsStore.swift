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
    /// True once this store has its own cards (from a load or the stream), so an empty list is real.
    private(set) var hasLoaded = false
    private(set) var isLoading = false
    /// True while the stream is connected.
    private(set) var isLive = false
    /// Card ids with a server action in flight.
    private(set) var busy: Set<String> = []
    var errorMessage: String?

    @ObservationIgnored private unowned let app: AppStore
    @ObservationIgnored private var runner: Task<Void, Never>?
    /// Identifies the current run, so a run that ends on its own clears only itself.
    @ObservationIgnored private var runID = UUID()
    /// True while Today is on screen, so a new connection can pick the stream back up.
    @ObservationIgnored private var wanted = false
    /// Where `proposal` events go (the actions store holds proposals).
    @ObservationIgnored var onProposal: (@MainActor (Proposal) -> Void)?
    /// Runs after a server action went through, for what it may have queued on the phone (Done on a reminder).
    @ObservationIgnored var afterServerAction: (@MainActor () async -> Void)?
    /// For one stream connection: when the cards it sent first (the current state) stop arriving.
    @ObservationIgnored private var burstEnds = Date.distantPast
    @ObservationIgnored private var burstStarted = false
    init(app: AppStore) { self.app = app }

    /// A new connection: drop what we hold, and reconnect if Today is showing.
    func reset() {
        let keep = wanted
        stop()
        date = ""; greeting = ""; summary = ""; cards = []; hasLoaded = false; busy = []; errorMessage = nil
        if keep { start() }
    }

    private func client() throws -> any JuneAPI {
        guard let api = app.api else { throw JuneAPIError.notConfigured }
        return api
    }

    private func fail(_ error: Error) {
        if error.isCancellation { return }
        errorMessage = error.userMessage
    }

    /// One plain load of the cards.
    func load() async {
        isLoading = true
        defer { isLoading = false }
        do {
            let today = try await client().today()
            date = today.date; greeting = today.greeting; summary = today.summary; cards = today.cards
            hasLoaded = true
            errorMessage = nil
        } catch { fail(error) }
    }

    /// Call from Today's `onAppear`. Safe to call again.
    func start() {
        wanted = true
        guard runner == nil else { return }
        let id = UUID()
        runID = id
        runner = Task { [weak self] in
            await self?.run()
            // Not paired yet, an older server, or too many failures: let a later start() try again.
            if let self, self.runID == id { self.runner = nil; self.isLive = false }
        }
    }

    /// Call from Today's `onDisappear`.
    func stop() {
        wanted = false
        runID = UUID()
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
                burstStarted = false
                for try await event in api.todayStream() {
                    isLive = true
                    failures = 0
                    apply(event)
                }
                isLive = false
            } catch {
                isLive = false
                if Task.isCancelled || error.isCancellation { return }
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

    /// The stream sends every current card when it connects, then `ready`, then the changes. The first card of a
    /// connection replaces what we hold and the rest of the first batch keeps the order sent; after `ready` new
    /// cards go on top. A server without `ready` gets a short time window instead.
    private func apply(_ event: TodayEvent) {
        switch event {
        case .card(let card):
            hasLoaded = true
            withAnimation(.easeInOut(duration: 0.35)) {
                if !burstStarted {
                    burstStarted = true
                    burstEnds = Date.now.addingTimeInterval(1.5)
                    cards = [card]
                } else if let i = cards.firstIndex(where: { $0.id == card.id }) {
                    cards[i] = card
                } else if Date.now < burstEnds {
                    cards.append(card)
                } else {
                    cards.insert(card, at: 0)
                }
            }
        case .remove(let id):
            withAnimation(.easeInOut(duration: 0.35)) { cards.removeAll { $0.id == id } }
        case .proposal(let proposal):
            onProposal?(proposal)
        case .ready:
            hasLoaded = true
            // An empty first batch means there are no cards right now.
            if !burstStarted { withAnimation(.easeInOut(duration: 0.35)) { cards = [] } }
            burstStarted = true
            burstEnds = .distantPast
        }
    }

    /// Puts one changed card in place (the answer to a card action).
    private func replace(_ card: Card) {
        withAnimation(.easeInOut(duration: 0.35)) {
            if let i = cards.firstIndex(where: { $0.id == card.id }) { cards[i] = card } else { cards.insert(card, at: 0) }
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
            if action.id == StreamAction.notNow || card.kind == .reminder {
                // Not now takes the card away (the stream says so too), and so does Done on a reminder: it is no longer due.
                withAnimation(.easeInOut(duration: 0.35)) { cards.removeAll { $0.id == card.id } }
            } else {
                replace(updated)
            }
            if let afterServerAction { Task { await afterServerAction() } }
        } catch { fail(error) }
    }
}
