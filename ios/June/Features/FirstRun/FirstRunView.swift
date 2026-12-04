import SwiftUI
import UIKit

/// "Set up June at home": what to run on the computer, then pair this phone by scanning its code or pasting its link.
/// The steps and the words live in `FirstRunModel` / `FirstRunHelp`, so they are tested without a screen.
struct FirstRunView: View {
    @Environment(AppStore.self) private var store
    @State private var model = FirstRunModel(pair: { _ in nil })
    @State private var copied = false

    var body: some View {
        ZStack {
            PaintingBackground(name: "Sunrise", focus: UnitPoint(x: 0.44, y: 0.5))
            VStack(spacing: 0) {
                ScrollView {
                    PaperCard(radius: 24) {
                        VStack(alignment: .leading, spacing: 14) { content }
                            .padding(20)
                            .frame(maxWidth: .infinity, alignment: .leading)
                    }
                    .padding(.horizontal, 16)
                    .padding(.top, 24)
                    .padding(.bottom, 12)
                }
                .scrollBounceBehavior(.basedOnSize)
                buttons
            }
        }
        .presentationDetents([.large])
        .onAppear { model.pair = { [store] link in await store.firstRunPair(link) } }
        .accessibilityIdentifier("firstRun")
    }

    // MARK: Steps

    @ViewBuilder
    private var content: some View {
        switch model.step {
        case .start:
            title("Set up June at home")
            Text("June runs on a computer at home. Setup takes about five minutes.")
                .font(.body).foregroundStyle(Color.ink2)
            Text("You need a Mac or Linux computer that stays on, and an Anthropic key or a model server for June to use.")
                .font(.body).foregroundStyle(Color.ink2)
        case .install:
            title("Run this on the computer")
            Text("Open Terminal on the computer at home and paste this line.")
                .font(.body).foregroundStyle(Color.ink2)
            Text(FirstRunHelp.installCommand)
                .font(.system(.footnote, design: .monospaced))
                .textSelection(.enabled)
                .padding(12)
                .frame(maxWidth: .infinity, alignment: .leading)
                .background(Color.ink.opacity(0.06), in: RoundedRectangle(cornerRadius: 10))
                .accessibilityLabel("Install command")
                .accessibilityValue(FirstRunHelp.installCommand)
                .accessibilityIdentifier("firstRunCommand")
            HStack(spacing: 10) {
                Button {
                    UIPasteboard.general.string = FirstRunHelp.installCommand
                    copied = true
                } label: {
                    Text(copied ? "Copied" : "Copy").frame(maxWidth: .infinity, minHeight: 44)
                }
                .buttonStyle(PillButtonStyle(fill: .card, foreground: .ink, height: 44))
                .accessibilityIdentifier("firstRunCopy")
                ShareLink(item: FirstRunHelp.installCommand) {
                    Text("Share").frame(maxWidth: .infinity, minHeight: 44)
                }
                .buttonStyle(PillButtonStyle(fill: .card, foreground: .ink, height: 44))
                .accessibilityIdentifier("firstRunShare")
            }
            Text("It installs June and asks a few questions. At the end it shows a QR code and a link.")
                .font(.body).foregroundStyle(Color.ink2)
        case .pair:
            title("Pair this phone")
            if QRScannerView.isAvailable {
                Text("Point the camera at the QR code on the computer.")
                    .font(.body).foregroundStyle(Color.ink2)
                QRScannerView { model.scanned($0) }
                    .frame(height: 240)
                    .clipShape(RoundedRectangle(cornerRadius: 14))
                    .accessibilityLabel("Camera for the QR code")
                    .accessibilityIdentifier("firstRunScanner")
                Text("Or paste the link.").font(.body).foregroundStyle(Color.ink2)
            } else {
                Text("Paste the link the computer showed.").font(.body).foregroundStyle(Color.ink2)
            }
            @Bindable var bound = model
            TextField("Pairing link", text: $bound.pasted)
                .textInputAutocapitalization(.never)
                .autocorrectionDisabled()
                .keyboardType(.URL)
                .submitLabel(.go)
                .onSubmit { model.pasteLink() }
                .padding(12)
                .background(Color.ink.opacity(0.06), in: RoundedRectangle(cornerRadius: 10))
                .accessibilityIdentifier("firstRunLink")
            if let problem = model.pasteProblem {
                Text(problem).font(.footnote).foregroundStyle(Color.red).accessibilityIdentifier("firstRunProblem")
            }
        case .confirm(let link):
            title("Pair with \(link.serverName)?")
            Text("This phone will use that computer for June from now on.")
                .font(.body).foregroundStyle(Color.ink2)
        case .pairing:
            title("Pairing")
            ProgressView().accessibilityLabel("Pairing")
        case .done(let name):
            title("Paired with \(name)")
            Text("June is ready. You can change anything later in Settings.")
                .font(.body).foregroundStyle(Color.ink2)
        case .failed(let note):
            title("Could not pair")
            Text(FirstRunHelp.headline(for: note)).font(.body).foregroundStyle(Color.ink2)
            ForEach(FirstRunHelp.advice(for: note, server: model.triedServer), id: \.self) { line in
                Text(LocalizedStringKey(line)).font(.body).foregroundStyle(Color.ink2)
            }
        }
    }

    private func title(_ text: String) -> some View {
        Text(text)
            .serif(28, relativeTo: .largeTitle)
            .foregroundStyle(Color.ink)
            .accessibilityAddTraits(.isHeader)
    }

    // MARK: Buttons

    private var buttons: some View {
        VStack(spacing: 8) {
            switch model.step {
            case .start:
                primary("Start", id: "firstRunStart") { model.next() }
                secondary("Not now", id: "firstRunClose") { store.showFirstRun = false }
            case .install:
                primary("Next", id: "firstRunNext") { model.next() }
                secondary("Back", id: "firstRunBack") { model.back() }
            case .pair:
                primary("Use link", id: "firstRunUseLink") { model.pasteLink() }
                secondary("Back", id: "firstRunBack") { model.back() }
            case .confirm:
                primary("Pair", id: "firstRunPair") { Task { await model.confirm() } }
                secondary("Cancel", id: "firstRunCancel") { model.cancelConfirmation() }
            case .pairing:
                EmptyView()
            case .done:
                primary("Done", id: "firstRunDone") { store.showFirstRun = false }
            case .failed:
                primary("Try again", id: "firstRunRetry") { model.back() }
                secondary("Close", id: "firstRunClose") { store.showFirstRun = false }
            }
        }
        .padding(.horizontal, 16)
        .padding(.bottom, 12)
    }

    private func primary(_ label: String, id: String, action: @escaping () -> Void) -> some View {
        Button(action: action) { Text(label).frame(maxWidth: .infinity, minHeight: 44) }
            .buttonStyle(PillButtonStyle(fill: .clay, foreground: .white, height: 48))
            .accessibilityIdentifier(id)
    }

    private func secondary(_ label: String, id: String, action: @escaping () -> Void) -> some View {
        Button(action: action) { Text(label).frame(maxWidth: .infinity, minHeight: 44) }
            .buttonStyle(PillButtonStyle(fill: .card, foreground: .ink, height: 48))
            .accessibilityIdentifier(id)
    }
}
