import SwiftUI

struct CallView: View {
    @Environment(\.dismiss) private var dismiss
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @State private var muted = false
    @State private var captions = true
    @State private var sleepOff = false
    @State private var started = Date.now

    var body: some View {
        ZStack {
            PaintingBackground(name: "SettingSun", focus: UnitPoint(x: 0.14, y: 0.5))
            Color(hex: 0x121420, opacity: 0.4).ignoresSafeArea()
            LinearGradient(colors: [Color(hex: 0x0E1016, opacity: 0.7), .clear], startPoint: .bottom, endPoint: .top)
                .frame(height: 320)
                .frame(maxHeight: .infinity, alignment: .bottom)
                .ignoresSafeArea()

            VStack(spacing: 0) {
                topBar
                ScrollView {
                    VStack(spacing: 0) {
                        pebbleStage.frame(height: 300)
                        Text(muted ? "MUTED" : "JUNE IS TALKING")
                            .font(.caption.weight(.semibold)).tracking(1)
                            .padding(.top, 4)
                        if captions { captionBlock.padding(.top, 22) }
                    }
                    .padding(.horizontal, 24)
                }
                .scrollIndicators(.hidden)
                wikiCard.padding(.horizontal, 20).padding(.bottom, 16)
                controls.padding(.horizontal, 16).padding(.bottom, 8)
            }
        }
        .foregroundStyle(Color.cream)
        .preferredColorScheme(.dark)
    }

    private var topBar: some View {
        HStack(spacing: 10) {
            Text("june").serif(26, relativeTo: .title2)
            TimelineView(.periodic(from: started, by: 1)) { context in
                let secs = max(0, Int(context.date.timeIntervalSince(started)))
                Text(String(format: "%d:%02d", secs / 60, secs % 60))
                    .font(.subheadline.weight(.medium)).monospacedDigit()
            }
            .accessibilityLabel("Call time")
            Spacer()
            Label("Private · on the Z13", systemImage: "lock")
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
            BreathingPebble(pebble: .clay, width: 170, height: 150, active: !muted)
                .shadow(color: Color(hex: 0x0A0A14, opacity: 0.2), radius: 20, y: 16)
        }
        .frame(maxWidth: .infinity)
    }

    private var captionBlock: some View {
        VStack(spacing: 10) {
            Text("You: why does the Mac mini keep going offline?")
                .font(.subheadline).foregroundStyle(Color.cream.opacity(0.85))
            Text("It sleeps at night and takes Wi-Fi with it. Want me to turn sleep off? \(Text("Or we can…").foregroundStyle(Color.cream.opacity(0.55)))")
                .serif(24, relativeTo: .title2)
                .shadow(color: Color(hex: 0x0A0A14, opacity: 0.4), radius: 5, y: 1)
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

    private var controls: some View {
        HStack(alignment: .top) {
            control(symbol: muted ? "mic.slash" : "mic", title: muted ? "Unmute" : "Mute",
                    on: muted, a11y: muted ? "Unmute" : "Mute") { muted.toggle() }
            control(symbol: "speaker.wave.2", title: "Audio", on: false, a11y: "Audio output") {}
            control(symbol: "captions.bubble", title: "Captions", on: captions, a11y: "Captions") { captions.toggle() }
            control(symbol: "phone.down.fill", title: "End", on: false, a11y: "End call", end: true) { dismiss() }
        }
    }

    private func control(symbol: String, title: String, on: Bool, a11y: String, end: Bool = false,
                         action: @escaping () -> Void) -> some View {
        VStack(spacing: 6) {
            Button(action: action) {
                Image(systemName: symbol)
                    .font(.system(size: 24, weight: .regular))
                    .foregroundStyle(on ? Color.ink : Color.cream)
                    .frame(width: 64, height: 64)
                    .background(end ? Color(hex: 0xB3402E) : (on ? Color.cream : Color.cream.opacity(0.18)), in: Circle())
            }
            .accessibilityLabel(a11y)
            .accessibilityAddTraits(on ? [.isSelected] : [])
            Text(title).font(.caption)
        }
        .frame(maxWidth: .infinity)
    }
}
