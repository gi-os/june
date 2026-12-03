import SwiftUI
import Observation

/// What the Browser view shows and does. Owns the live connection and reconnects when it drops.
@MainActor
@Observable
final class BrowserModel {
    private(set) var frame: UIImage?
    private(set) var frameSize = CGSize(width: 1280, height: 800)
    private(set) var title = ""
    private(set) var url = ""
    private(set) var state: BrowserState = .idle
    private(set) var note: String?
    /// Why the connection gave up, or nil while it is working or trying again.
    private(set) var failure: String?
    private(set) var connected = false
    /// True once something came through, so a later drop reads "Reconnecting" and not "Connecting".
    private var hasConnected = false

    private var live: (any BrowserLive)?
    private var outbox: AsyncStream<BrowserUp>.Continuation?
    private var run: Task<Void, Never>?
    /// Bumped by every start and stop. A loop that no longer holds the current number leaves everything alone.
    private var generation = 0
    private let make: () throws -> any BrowserLive
    private let retryDelay: (Int) -> Duration

    /// `retryDelay` is how long to wait before the given try (1, 2, ...).
    init(retryDelay: @escaping (Int) -> Duration = { .seconds(min($0, 3)) },
         make: @escaping () throws -> any BrowserLive) {
        self.retryDelay = retryDelay
        self.make = make
    }

    var failed: Bool { failure != nil }

    var stateLine: String {
        guard connected else { return hasConnected ? "Reconnecting" : "Connecting" }
        switch state {
        case .idle: return "Idle"
        case .working: return "June is browsing"
        case .needsYou: return "June needs you"
        case .yours: return "You have it"
        }
    }

    /// What June needs, in a few words, while it waits for you.
    var needsNote: String? {
        guard connected, state == .needsYou, let note, !note.isEmpty else { return nil }
        return note
    }

    var canHandBack: Bool { connected && (state == .yours || state == .needsYou) }

    func start() {
        guard run == nil else { return }
        failure = nil
        generation &+= 1
        let id = generation
        run = Task { [weak self] in await self?.loop(id) }
    }

    func stop() {
        generation &+= 1
        run?.cancel()
        run = nil
        outbox?.finish()
        outbox = nil
        live?.close()
        live = nil
        connected = false
    }

    func retry() {
        stop()
        start()
    }

    private func isCurrent(_ id: Int) -> Bool { id == generation && !Task.isCancelled }

    /// Connects, reads until the socket ends, and tries again a few times before giving up.
    private func loop(_ id: Int) async {
        var attempt = 0
        var giveUp: String?
        while isCurrent(id), attempt < 4 {
            let connection: any BrowserLive
            do { connection = try make() } catch { giveUp = error.localizedDescription; break }
            // One sender keeps input in the order it was made.
            let (queue, outbox) = AsyncStream<BrowserUp>.makeStream()
            let sender = Task { for await message in queue { try? await connection.send(message) } }
            live = connection
            self.outbox = outbox
            do {
                for try await message in connection.messages() {
                    guard isCurrent(id) else { break }
                    await apply(message)
                    guard isCurrent(id) else { break }
                    connected = true
                    hasConnected = true
                    attempt = 0
                }
            } catch BrowserError.refused {
                giveUp = BrowserError.refused.localizedDescription
            } catch {}
            outbox.finish()
            sender.cancel()
            connection.close()
            guard isCurrent(id) else { return }
            live = nil
            self.outbox = nil
            connected = false
            if giveUp != nil { break }
            attempt += 1
            try? await Task.sleep(for: retryDelay(attempt))
        }
        guard isCurrent(id) else { return }
        failure = giveUp ?? BrowserError.closed("").localizedDescription
        run = nil
    }

    private func apply(_ message: BrowserDown) async {
        switch message {
        case .frame(let data, let width, let height):
            // Decode off the main actor: frames come about ten times a second.
            if let image = await Self.decode(data) {
                frame = image
                frameSize = CGSize(width: width, height: height)
            }
        case .page(let url, let title):
            self.url = url
            self.title = title
        case .state(let state, let note):
            self.state = state
            self.note = note
        }
    }

    nonisolated private static func decode(_ data: Data) async -> UIImage? {
        guard let image = UIImage(data: data) else { return nil }
        return await image.byPreparingForDisplay() ?? image
    }

    /// Sends input to the page. Nothing is sent, and nothing changes here, while the socket is down.
    func send(_ message: BrowserUp) {
        guard connected, let outbox else { return }
        // Input takes the browser straight away; the server confirms with a state message.
        if message != .handBack, state != .yours { state = .yours; note = nil }
        outbox.yield(message)
    }
}

/// June's web browser, live. Taps, drags and typing go to the page; Hand back gives it back to June.
struct BrowserView: View {
    @Environment(AppStore.self) private var store
    @Environment(\.dismiss) private var dismiss
    @Environment(\.closeDetail) private var closeDetail

    var body: some View {
        NavigationStack {
            BrowserScreen()
                .id(store.apiVersion)
                .toolbar {
                    ToolbarItem(placement: .topBarTrailing) {
                        Button("Done") { if let closeDetail { closeDetail() } else { dismiss() } }.frame(minHeight: 44)
                    }
                }
        }
        .presentationDetents([.large])
        .presentationDragIndicator(.visible)
    }
}

/// The browser itself, without its own navigation stack.
struct BrowserScreen: View {
    @Environment(AppStore.self) private var store
    @Environment(\.scenePhase) private var scenePhase
    @State private var model: BrowserModel?

    var body: some View {
        Group {
            if let model { BrowserContent(model: model) } else { ProgressView() }
        }
        .background(Color.paper.ignoresSafeArea())
        .navigationTitle("June's browser")
        .navigationBarTitleDisplayMode(.inline)
        .task {
            guard model == nil else { return }
            let api = store.api
            let m = BrowserModel { guard let api else { throw JuneAPIError.notConfigured }; return try api.browserLive() }
            model = m
            m.start()
        }
        .onDisappear { model?.stop(); model = nil }
        // The socket doesn't survive the background, so close it there and open it again on return.
        .onChange(of: scenePhase) { _, phase in
            if phase == .background { model?.stop() } else if phase == .active { model?.start() }
        }
    }
}

private struct BrowserContent: View {
    @Environment(AppStore.self) private var store
    let model: BrowserModel
    @State private var address = ""
    @State private var hasPendingAddressUpdate = false
    @State private var typed = ""
    @State private var viewSize = CGSize.zero
    @State private var dragLast: CGPoint?
    @State private var dragAccum = CGSize.zero
    @State private var lastScroll = Date.distantPast
    @FocusState private var addressFocused: Bool

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 12) {
                addressBar
                    .disabled(!model.connected)
                // The page stays where it is when the state line below it changes.
                if model.failed { failedView } else { picture }
                status
                controls
                    .disabled(!model.connected)
                    .opacity(model.connected ? 1 : 0.5)
            }
            .padding(16)
        }
        .scrollDismissesKeyboard(.interactively)
        .onChange(of: model.url) { _, new in
            hasPendingAddressUpdate = addressFocused
            if !addressFocused { address = new }
        }
        .onChange(of: addressFocused) { _, focused in
            if !focused, hasPendingAddressUpdate {
                address = model.url
                hasPendingAddressUpdate = false
            }
        }
        .onAppear { address = model.url }
    }

    // MARK: Pieces

    private var addressBar: some View {
        HStack(spacing: 8) {
            Button {
                addressFocused = false
                model.send(.back)
            } label: {
                Image(systemName: "chevron.left").frame(width: 44, height: 44)
            }
            .accessibilityLabel("Back")
            .accessibilityIdentifier("browserBack")
            TextField("Address", text: $address)
                .font(.footnote)
                .keyboardType(.URL)
                .textInputAutocapitalization(.never)
                .autocorrectionDisabled()
                .submitLabel(.go)
                .focused($addressFocused)
                .onSubmit { goToAddress() }
                .padding(.horizontal, 12).frame(minHeight: 44)
                .background(Color.card, in: RoundedRectangle(cornerRadius: 12))
                .overlay(RoundedRectangle(cornerRadius: 12).stroke(Color.line, lineWidth: 1))
                .accessibilityIdentifier("browserAddress")
        }
    }

    private var status: some View {
        VStack(alignment: .leading, spacing: 2) {
            if !model.title.isEmpty {
                Text(model.title)
                    .font(.footnote).foregroundStyle(Color.ink2).lineLimit(1)
                    .accessibilityIdentifier("browserTitle")
            }
            Text(model.stateLine)
                .font(.subheadline.weight(.medium))
                .foregroundStyle(model.state == .needsYou && model.connected ? Color.clayText : Color.ink)
                .accessibilityIdentifier("browserState")
            if let note = model.needsNote {
                Text(note)
                    .font(.subheadline).foregroundStyle(Color.ink2)
                    .accessibilityIdentifier("browserNote")
            }
        }
    }

    private var picture: some View {
        ZStack {
            Color.gridPaper
            if let image = model.frame {
                Image(uiImage: image)
                    .resizable()
                    .scaledToFit()
                    .accessibilityHidden(true)
            } else {
                ProgressView()
            }
        }
        .aspectRatio(model.frameSize.width / model.frameSize.height, contentMode: .fit)
        .frame(maxWidth: .infinity)
        .clipShape(RoundedRectangle(cornerRadius: 12))
        .overlay(RoundedRectangle(cornerRadius: 12).stroke(Color.line, lineWidth: 1))
        .onGeometryChange(for: CGSize.self) { $0.size } action: { viewSize = $0 }
        .contentShape(Rectangle())
        .gesture(SpatialTapGesture().onEnded { tap($0.location) })
        // Not simultaneous: a drag on the page scrolls the page, not this screen.
        .highPriorityGesture(
            DragGesture(minimumDistance: 10)
                .onChanged { drag($0) }
                .onEnded { value in flushScroll(at: value.startLocation); dragLast = nil }
        )
        .accessibilityElement(children: .ignore)
        .accessibilityLabel("June's browser, \(model.title.isEmpty ? "loading" : model.title)")
        .accessibilityHint("Tap or drag to use the page.")
        .accessibilityAddTraits([.isImage, .allowsDirectInteraction])
        .accessibilityIdentifier("browserFrame")
    }

    private var failedView: some View {
        VStack(spacing: 12) {
            Text(model.failure ?? "Could not connect")
                .font(.subheadline).foregroundStyle(Color.ink2)
                .multilineTextAlignment(.center)
            Button("Try again") { model.retry() }
                .buttonStyle(PillButtonStyle(height: 44))
                .accessibilityIdentifier("browserRetry")
        }
        .frame(maxWidth: .infinity).padding(.vertical, 40)
    }

    private var controls: some View {
        VStack(alignment: .leading, spacing: 12) {
            HStack(spacing: 8) {
                TextField("Type into the page", text: $typed)
                    .textInputAutocapitalization(.never)
                    .autocorrectionDisabled()
                    .submitLabel(.send)
                    .onSubmit { sendTyped() }
                    .padding(.horizontal, 12).frame(minHeight: 44)
                    .background(Color.card, in: RoundedRectangle(cornerRadius: 12))
                    .overlay(RoundedRectangle(cornerRadius: 12).stroke(Color.line, lineWidth: 1))
                    .accessibilityIdentifier("browserText")
                Button("Send") { sendTyped() }
                    .buttonStyle(PillButtonStyle(height: 44))
                    .disabled(typed.isEmpty)
                    .accessibilityIdentifier("browserSend")
            }
            ScrollView(.horizontal, showsIndicators: false) {
                HStack(spacing: 8) {
                    keyButton("Enter", .enter)
                    keyButton("Tab", .tab)
                    keyButton("Delete", .backspace)
                    keyButton("Esc", .escape)
                    keyButton("Up", .up, symbol: "arrow.up")
                    keyButton("Down", .down, symbol: "arrow.down")
                    keyButton("Left", .left, symbol: "arrow.left")
                    keyButton("Right", .right, symbol: "arrow.right")
                }
            }
            if model.canHandBack {
                Button(model.state == .needsYou ? "Let June continue" : "Hand back") {
                    model.send(.handBack)
                    store.listenForJune()   // she goes on from here and says so in chat
                }
                    .buttonStyle(PillButtonStyle(fill: .clay, foreground: .white, height: 48))
                    .frame(maxWidth: .infinity)
                    .accessibilityIdentifier("browserHandBack")
            }
        }
    }

    @ViewBuilder
    private func keyButton(_ name: String, _ key: BrowserKey, symbol: String? = nil) -> some View {
        Button { model.send(.key(key)) } label: {
            if let symbol { Image(systemName: symbol) } else { Text(name) }
        }
        .buttonStyle(PillButtonStyle(height: 44))
        .accessibilityLabel(name)
    }

    // MARK: Input

    private func goToAddress() {
        let text = address.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !text.isEmpty else { return }
        model.send(.go(text.contains("://") ? text : "https://" + text))
        addressFocused = false
    }

    private func sendTyped() {
        guard !typed.isEmpty else { return }
        model.send(.text(typed))
        typed = ""
    }

    private func tap(_ point: CGPoint) {
        guard let p = BrowserGeometry.framePoint(point, view: viewSize, frame: model.frameSize) else { return }
        model.send(.tap(x: p.x.rounded(), y: p.y.rounded()))
    }

    private func drag(_ value: DragGesture.Value) {
        // Dragging the page up moves it down, so the scroll distance is the opposite of the finger.
        // The first move counts from where the finger came down, so the first few points aren't lost.
        let last = dragLast ?? value.startLocation
        dragAccum.width -= value.location.x - last.x
        dragAccum.height -= value.location.y - last.y
        dragLast = value.location
        if Date.now.timeIntervalSince(lastScroll) >= 0.25 { flushScroll(at: value.startLocation) }
    }

    /// Sends what the finger has moved since the last time, at the point where it came down.
    private func flushScroll(at start: CGPoint) {
        guard dragAccum != .zero else { return }
        let distance = BrowserGeometry.frameDistance(dragAccum, view: viewSize, frame: model.frameSize)
        let at = BrowserGeometry.framePoint(start, view: viewSize, frame: model.frameSize)
            ?? CGPoint(x: model.frameSize.width / 2, y: model.frameSize.height / 2)
        model.send(.scroll(x: at.x.rounded(), y: at.y.rounded(), dx: distance.width.rounded(), dy: distance.height.rounded()))
        dragAccum = .zero
        lastScroll = .now
    }
}
