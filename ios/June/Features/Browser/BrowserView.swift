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
    /// Where the page is now, as the server says it (`site` and `host` on the `page` message, new in 0.13). An older
    /// server says neither.
    private(set) var pageSite: String?
    private(set) var pageHost: String?
    private(set) var state: BrowserState = .idle
    private(set) var note: String?
    /// What June asked (why, and of which site), from the server's `help`: there from her asking until you hand the
    /// browser back, through your first tap. Nil from a server that doesn't send it.
    private(set) var help: BrowserHelp?
    /// Why the connection gave up, or nil while it is working or trying again.
    private(set) var failure: String?
    private(set) var connected = false
    /// What June asked when she stopped, from her asking until the browser is hers again. It outlives your first tap,
    /// which makes the browser `yours` and takes the note away.
    private(set) var handoff: BrowserHandoff?
    /// When you gave the browser back: the banner then says June goes on.
    private(set) var handedBackAt: Date?
    /// Your last tap, scroll or key while you have the browser: the server's idle time counts from there.
    private(set) var lastInput: Date?
    /// Goes up each time you hand the browser back (the screen answers it with a tap you can feel).
    private(set) var handBacks = 0
    /// True once something came through, so a later drop reads "Reconnecting" and not "Connecting".
    private var hasConnected = false
    /// Where your finger is while it is pressed on the page, in page pixels. A press always ends with an `up`.
    private(set) var pointerAt: CGPoint?
    private var lastPointerMove: Date?
    /// When the finger last moved while pressed (a repeat of the same place is not a move).
    private var pointerMovedAt: Date?
    private var keepAlive: Task<Void, Never>?
    /// The server drops moves that come faster than about 30 a second (never a `down` or an `up`).
    static let pointerGap: TimeInterval = 1.0 / 30
    /// A finger that has not moved for this long is let go of: repeating a press every few seconds would keep the server's
    /// own ten seconds and two minutes from ever running out, so a press whose end never came would be held for as long
    /// as the view is open.
    static let pointerStillLimit: TimeInterval = 60

    private var live: (any BrowserLive)?
    private var outbox: AsyncStream<BrowserUp>.Continuation?
    private var run: Task<Void, Never>?
    /// Bumped by every start and stop. A loop that no longer holds the current number leaves everything alone.
    private var generation = 0
    private let make: () throws -> any BrowserLive
    private let retryDelay: (Int) -> Duration
    private let idleLimit: TimeInterval
    private let now: () -> Date
    /// The server lets go of a press after ten seconds without a pointer message: one held still says so this often.
    private let keepAliveEvery: Duration

    /// `retryDelay` is how long to wait before the given try (1, 2, ...).
    init(retryDelay: @escaping (Int) -> Duration = { .seconds(min($0, 3)) },
         idleLimit: TimeInterval = BrowserIdle.limit,
         now: @escaping () -> Date = { .now },
         keepAliveEvery: Duration = .seconds(4),
         make: @escaping () throws -> any BrowserLive) {
        self.retryDelay = retryDelay
        self.idleLimit = idleLimit
        self.now = now
        self.keepAliveEvery = keepAliveEvery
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

    var canHandBack: Bool { connected && (state == .yours || state == .needsYou) }

    /// A press that stays down while it moves goes only where the server said it asked for help: a server that sends
    /// no `help` is an older one, and a long press there is a plain tap.
    var canDrag: Bool { connected && help != nil }

    /// Whose page it is while June waits for you or you have the browser: where the page is now, not where she asked.
    var place: BrowserPlace? {
        guard state == .needsYou || state == .yours else { return nil }
        return BrowserPlace.make(site: pageSite, host: pageHost, url: url)
    }

    /// A line of warning, while a password or a card field is on a page that is checking for a person.
    var caution: String? {
        guard state == .needsYou || state == .yours else { return nil }
        return BrowserBanner.caution(for: help)
    }

    /// What the banner above the page says at `date`, or nil when there is nothing to say.
    func banner(at date: Date) -> BrowserBanner? {
        BrowserBanner.make(state: state, handoff: handoff, help: help, handedBackAt: handedBackAt, lastInput: lastInput,
                           now: date, place: place, idleLimit: idleLimit, warning: min(30, idleLimit / 4))
    }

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
        // A press still down is let go of first (the server also lets go when the socket closes).
        if let at = pointerAt { outbox?.yield(.pointer(.up, x: at.x, y: at.y)) }
        endPointer()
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
            endPointer()   // the server let go when the socket closed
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
        case .page(let url, let title, let site, let host):
            self.url = url
            self.title = title
            pageSite = site
            pageHost = host
        case .state(let state, let note, let help):
            self.state = state
            self.note = note
            self.help = help
            // The browser is no longer yours, or there is no request any more: the server has let go of any press (a hand
            // back from another phone or the web client, June using the browser again, the wait ending). It is forgotten
            // without a word, so the lift that follows sends nothing: an `up` is your input, and it would take the browser
            // back from her.
            if state != .yours || help == nil { endPointer() }
            switch state {
            case .needsYou:
                // She stopped (again): what she asks now, and the "carrying on" line is over.
                handoff = BrowserHandoff(note: note)
                handedBackAt = nil
            case .yours:
                break   // keep what she asked: this is what your own tap does too
            case .idle, .working:
                handoff = nil
                lastInput = nil
            }
        }
    }

    nonisolated private static func decode(_ data: Data) async -> UIImage? {
        guard let image = UIImage(data: data) else { return nil }
        return await image.byPreparingForDisplay() ?? image
    }

    /// Sends input to the page. Nothing is sent, and nothing changes here, while the socket is down.
    func send(_ message: BrowserUp) {
        guard connected, let outbox else { return }
        if case .pointer(let phase, let x, let y) = message {
            switch phase {
            case .down:
                pointerAt = CGPoint(x: x, y: y)
                lastPointerMove = now()
                pointerMovedAt = now()
                startKeepAlive()
            case .move:
                guard let was = pointerAt else { return }
                let here = CGPoint(x: x, y: y)
                if here != was { pointerMovedAt = now() }
                pointerAt = here
                // Faster than the server takes is dropped; the `up` carries the last place anyway.
                if let last = lastPointerMove, now().timeIntervalSince(last) < Self.pointerGap { return }
                lastPointerMove = now()
            case .up:
                guard pointerAt != nil else { return }
                endPointer()
            }
        }
        if message == .handBack {
            // A press still down is let go of first, so the page is never left with a button held.
            if let at = pointerAt { outbox.yield(.pointer(.up, x: at.x, y: at.y)); endPointer() }
            handBacks += 1
            handedBackAt = now()
            lastInput = nil
        } else {
            // Input takes the browser straight away; the server confirms with a state message.
            lastInput = now()
            handedBackAt = nil
            if state != .yours { state = .yours; note = nil }
        }
        outbox.yield(message)
    }
}

extension BrowserModel {
    private func startKeepAlive() {
        keepAlive?.cancel()
        keepAlive = Task { [weak self] in
            while !Task.isCancelled {
                try? await Task.sleep(for: self?.keepAliveEvery ?? .seconds(4))
                guard !Task.isCancelled, let self, let at = self.pointerAt else { return }
                // A finger that has not moved for a minute is let go of (the press is still there for the server, which
                // has been told every few seconds, so this `up` is a proper end).
                if let moved = self.pointerMovedAt, self.now().timeIntervalSince(moved) >= BrowserModel.pointerStillLimit {
                    self.releasePointer()
                    return
                }
                self.send(.pointer(.move, x: at.x, y: at.y))
            }
        }
    }

    private func endPointer() {
        pointerAt = nil
        lastPointerMove = nil
        pointerMovedAt = nil
        keepAlive?.cancel()
        keepAlive = nil
    }

    /// Lets go of a press where it last was, for a lift whose own place can't be worked out (the page has no size just
    /// then): a press is never left down. Nothing goes when none is down.
    func releasePointer() {
        guard let at = pointerAt else { return }
        send(.pointer(.up, x: at.x, y: at.y))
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
    @Environment(\.verticalSizeClass) private var verticalSizeClass
    @Environment(\.dynamicTypeSize) private var dynamicTypeSize
    /// The side panel of the landscape layout grows with the text size.
    @ScaledMetric(relativeTo: .body) private var panelWidth: CGFloat = 300
    let model: BrowserModel
    @State private var address = ""
    @State private var hasPendingAddressUpdate = false
    @State private var typed = ""
    /// The size of the area the page is drawn in, and which part of the page it shows.
    @State private var viewSize = CGSize.zero
    @State private var viewport = BrowserViewport()
    @State private var pinchStart: BrowserViewport?
    /// Where the last tap landed, in page pixels: the field being typed in, as far as the app can tell.
    @State private var lastTap: CGPoint?
    /// How many times the server has said the check is gone.
    @State private var doneCount = 0
    /// How many times a warning has come up.
    @State private var cautionCount = 0
    /// Where a finger is pressed on the page (in the page view's points), and how many presses there have been.
    @State private var holdPoint: CGPoint?
    @State private var holdCount = 0
    @State private var dragAccum = CGSize.zero
    /// Where the finger that is moving the page came down, as a pixel of the page.
    @State private var dragAnchor: CGPoint?
    @State private var lastScroll = Date.distantPast
    @FocusState private var addressFocused: Bool
    @FocusState private var typingFocused: Bool

    private static let zoomStep: CGFloat = 1.6
    private static let zoomOutStep: CGFloat = 0.625   // one step back: 1 / 1.6
    /// How far in the page goes when the keyboard comes up for the field that was tapped.
    private static let typingScale: CGFloat = 1.8

    var body: some View {
        Group {
            if model.failed {
                failedView
            } else if verticalSizeClass == .compact {
                sideBySide
            } else if dynamicTypeSize.isAccessibilitySize {
                splitBelow
            } else {
                stacked
            }
        }
        .sensoryFeedback(.success, trigger: model.handBacks)
        .onChange(of: model.handBacks) { AccessibilityNotification.Announcement("June is carrying on").post() }
        .sensoryFeedback(.warning, trigger: cautionCount)
        .sensoryFeedback(.impact(weight: .medium), trigger: holdCount)
        .sensoryFeedback(.success, trigger: doneCount)
        .onChange(of: model.caution) { _, text in
            guard let text else { return }
            cautionCount += 1
            AccessibilityNotification.Announcement(text).post()
        }
        .onChange(of: model.help?.done == true) { _, done in
            guard done else { return }
            doneCount += 1
            AccessibilityNotification.Announcement("The check looks done").post()
        }
        .onChange(of: model.url) { _, new in
            lastTap = nil
            hasPendingAddressUpdate = addressFocused
            if !addressFocused { address = new }
        }
        .onChange(of: addressFocused) { _, focused in
            if !focused, hasPendingAddressUpdate {
                address = model.url
                hasPendingAddressUpdate = false
            }
        }
        .onChange(of: typingFocused) { _, typing in if typing { focusOnLastTap() } }
        // The keyboard takes room from the page: keep the field being typed in in sight, or at least the page covering it.
        .onChange(of: viewSize) { if typingFocused { focusOnLastTap() } else { keepInside() } }
        .onChange(of: model.frameSize) { keepInside() }
        // June has the browser again: show her all of the page.
        .onChange(of: model.state) { _, state in if state == .idle || state == .working { viewport = BrowserViewport() } }
        .onAppear { address = model.url }
    }

    // MARK: Layouts

    private var stacked: some View {
        VStack(spacing: 0) {
            banner(showsSite: true)
            // With the keyboard up, the page needs every point: the address and the keys come back when it goes.
            if !typingFocused { addressRow.padding(.bottom, 10) }
            page.frame(minHeight: 140)
            statusRow.padding(.top, 8)
            typingRow.padding(.top, 4)
            if !typingFocused { keys.padding(.top, 8) }
        }
        .padding(.horizontal, 16).padding(.top, 8).padding(.bottom, 8)
    }

    /// A phone turned sideways has no height to spare: the page takes it all and the rest goes in a column beside it.
    private var sideBySide: some View {
        GeometryReader { geo in
            HStack(alignment: .top, spacing: 12) {
                page
                controls
                    .frame(width: min(panelWidth, geo.size.width / 2))
            }
        }
        .padding(.horizontal, 16).padding(.vertical, 8)
    }

    /// Text at the accessibility sizes is too big for everything to share one screen: the page keeps a size of its own
    /// and the rest scrolls below it.
    private var splitBelow: some View {
        GeometryReader { geo in
            VStack(spacing: 0) {
                page.frame(height: max(220, geo.size.height * 0.42)).padding(.bottom, 8)
                controls
            }
        }
        .padding(.horizontal, 16).padding(.vertical, 8)
    }

    /// Everything but the page, in a column that scrolls. Whose page it is stays above what scrolls, so neither the
    /// keyboard nor a long note takes it out of sight.
    private var controls: some View {
        VStack(spacing: 0) {
            if let caution = model.caution { BrowserCautionLine(text: caution).padding(.bottom, 8) }
            if let place = model.place { BrowserPlaceLine(place: place).padding(.bottom, 8) }
            ScrollView {
                VStack(spacing: 0) {
                    banner(showsSite: false)
                    addressRow.padding(.bottom, 8)
                    statusRow.padding(.bottom, 4)
                    typingRow.padding(.bottom, 8)
                    keys
                }
            }
            .scrollDismissesKeyboard(.interactively)
        }
    }

    // MARK: Pieces

    /// What June needs and how to give the browser back. It reads the clock, once a second, for the idle warning and
    /// for how long "June is carrying on" stays.
    private func banner(showsSite: Bool) -> some View {
        TimelineView(.periodic(from: .now, by: 1)) { timeline in
            if let banner = model.banner(at: timeline.date) {
                BrowserBannerView(banner: banner, showsSite: showsSite, canHandBack: model.canHandBack, handBack: handBack)
                    .padding(.bottom, 10)
            }
        }
    }

    private var addressRow: some View {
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
            if viewport.isZoomed {
                Button { viewport = BrowserViewport() } label: {
                    Image(systemName: "arrow.down.right.and.arrow.up.left").frame(width: 44, height: 44)
                }
                .accessibilityLabel("Show whole page")
                .accessibilityIdentifier("browserFit")
            }
        }
        .disabled(!model.connected)
        .opacity(model.connected ? 1 : 0.5)
    }

    /// The page's title and what the browser is doing. One line, so it never moves the page when the words change.
    private var statusRow: some View {
        let large = dynamicTypeSize.isAccessibilitySize
        let lines: Int? = large ? nil : 1
        let calling = model.state == .needsYou && model.connected
        let stateColor: Color = calling ? Color.clayText : Color.ink
        let title = model.title.isEmpty ? " " : model.title
        return statusLayout {
            Text(title)
                .font(.footnote).foregroundStyle(Color.ink2).lineLimit(lines)
                .frame(maxWidth: .infinity, alignment: .leading)
                .accessibilityHidden(model.title.isEmpty)
                .accessibilityIdentifier("browserTitle")
            Text(model.stateLine)
                .font(.subheadline.weight(.medium))
                .foregroundStyle(stateColor)
                .lineLimit(lines)
                .accessibilityIdentifier("browserState")
        }
    }

    /// One line while the words are small; stacked and whole when they are not.
    private var statusLayout: AnyLayout {
        if dynamicTypeSize.isAccessibilitySize { return AnyLayout(VStackLayout(alignment: .leading, spacing: 2)) }
        return AnyLayout(HStackLayout(alignment: .firstTextBaseline, spacing: 8))
    }

    /// The page, drawn aspect-fit in the room there is, and zoomable. Kept in small pieces: one long chain of modifiers
    /// and closures is more than some compilers can type-check.
    private var page: some View {
        pageCanvas
            .gesture(tapGesture)
            .gesture(holdGesture)
            .gesture(dragGesture)
            .gesture(pinchGesture)
            .modifier(PageAccessibility(title: model.title,
                                        zoomIn: { zoom(by: Self.zoomStep) },
                                        zoomOut: { zoom(by: Self.zoomOutStep) },
                                        fit: { viewport = BrowserViewport() }))
            // A turn of the phone or a bigger text size builds the page again, and the finger's recognizer goes with the
            // old one without a word: a press is let go of as the page goes.
            .onDisappear { model.releasePointer(); holdPoint = nil }
    }

    private var pageCanvas: some View {
        ZStack {
            Color.gridPaper
            pageImage
            if let holdPoint, model.pointerAt != nil {
                // Where the press is, around the finger that covers it. Gone when the press is: the server let go of it, or
                // the app did.
                Circle().stroke(Color.clay, lineWidth: 3).frame(width: 60, height: 60)
                    .position(holdPoint).allowsHitTesting(false).accessibilityHidden(true)
            }
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .clipShape(RoundedRectangle(cornerRadius: 12))
        .overlay(RoundedRectangle(cornerRadius: 12).stroke(Color.line, lineWidth: 1))
        .onGeometryChange(for: CGSize.self) { proxy in proxy.size } action: { size in viewSize = size }
        .contentShape(Rectangle())
    }

    @ViewBuilder
    private var pageImage: some View {
        if let image = model.frame {
            Image(uiImage: image)
                .resizable()
                .scaledToFit()
                .scaleEffect(viewport.scale)
                .offset(viewport.offset)
                .accessibilityHidden(true)
        } else {
            ProgressView()
        }
    }

    private var tapGesture: PageTap {
        PageTap { point in tap(point) }
    }

    /// A finger held on the page presses there and drags, where the server takes it; else a long press is a tap.
    private var holdGesture: PageHold {
        PageHold(enabled: model.canDrag,
                 onDown: { point in holdDown(point) },
                 onMove: { point in holdMove(point) },
                 onUp: { point in holdUp(point) })
    }

    private var dragGesture: PageDrag {
        PageDrag(onMove: { start, delta in drag(from: start, by: delta) },
                 onEnd: { _ in endDrag() })
    }

    private var pinchGesture: PagePinch {
        PagePinch(onBegin: { pinchStart = viewport },
                  onChange: { magnification, anchor, moved in pinch(magnification, around: anchor, moved: moved) },
                  onEnd: { pinchStart = nil })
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
        .frame(maxWidth: .infinity, maxHeight: .infinity).padding(.vertical, 40)
    }

    private var typingRow: some View {
        HStack(spacing: 8) {
            TextField("Type into the page", text: $typed)
                .textInputAutocapitalization(.never)
                .autocorrectionDisabled()
                .submitLabel(.send)
                .focused($typingFocused)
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
        .disabled(!model.connected)
        .opacity(model.connected ? 1 : 0.5)
    }

    private var keys: some View {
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
        .disabled(!model.connected)
        .opacity(model.connected ? 1 : 0.5)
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

    /// The text goes to the page where it has the focus, and the keyboard goes away so the whole page shows again.
    private func sendTyped() {
        guard !typed.isEmpty else { return }
        model.send(.text(typed))
        typed = ""
        typingFocused = false
    }

    private func handBack() {
        typingFocused = false
        addressFocused = false
        model.send(.handBack)
        store.listenForJune()   // she goes on from here and says so in chat
    }

    private func tap(_ point: CGPoint) {
        guard let p = viewport.framePoint(point, view: viewSize, frame: model.frameSize) else { return }
        addressFocused = false   // a tap on the page leaves the address
        lastTap = p
        model.send(.tap(x: p.x.rounded(), y: p.y.rounded()))
    }

    /// A finger held on the page presses there, drags with it, and lets go where it lifts: a slider, a drag puzzle.
    private func holdDown(_ point: CGPoint) {
        // A press starts on the page itself, as a tap does: a finger resting on the paper beside the page presses nothing
        // (no press, no ring, no tap you can feel). Only a move or the lift that follows may run off the page.
        guard let p = viewport.framePoint(point, view: viewSize, frame: model.frameSize) else { return }
        holdPoint = point
        holdCount += 1
        addressFocused = false
        lastTap = p
        model.send(.pointer(.down, x: p.x.rounded(), y: p.y.rounded()))
    }

    private func holdMove(_ point: CGPoint) {
        // Nothing moves without a press: one that never started (beside the page), or that the server let go of.
        guard model.pointerAt != nil,
              let p = viewport.framePointClamped(point, view: viewSize, frame: model.frameSize) else { return }
        holdPoint = point
        model.send(.pointer(.move, x: p.x.rounded(), y: p.y.rounded()))
    }

    private func holdUp(_ point: CGPoint) {
        holdPoint = nil
        // A lift whose place can't be worked out still lets go, where the press last was.
        guard let p = viewport.framePointClamped(point, view: viewSize, frame: model.frameSize) else {
            model.releasePointer()
            return
        }
        model.send(.pointer(.up, x: p.x.rounded(), y: p.y.rounded()))
    }

    /// The finger moves the zoomed page; what the page can't take scrolls the page itself.
    private func drag(from start: CGPoint, by delta: CGSize) {
        // Where the finger came down is a point on the page. Found now, before the page moves under it, and kept.
        if dragAnchor == nil { dragAnchor = pagePoint(under: start) }
        let left = viewport.pan(by: delta, view: viewSize, frame: model.frameSize)
        // Dragging the page up moves it down, so the scroll distance is the opposite of the finger.
        dragAccum.width -= left.width
        dragAccum.height -= left.height
        if Date.now.timeIntervalSince(lastScroll) >= 0.25 { flushScroll() }
    }

    private func endDrag() {
        flushScroll()
        dragAnchor = nil
    }

    /// The page pixel under a point of the view, or the middle of the page when the point is on the bars.
    private func pagePoint(under point: CGPoint) -> CGPoint {
        if let found = viewport.framePoint(point, view: viewSize, frame: model.frameSize) { return found }
        return CGPoint(x: model.frameSize.width / 2, y: model.frameSize.height / 2)
    }

    /// Sends what the finger has moved the page since the last time, at the page point where it came down.
    private func flushScroll() {
        defer { dragAccum = .zero }
        let distance = viewport.frameDistance(dragAccum, view: viewSize, frame: model.frameSize)
        guard abs(distance.width) >= 0.5 || abs(distance.height) >= 0.5 else { return }
        let at = dragAnchor ?? CGPoint(x: model.frameSize.width / 2, y: model.frameSize.height / 2)
        model.send(.scroll(x: at.x.rounded(), y: at.y.rounded(), dx: distance.width.rounded(), dy: distance.height.rounded()))
        lastScroll = .now
    }

    // MARK: Zoom

    private func pinch(_ magnification: CGFloat, around anchor: CGPoint, moved: CGSize) {
        guard let start = pinchStart else { return }
        viewport = .pinched(from: start, magnification: magnification, around: anchor, moved: moved,
                            view: viewSize, frame: model.frameSize)
    }

    private func zoom(by factor: CGFloat) {
        viewport.step(by: factor, view: viewSize, frame: model.frameSize)
    }

    private func keepInside() {
        viewport = viewport.clamped(view: viewSize, frame: model.frameSize)
    }

    /// The keyboard is for the field that was tapped: bring it close and keep it above the keyboard.
    private func focusOnLastTap() {
        guard let lastTap else { return keepInside() }
        viewport.focus(on: lastTap, scale: Self.typingScale, view: viewSize, frame: model.frameSize)
    }
}

/// Whose page it is: the registered domain, and under it the full host (an older server says only the host, and then it
/// is the one line). The end of a host is what counts, so a long one wraps and never cuts that off.
private struct BrowserPlaceLine: View {
    let place: BrowserPlace

    var body: some View {
        VStack(alignment: .leading, spacing: 2) {
            HStack(alignment: .firstTextBaseline, spacing: 6) {
                Image(systemName: "globe").font(.footnote).foregroundStyle(Color.ink2).accessibilityHidden(true)
                Text(place.headline)
                    .font(.subheadline.weight(.semibold)).foregroundStyle(Color.ink)
                    .lineLimit(3)
                    .truncationMode(.head)
                    .fixedSize(horizontal: false, vertical: true)
                    .accessibilityLabel("Site \(place.headline)")
                    .accessibilityIdentifier("browserSite")
            }
            if let detail = place.detail {
                Text(detail)
                    .font(.footnote).foregroundStyle(Color.ink2)
                    .lineLimit(3)
                    .truncationMode(.head)
                    .fixedSize(horizontal: false, vertical: true)
                    .padding(.leading, 22)
                    .accessibilityLabel("Host \(detail)")
                    .accessibilityIdentifier("browserHost")
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }
}

/// A password or a card field on a page that is checking for a person: said plainly, where it can't be missed.
private struct BrowserCautionLine: View {
    let text: String

    var body: some View {
        Label(text, systemImage: "exclamationmark.triangle.fill")
            .font(.subheadline.weight(.semibold)).foregroundStyle(Color.clayText)
            .frame(maxWidth: .infinity, alignment: .leading)
            .fixedSize(horizontal: false, vertical: true)
            .accessibilityIdentifier("browserCaution")
    }
}

/// What June needs, and the one button that gives the browser back.
private struct BrowserBannerView: View {
    let banner: BrowserBanner
    /// False when the site is shown somewhere else (beside the page, where it is kept in view).
    let showsSite: Bool
    let canHandBack: Bool
    let handBack: () -> Void

    @Environment(\.dynamicTypeSize) private var dynamicTypeSize

    /// Side by side while the words are small; the button goes under them from the larger sizes on.
    private var row: AnyLayout {
        if dynamicTypeSize >= .xLarge { return AnyLayout(VStackLayout(alignment: .leading, spacing: 10)) }
        return AnyLayout(HStackLayout(alignment: .center, spacing: 12))
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            row { heading; button }
            if showsSite, let caution = banner.caution { BrowserCautionLine(text: caution) }
            if showsSite, let place = banner.place { BrowserPlaceLine(place: place) }
            if let message = banner.message {
                Text(message)
                    .font(.subheadline).foregroundStyle(Color.ink)
                    .fixedSize(horizontal: false, vertical: true)
                    .accessibilityIdentifier("browserNote")
            }
            if let detail = banner.detail {
                Text(detail)
                    .font(.footnote).foregroundStyle(Color.ink2)
                    .fixedSize(horizontal: false, vertical: true)
                    .accessibilityIdentifier("browserNoteDetail")
            }
            if let hint = banner.dragHint {
                Text(hint)
                    .font(.footnote).foregroundStyle(Color.ink2)
                    .fixedSize(horizontal: false, vertical: true)
                    .accessibilityIdentifier("browserHint")
            }
            if let done = banner.doneLine {
                Label(done, systemImage: "checkmark.circle.fill")
                    .font(.subheadline.weight(.medium)).foregroundStyle(Color.sageText)
                    .accessibilityIdentifier("browserDone")
            }
            if let line = banner.idleLine {
                Text(line)
                    .font(.footnote).foregroundStyle(Color.ink2)
                    .accessibilityIdentifier("browserIdle")
            }
        }
        .padding(14)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(Color.card, in: RoundedRectangle(cornerRadius: 16, style: .continuous))
        .overlay(RoundedRectangle(cornerRadius: 16, style: .continuous).stroke(tint.opacity(0.55), lineWidth: 1))
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("browserBanner")
    }

    private var tint: Color {
        switch banner.kind {
        case .needsYou: .clay
        case .yours: .ink2
        case .carryingOn: .sage
        }
    }

    private var heading: some View {
        HStack(alignment: .firstTextBaseline, spacing: 8) {
            if banner.kind == .carryingOn {
                Image(systemName: "checkmark.circle.fill").foregroundStyle(Color.sageDeep).accessibilityHidden(true)
            } else {
                Circle().fill(tint).frame(width: 8, height: 8).accessibilityHidden(true)
            }
            Text(banner.heading)
                .font(.subheadline.weight(.semibold))
                .foregroundStyle(banner.kind == .needsYou ? Color.clayText : Color.ink)
                .accessibilityIdentifier("browserBannerState")
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    @ViewBuilder
    private var button: some View {
        if let title = banner.buttonTitle {
            Button(title, action: handBack)
                .buttonStyle(PillButtonStyle(fill: .clay, foreground: .white, height: 44))
                .disabled(!canHandBack)
                .opacity(canHandBack ? 1 : 0.5)
                .accessibilityHint("Gives the browser back to June.")
                .accessibilityIdentifier("browserHandBack")
        }
    }
}

/// What VoiceOver says about the page, and the three things it can do with its zoom.
private struct PageAccessibility: ViewModifier {
    let title: String
    let zoomIn: () -> Void
    let zoomOut: () -> Void
    let fit: () -> Void

    private var label: String {
        if title.isEmpty { return "June's browser, loading" }
        return "June's browser, " + title
    }

    func body(content: Content) -> some View {
        let traits: AccessibilityTraits = [.isImage, .allowsDirectInteraction]
        return content
            .accessibilityElement(children: .ignore)
            .accessibilityLabel(label)
            .accessibilityHint("Tap or drag to use the page.")
            .accessibilityAddTraits(traits)
            .accessibilityAction(named: "Zoom in", zoomIn)
            .accessibilityAction(named: "Zoom out", zoomOut)
            .accessibilityAction(named: "Show whole page", fit)
            .accessibilityIdentifier("browserFrame")
    }
}
