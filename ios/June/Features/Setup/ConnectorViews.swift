import SwiftUI

/// A small pill: "Connected", "Connecting", "Could not connect".
private struct StatusChip: View {
    let text: String
    let fill: Color
    let ink: Color

    var body: some View {
        Text(text)
            .font(.caption.weight(.medium))
            .foregroundStyle(ink)
            .padding(.horizontal, 10)
            .padding(.vertical, 5)
            .background(fill, in: Capsule())
            .fixedSize(horizontal: false, vertical: true)
    }
}

/// One connector: an app or service June can use as you. A suggestion says why June thinks you could use it.
struct ConnectorRow: View {
    enum Style { case suggestion, listed }

    @Environment(SetupStore.self) private var setup
    let source: Source
    var style: Style = .listed
    @State private var confirmingDisconnect = false
    @State private var confirmingSignInAgain = false

    private var busy: Bool { setup.busy.contains(source.id) }
    private var failed: Bool { source.status == .error || setup.failed.contains(source.id) }

    private var chip: (text: String, fill: Color, ink: Color)? {
        if failed { return ("Could not connect", Color.clay.opacity(0.18), .clayText) }
        switch source.status {
        case .on: return ("Connected", Color.sage.opacity(0.35), .sageText)
        case .connecting: return ("Connecting", Color.ochre.opacity(0.3), .ochreText)
        case .off, .error: return nil
        }
    }

    private var connectTitle: String {
        failed || source.status == .connecting ? "Try again" : "Connect"
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            HStack(alignment: .top, spacing: 8) {
                titles.frame(maxWidth: .infinity, alignment: .leading)
                chipView
            }
            // What the last connect said, such as "Start the sign-in again".
            if let note = setup.notes[source.id] {
                Text(note).font(.footnote).foregroundStyle(failed ? Color.clayText : Color.ink2)
            }
            buttons
        }
        .padding(.horizontal, 16)
        .padding(.vertical, 12)
        .frame(maxWidth: .infinity, alignment: .leading)
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("connector_\(source.id)")
        .alert("Sign in again?", isPresented: $confirmingSignInAgain) {
            Button("Sign in again", role: .destructive) { Task { await setup.connectAndRun(source, signInAgain: true) } }
            Button("Cancel", role: .cancel) {}
        } message: {
            Text("\(source.name) is waiting for your OK on Today. Signing in again replaces that.")
        }
        .alert("Disconnect \(source.name)?", isPresented: $confirmingDisconnect) {
            Button("Disconnect", role: .destructive) { Task { await setup.disconnect(source) } }
            Button("Cancel", role: .cancel) {}
        } message: {
            Text("June stops using \(source.name). You can connect it again any time.")
        }
    }

    private var titles: some View {
        VStack(alignment: .leading, spacing: 2) {
            Text(source.name).font(.body.weight(.medium)).foregroundStyle(Color.ink)
            if style == .suggestion, let why = source.why {
                Text(why).font(.subheadline).foregroundStyle(Color.ink)
            }
            if let does = source.does {
                Text(does).font(.footnote).foregroundStyle(Color.ink2)
            }
            if let detail = source.detail {
                Text(detail).font(.footnote).foregroundStyle(Color.ink2)
            }
        }
    }

    @ViewBuilder private var chipView: some View {
        if let chip { StatusChip(text: chip.text, fill: chip.fill, ink: chip.ink) }
    }

    @ViewBuilder private var buttons: some View {
        // A connected one can only be disconnected. One that is not connected can be connected, or tried again.
        let canDisconnect = source.canDisconnect
        ViewThatFits(in: .horizontal) {
            HStack(spacing: 10) { connectButton; disconnectButton(canDisconnect) }
            VStack(alignment: .leading, spacing: 4) { connectButton; disconnectButton(canDisconnect) }
        }
    }

    @ViewBuilder private var connectButton: some View {
        if source.isWaitingForApproval {
            // Signed in and waiting for your OK: a new sign-in would make that approval useless, so it asks first. If the
            // approval is gone (it ran out), this and Disconnect are the way out.
            textButton("Sign in again", label: "Sign in again \(source.name)") { confirmingSignInAgain = true }
        } else if source.status != .on || failed {
            Button {
                Task { await setup.connectAndRun(source) }
            } label: {
                HStack(spacing: 6) {
                    if busy { ProgressView().controlSize(.small) }
                    Text(connectTitle)
                }
                .frame(minHeight: 44)
            }
            .buttonStyle(PillButtonStyle(fill: .clay, foreground: .white, height: 44))
            .disabled(busy)
            .accessibilityLabel("\(connectTitle) \(source.name)")
        }
    }

    @ViewBuilder private func disconnectButton(_ shown: Bool) -> some View {
        if shown { textButton("Disconnect", label: "Disconnect \(source.name)") { confirmingDisconnect = true } }
    }

    /// A quiet text button with a full-size hit area.
    private func textButton(_ title: String, label: String, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            Text(title)
                .font(.subheadline)
                .foregroundStyle(Color.ink2)
                .frame(minHeight: 44)
                .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .disabled(busy)
        .accessibilityLabel(label)
    }
}

/// "More to Connect": every connector the server knows, each with what June does with it.
struct MoreToConnectScreen: View {
    @Environment(SetupStore.self) private var setup
    @Environment(\.dismiss) private var dismiss
    @State private var loading = true

    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(alignment: .leading, spacing: 12) {
                    if let connectors = setup.connectors, !connectors.isEmpty {
                        Text("Sign in to a service and June can use it for you. You can disconnect it any time.")
                            .font(.subheadline).foregroundStyle(Color.ink2)
                            .padding(.horizontal, 4)
                        PaperCard {
                            VStack(spacing: 0) {
                                ForEach(Array(connectors.enumerated()), id: \.element.id) { index, source in
                                    if index > 0 { Divider().overlay(Color.line) }
                                    ConnectorRow(source: source)
                                }
                            }
                        }
                    } else if loading {
                        ProgressView().frame(maxWidth: .infinity).padding()
                    } else {
                        Text("Could not load the list.").font(.subheadline).foregroundStyle(Color.ink2)
                    }
                }
                .padding(16)
            }
            .background(Color.paper)
            .navigationTitle("More to connect")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .confirmationAction) { Button("Done") { dismiss() } }
            }
            .alert(setup.errorTitle ?? "Could not finish", isPresented: Binding(get: { setup.errorMessage != nil },
                                                            set: { if !$0 { setup.errorMessage = nil } })) {
                Button("OK", role: .cancel) {}
            } message: { Text(setup.errorMessage ?? "") }
        }
        .task {
            await setup.loadConnectors(quiet: true)
            loading = false
        }
    }
}
