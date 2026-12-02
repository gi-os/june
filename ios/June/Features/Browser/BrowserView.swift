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
    private(set) var failed = false
    private(set) var connected = false

    private var live: (any BrowserLive)?
    private var run: Task<Void, Never>?
    private let make: () throws -> any BrowserLive

    init(make: @escaping () throws -> any BrowserLive) { self.make = make }

    var stateLine: String {
        switch state {
        case .idle: "Idle"
        case .working: "June is browsing"
        case .needsYou: note.map { $0.isEmpty ? "June needs you" : "June needs you: \($0)" } ?? "June needs you"
        case .yours: "You have it"
        }
    }

    var canHandBack: Bool { state == .yours || state == .needsYou }

    func start() {
        guard run == nil else { return }
        failed = false
        run = Task { [weak self] in await self?.loop() }
    }

    func stop() {
        run?.cancel()
        run = nil
        live?.close()
        live = nil
        connected = false
    }

    func retry() {
        stop()
        start()
    }

    /// Connects, reads until the socket ends, and tries again a few times before giving up.
    private func loop() async {
        var attempt = 0
        while !Task.isCancelled, attempt < 4 {
            do {
                let connection = try make()
                live = connection
                for try await message in connection.messages() {
                    connected = true
                    attempt = 0
                    apply(message)
                }
            } catch let error as BrowserError {
                if case .refused = error { break }
            } catch {}
            live?.close()
            live = nil
            connected = false
            if Task.isCancelled { return }
            attempt += 1
            try? await Task.sleep(for: .seconds(min(attempt, 3)))
        }
        if !Task.isCancelled { failed = true }
        run = nil
    }

    private func apply(_ message: BrowserDown) {
        switch message {
        case .frame(let data, let width, let height):
            if let image = UIImage(data: data) {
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

    func send(_ message: BrowserUp) {
        // Input takes the browser straight away; the server confirms with a state message.
        if message != .handBack, state != .yours { state = .yours; note = nil }
        guard let live else { return }
        Task { try? await live.send(message) }
    }
}

/// June's web browser, live. Taps, drags and typing go to the page; Hand back gives it back to June.
struct BrowserView: View {
    @Environment(\.dismiss) private var dismiss
    @Environment(\.closeDetail) private var closeDetail

    var body: some View {
        NavigationStack {
            BrowserScreen()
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

/// The browser itself, without its own navigation stack, so Settings can push it.
struct BrowserScreen: View {
    @Environment(AppStore.self) private var store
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
    }
}

private struct BrowserContent: View {
    let model: BrowserModel
    @State private var address = ""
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
                Text(model.stateLine)
                    .font(.subheadline.weight(.medium))
                    .foregroundStyle(model.state == .needsYou ? Color.clayText : Color.ink2)
                    .accessibilityIdentifier("browserState")
                if model.failed { failedView } else { picture }
                controls
            }
            .padding(16)
        }
        .scrollDismissesKeyboard(.interactively)
        .onChange(of: model.url) { _, new in if !addressFocused { address = new } }
        .onAppear { address = model.url }
    }

    // MARK: Pieces

    private var addressBar: some View {
        HStack(spacing: 8) {
            Button { model.send(.back) } label: {
                Image(systemName: "chevron.left").frame(width: 44, height: 44)
            }
            .accessibilityLabel("Back")
            .accessibilityIdentifier("browserBack")
            VStack(alignment: .leading, spacing: 2) {
                if !model.title.isEmpty {
                    Text(model.title).font(.footnote.weight(.semibold)).foregroundStyle(Color.ink).lineLimit(1)
                        .accessibilityIdentifier("browserTitle")
                }
                TextField("Address", text: $address)
                    .font(.footnote)
                    .keyboardType(.URL)
                    .textInputAutocapitalization(.never)
                    .autocorrectionDisabled()
                    .submitLabel(.go)
                    .focused($addressFocused)
                    .onSubmit { goToAddress() }
                    .accessibilityIdentifier("browserAddress")
            }
            .padding(.horizontal, 12).padding(.vertical, 6)
            .background(Color.card, in: RoundedRectangle(cornerRadius: 12))
            .overlay(RoundedRectangle(cornerRadius: 12).stroke(Color.line, lineWidth: 1))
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
        .simultaneousGesture(
            DragGesture(minimumDistance: 10)
                .onChanged { drag($0) }
                .onEnded { _ in flushScroll(force: true); dragLast = nil }
        )
        .accessibilityElement(children: .ignore)
        .accessibilityLabel("June's browser, \(model.title.isEmpty ? "loading" : model.title)")
        .accessibilityAddTraits(.isImage)
        .accessibilityIdentifier("browserFrame")
    }

    private var failedView: some View {
        VStack(spacing: 12) {
            Text("Could not connect")
                .font(.subheadline).foregroundStyle(Color.ink2)
            Button("Try again") { model.retry() }
                .buttonStyle(PillButtonStyle(height: 44))
                .accessibilityIdentifier("browserRetry")
        }
        .frame(maxWidth: .infinity).padding(.vertical, 40)
    }

    private var controls: some View {
        VStack(alignment: .leading, spacing: 12) {
            HStack(spacing: 8) {
                TextField("Type here", text: $typed)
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
                Button("Hand back") { model.send(.handBack) }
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
        if let last = dragLast {
            dragAccum.width -= value.location.x - last.x
            dragAccum.height -= value.location.y - last.y
        }
        dragLast = value.location
        if Date.now.timeIntervalSince(lastScroll) >= 0.25 { flushScroll(force: false, at: value.startLocation) }
    }

    private func flushScroll(force: Bool, at start: CGPoint? = nil) {
        guard dragAccum != .zero else { return }
        let origin = start ?? CGPoint(x: viewSize.width / 2, y: viewSize.height / 2)
        let distance = BrowserGeometry.frameDistance(dragAccum, view: viewSize, frame: model.frameSize)
        let at = BrowserGeometry.framePoint(origin, view: viewSize, frame: model.frameSize)
            ?? CGPoint(x: model.frameSize.width / 2, y: model.frameSize.height / 2)
        model.send(.scroll(x: at.x.rounded(), y: at.y.rounded(), dx: distance.width.rounded(), dy: distance.height.rounded()))
        dragAccum = .zero
        lastScroll = .now
    }
}
