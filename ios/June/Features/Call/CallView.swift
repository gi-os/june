import SwiftUI

struct CallView: View {
    @Environment(\.dismiss) private var dismiss
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @Environment(AppStore.self) private var store
    @State private var muted = false
    @State private var captions = true
    @State private var sleepOff = false
    @State private var started = Date.now
    @State private var photo: ImageRef?
    @State private var looking = false
    @State private var reply: String?
    @State private var sources = PhotoSources()
    @State private var viewing: ImageRef?
    @State private var uploading = false
    @State private var replyTask: Task<Void, Never>?
    @State private var live: CallController?
    @State private var footerHeight: CGFloat = 0
    /// Settings > Show call timings: how long each step of the latest answer took.
    @AppStorage("JuneCallTimings") private var showTimings = false

    /// `-JuneCallImage YES` as a launch argument starts the call with the bundled SettingSun image as the
    /// photo (for screenshots).
    private static let launchPhoto: ImageRef? = LaunchFlags.bool("JuneCallImage")
        ? MockJuneAPI.sampleRef("img_sample_sunset", alt: "Sunset over the water") : nil

    private static let sunsetReply = "That's a sunset over the water. The sky goes from gold to deep blue at the edge."
    private static let photoReply = "That's the back panel. The Ethernet port is the one on the left."

    var body: some View {
        ZStack {
            PaintingBackground(name: "SettingSun", focus: UnitPoint(x: 0.14, y: 0.5))
            Color(hex: 0x121420, opacity: 0.4).ignoresSafeArea()
            // Darker behind the card and the controls, whatever their height.
            EdgeScrim(edge: .bottom, color: Color(hex: 0x0E1016), outer: 0.7, inner: 0.3, height: footerHeight, fade: 72)

            VStack(spacing: 0) {
                topBar
                ScrollView {
                    VStack(spacing: 0) {
                        pebbleStage.frame(height: 300)
                        Text(statusText)
                            .font(.caption.weight(.semibold)).tracking(1)
                            .padding(.top, 4)
                        if unpaired {
                            Text("Pair this phone in Settings.")
                                .serif(24, relativeTo: .title2)
                                .multilineTextAlignment(.center)
                                .padding(.top, 22)
                        } else if captions { captionBlock.padding(.top, 22) }
                        if showTimings, let live { timingReadout(live).padding(.top, 16) }
                    }
                    .padding(.horizontal, 24)
                }
                .scrollIndicators(.hidden)
                VStack(spacing: 0) {
                    if let photo {
                        photoCard(photo).padding(.horizontal, 20).padding(.bottom, 16)
                    } else if let live {
                        if let card = live.card { liveCard(card).padding(.horizontal, 20).padding(.bottom, 16) }
                    } else if store.useSampleData {
                        wikiCard.padding(.horizontal, 20).padding(.bottom, 16)
                    }
                    controls.padding(.horizontal, 16).padding(.bottom, 8)
                }
                .readHeight($footerHeight)
            }
        }
        .foregroundStyle(Color.cream)
        .preferredColorScheme(.dark)
        .photoSources($sources, maxCount: 1) { added in
            if let data = added.first { attach(data) }
        }
        .imageViewer($viewing)
        .task {
            guard live == nil, !store.useSampleData, let api = store.callAPI, api.token != nil else { return }
            let controller = CallController()
            live = controller
            await controller.start(with: api)
        }
        .onDisappear { live?.hangUp() }
        .onAppear {
            if photo == nil, let launch = Self.launchPhoto {
                photo = launch
                showReply(for: launch)
            }
        }
        .onDisappear { replyTask?.cancel() }
    }

    /// Uploads the photo, shows it as a card, and in sample mode June answers about it.
    private func attach(_ data: Data) {
        uploading = true
        reply = nil
        replyTask?.cancel()
        replyTask = Task {
            defer { uploading = false }
            do {
                let ref = try await store.uploadPhoto(data)
                photo = ref
                showReply(for: ref)
                live?.sendImage(id: ref.id)
            } catch {
                if !error.isCancellation { store.errorMessage = error.userMessage }
            }
        }
    }

    /// Sample mode only. With a real server, June's answer would arrive over the call connection.
    private func showReply(for ref: ImageRef) {
        looking = true
        guard store.useSampleData else { return }
        replyTask?.cancel()
        replyTask = Task {
            try? await Task.sleep(nanoseconds: 1_600_000_000)
            guard !Task.isCancelled else { return }
            reply = ref.id == "img_sample_sunset" ? Self.sunsetReply : Self.photoReply
            looking = false
        }
    }

    private var privacyText: String {
        PrivacyText.callLabel(atHome: store.staysAtHome, inTheCloud: store.runsInTheCloud,
                              claudeAgent: store.agent == .claude ? (store.activeAgent?.name ?? "agent") : nil)
    }

    private var topBar: some View {
        HStack(spacing: 10) {
            Text("june").serif(26, relativeTo: .title2)
            if let live {
                Text(String(format: "%d:%02d", live.elapsed / 60, live.elapsed % 60))
                    .font(.subheadline.weight(.medium)).monospacedDigit()
                    .accessibilityLabel("Call time")
            } else {
                TimelineView(.periodic(from: started, by: 1)) { context in
                    let secs = max(0, Int(context.date.timeIntervalSince(started)))
                    Text(String(format: "%d:%02d", secs / 60, secs % 60))
                        .font(.subheadline.weight(.medium)).monospacedDigit()
                }
                .accessibilityLabel("Call time")
            }
            Spacer()
            Label(privacyText, systemImage: store.agent == .claude ? "cloud" : "lock")
                .font(.caption.weight(.medium))
                .padding(.horizontal, 10)
                .frame(minHeight: 28)
                .background(Color.cream.opacity(0.16), in: Capsule())
        }
        .padding(.horizontal, 20)
        .padding(.top, 6)
    }

    private var pebbleStage: some View {
        ZStack {
            if !reduceMotion {
                TimelineView(.animation) { context in
                    let t = context.date.timeIntervalSinceReferenceDate
                    ZStack {
                        ForEach(0..<3, id: \.self) { i in
                            let p = ((t - Double(i)) / 3).truncatingRemainder(dividingBy: 1)
                            let phase = p < 0 ? p + 1 : p
                            Circle()
                                .stroke(Color.cream.opacity(0.5), lineWidth: 1.5)
                                .frame(width: 250, height: 250)
                                .scaleEffect(0.75 + 0.6 * phase)
                                .opacity(0.55 * (1 - phase))
                        }
                    }
                }
                .accessibilityHidden(true)
            }
            BreathingPebble(pebble: .clay, width: 170, height: 150, active: pebbleActive)
                .shadow(color: Color(hex: 0x0A0A14, opacity: 0.2), radius: 20, y: 16)
        }
        .frame(maxWidth: .infinity)
    }

    private var isMuted: Bool { live?.muted ?? muted }

    private var pebbleActive: Bool {
        if let live { return live.phase == .live && live.callState == .speaking && !live.muted }
        return !muted
    }

    /// A call is made only with the paired server. With sample data off and no token there is no call, and the sample
    /// conversation would read as if there were one.
    private var unpaired: Bool { !store.useSampleData && store.callAPI?.token == nil }

    private var statusText: String {
        guard let live else { return store.useSampleData ? (muted ? "MUTED" : "JUNE IS TALKING") : "" }
        switch live.phase {
        case .connecting: return "CONNECTING"
        case .ended: return "CALL ENDED"
        case .failed(let why): return why
        case .live:
            if live.muted { return "MUTED" }
            if let notice = live.notice { return notice }
            switch live.callState {
            case .listening: return "LISTENING"
            case .thinking: return "THINKING"
            case .speaking: return "JUNE IS TALKING"
            }
        }
    }

    @ViewBuilder private var captionBlock: some View {
        if let live { liveCaptions(live) } else if store.useSampleData { sampleCaptions }
    }

    private func liveCaptions(_ live: CallController) -> some View {
        VStack(spacing: 10) {
            if !live.youCaption.isEmpty {
                Text(live.youCaption).font(.subheadline).foregroundStyle(Color.cream.opacity(0.85))
            }
            if !live.juneCaption.isEmpty {
                Text(live.juneCaption)
                    .serif(24, relativeTo: .title2)
                    .shadow(color: Color(hex: 0x0A0A14, opacity: 0.4), radius: 5, y: 1)
            }
        }
        .multilineTextAlignment(.center)
        .accessibilityElement(children: .combine)
    }

    /// The latest turn's steps on this phone, one line each.
    @ViewBuilder private func timingReadout(_ live: CallController) -> some View {
        if let timing = live.timings.last, !timing.lines.isEmpty {
            Text(timing.lines.joined(separator: "\n"))
                .font(.caption.monospacedDigit())
                .foregroundStyle(Color.cream.opacity(0.85))
                .accessibilityIdentifier("callTimings")
        }
    }

    private func liveCard(_ card: Card) -> some View {
        let action = card.usableActions.first
        return Button {
            if let action { store.perform(action, card: card) }
        } label: {
            VStack(alignment: .leading, spacing: 6) {
                Text(card.title).font(.subheadline.weight(.semibold)).foregroundStyle(Color.ink)
                if let body = card.body, !body.isEmpty {
                    Text(body).font(.subheadline).foregroundStyle(Color.ink2)
                        .multilineTextAlignment(.leading)
                }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(.horizontal, 14).padding(.vertical, 12)
            .background(Color.card, in: RoundedRectangle(cornerRadius: 20, style: .continuous))
            .shadow(color: Color(hex: 0x0A0A14, opacity: 0.35), radius: 20, y: 18)
        }
        .buttonStyle(.plain)
        .disabled(action == nil)
        .accessibilityHint(action?.label ?? "")
    }

    private var sampleCaptions: some View {
        VStack(spacing: 10) {
            Text(photo != nil ? "You showed June a photo" : "You: why does the Mac mini keep going offline?")
                .font(.subheadline).foregroundStyle(Color.cream.opacity(0.85))
            if let reply {
                Text(reply)
                    .serif(24, relativeTo: .title2)
                    .shadow(color: Color(hex: 0x0A0A14, opacity: 0.4), radius: 5, y: 1)
            } else if photo != nil {
                Text("Let me look…")
                    .serif(24, relativeTo: .title2)
                    .shadow(color: Color(hex: 0x0A0A14, opacity: 0.4), radius: 5, y: 1)
            } else {
            Text("It sleeps at night and takes Wi-Fi with it. Want me to turn sleep off? \(Text("Or we can…").foregroundStyle(Color.cream.opacity(0.55)))")
                .serif(24, relativeTo: .title2)
                .shadow(color: Color(hex: 0x0A0A14, opacity: 0.4), radius: 5, y: 1)
            }
        }
        .multilineTextAlignment(.center)
        .accessibilityElement(children: .combine)
    }

    private var wikiCard: some View {
        VStack(alignment: .leading, spacing: 0) {
            HStack {
                Text("From your wiki").font(.caption.weight(.semibold)).foregroundStyle(Color.sageText)
                Spacer()
                Text("Mac mini").font(.caption).foregroundStyle(Color.ink2)
            }
            Text("Dropped off Wi-Fi 6 times last night. Sleep is on after 10 min.")
                .font(.subheadline).foregroundStyle(Color.ink).padding(.top, 6)
            HStack(spacing: 8) {
                Button(sleepOff ? "Sleep is off" : "Turn sleep off") { sleepOff = true }
                    .font(.subheadline.weight(.semibold))
                    .foregroundStyle(Color.cream)
                    .padding(.horizontal, 14)
                    .frame(minHeight: 44)
                    .background(sleepOff ? Color.sageDeep : Color(hex: 0xA9553A), in: Capsule())
                    .animation(.easeInOut(duration: 0.2), value: sleepOff)
                Button("Open page") {}
                    .buttonStyle(PillButtonStyle(height: 44))
            }
            .padding(.top, 6)
        }
        .padding(.horizontal, 14).padding(.vertical, 12)
        .background(Color.card, in: RoundedRectangle(cornerRadius: 20, style: .continuous))
        .shadow(color: Color(hex: 0x0A0A14, opacity: 0.35), radius: 20, y: 18)
    }

    private func photoCard(_ ref: ImageRef) -> some View {
        HStack(alignment: .center, spacing: 12) {
            Button { viewing = ref } label: {
                JuneImage(ref: ref, size: .thumb)
                    .frame(width: 96, height: 72)
                    .clipShape(RoundedRectangle(cornerRadius: 12, style: .continuous))
            }
            .buttonStyle(.plain)
            .accessibilityLabel(ref.alt ?? "Photo")
            .accessibilityHint("Opens the photo")
            VStack(alignment: .leading, spacing: 4) {
                Text("Your photo").font(.caption.weight(.semibold)).foregroundStyle(Color.sageText)
                Text(looking ? "June is looking…" : "June has seen it")
                    .font(.subheadline).foregroundStyle(Color.ink)
            }
            Spacer(minLength: 0)
            Button {
                photo = nil; looking = false; reply = nil
                replyTask?.cancel()
            } label: {
                Image(systemName: "xmark").font(.system(size: 14, weight: .semibold))
                    .foregroundStyle(Color.ink2)
                    .frame(width: 44, height: 44)
            }
            .accessibilityLabel("Remove photo")
        }
        .padding(.horizontal, 12).padding(.vertical, 8)
        .background(Color.card, in: RoundedRectangle(cornerRadius: 20, style: .continuous))
        .shadow(color: Color(hex: 0x0A0A14, opacity: 0.35), radius: 20, y: 18)
        .accessibilityElement(children: .contain)
    }

    private var controls: some View {
        HStack(alignment: .top, spacing: 0) {
            control(symbol: isMuted ? "mic.slash" : "mic", title: isMuted ? "Unmute" : "Mute",
                    on: isMuted, a11y: isMuted ? "Unmute" : "Mute") {
                if let live { live.toggleMute() } else { muted.toggle() }
            }
            control(symbol: "speaker.wave.2", title: "Audio", on: false, a11y: "Audio output") {}
            control(symbol: "camera", title: "Camera", on: uploading, a11y: "Camera") { sources.takePhoto() }
            control(symbol: "captions.bubble", title: "Captions", on: captions, a11y: "Captions") { captions.toggle() }
            control(symbol: "phone.down.fill", title: "End", on: false, a11y: "End call", end: true) { live?.hangUp(); dismiss() }
        }
    }

    private func control(symbol: String, title: String, on: Bool, a11y: String, end: Bool = false,
                         action: @escaping () -> Void) -> some View {
        VStack(spacing: 6) {
            Button(action: action) {
                Image(systemName: symbol)
                    .font(.system(size: 24, weight: .regular))
                    .foregroundStyle(on ? Color.ink : Color.cream)
                    .frame(width: 60, height: 60)
                    .background(end ? Color(hex: 0xB3402E) : (on ? Color.cream : Color.cream.opacity(0.18)), in: Circle())
            }
            .accessibilityLabel(a11y)
            .accessibilityAddTraits(on ? [.isSelected] : [])
            Text(title).font(.caption)
        }
        .frame(maxWidth: .infinity)
    }
}
