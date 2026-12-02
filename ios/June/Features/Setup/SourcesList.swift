import SwiftUI
import UIKit

/// The sources grouped by where they live, with a status chip and a Connect button each.
/// Used in the setup flow and behind Settings > Sources.
struct SourcesList: View {
    @Environment(SetupStore.self) private var setup

    private let groups: [(title: String, host: Source.Host)] = [
        ("Phone", .phone), ("Home server", .server), ("Mac", .mac)
    ]

    /// June is removing what it learned from a source you turned off.
    private var forgetting: Setup.Phase? {
        setup.setup?.phases.first { $0.id == "forgetting" && $0.status != .done }
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            if let phase = forgetting {
                HStack(spacing: 10) {
                    ProgressView()
                    VStack(alignment: .leading, spacing: 2) {
                        Text(phase.label).font(.subheadline.weight(.medium)).foregroundStyle(Color.ink)
                        if let progress = setup.setup?.progress, let total = progress.itemsTotal, total > 0 {
                            Text("\(progress.itemsRead.formatted(.number.locale(Locale(identifier: "en_US")))) of \(total.formatted(.number.locale(Locale(identifier: "en_US"))))")
                                .font(.footnote).foregroundStyle(Color.ink2)
                        }
                    }
                    Spacer(minLength: 0)
                }
                .padding(14)
                .background(Color.card, in: RoundedRectangle(cornerRadius: 14, style: .continuous))
                .accessibilityElement(children: .combine)
            }
            ForEach(groups, id: \.host) { group in
                let sources = (setup.setup?.sources ?? []).filter { $0.where == group.host }
                if !sources.isEmpty {
                    VStack(alignment: .leading, spacing: 8) {
                        Text(group.title.uppercased())
                            .font(.caption.weight(.semibold))
                            .tracking(0.8)
                            .foregroundStyle(Color.ink2)
                            .padding(.leading, 4)
                        PaperCard {
                            VStack(spacing: 0) {
                                ForEach(Array(sources.enumerated()), id: \.element.id) { index, source in
                                    if index > 0 { Divider().overlay(Color.line) }
                                    SourceRow(source: source)
                                }
                            }
                        }
                    }
                }
            }
            if setup.setup == nil {
                if setup.isLoading { ProgressView().frame(maxWidth: .infinity).padding() }
                else { Text("Could not load your sources.").font(.subheadline).foregroundStyle(Color.ink2) }
            }
        }
    }
}

private struct SourceRow: View {
    @Environment(SetupStore.self) private var setup
    let source: Source

    private var comingLater: Bool { source.id == "health" }
    private var busy: Bool { setup.busy.contains(source.id) }
    private var note: String? { setup.notes[source.id] }

    private var buttonTitle: String {
        switch source.status {
        case .on: "Update"
        case .error: "Try again"
        default: "Connect"
        }
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack(alignment: .center, spacing: 10) {
                VStack(alignment: .leading, spacing: 2) {
                    Text(source.name).font(.body.weight(.medium)).foregroundStyle(Color.ink)
                    if source.space == "work" {
                        chip("Work", fill: .chip, text: .ink2)
                    }
                    if let detail = detailLine {
                        Text(detail).font(.footnote).foregroundStyle(Color.ink2)
                    }
                }
                Spacer(minLength: 8)
                if comingLater {
                    chip("Coming later", fill: .chip, text: .ink2)
                } else {
                    chip(statusText, fill: statusFill, text: statusInk)
                }
            }
            if !comingLater {
                HStack(spacing: 10) {
                    Button {
                        Task { await setup.connectAndRun(source) }
                    } label: {
                        HStack(spacing: 6) {
                            if busy { ProgressView().controlSize(.small) }
                            Text(buttonTitle)
                        }
                        .frame(minHeight: 44)
                    }
                    .buttonStyle(PillButtonStyle(fill: source.status == .on ? .paper : .clay,
                                                 foreground: source.status == .on ? .ink : .white, height: 44))
                    .disabled(busy)
                    .accessibilityLabel("\(buttonTitle) \(source.name)")

                    if source.status == .on || source.status == .connecting {
                        Button("Turn off") { Task { await setup.disconnect(source) } }
                            .buttonStyle(.plain)
                            .font(.subheadline)
                            .foregroundStyle(Color.ink2)
                            .frame(minHeight: 44)
                            .disabled(busy)
                            .accessibilityLabel("Turn off \(source.name)")
                    }
                    if setup.denied.contains(source.id) {
                        Button("Open Settings") {
                            if let url = URL(string: UIApplication.openSettingsURLString) { UIApplication.shared.open(url) }
                        }
                        .buttonStyle(.plain)
                        .font(.subheadline.weight(.medium))
                        .foregroundStyle(Color.clayText)
                        .frame(minHeight: 44)
                    }
                }
            }
            if let note {
                Text(note).font(.footnote).foregroundStyle(setup.denied.contains(source.id) ? Color.clayText : Color.ink2)
            }
        }
        .padding(.horizontal, 16)
        .padding(.vertical, 12)
        .accessibilityElement(children: .contain)
    }

    private var detailLine: String? {
        var parts: [String] = []
        if let detail = source.detail { parts.append(detail) }
        if let items = source.items { parts.append("\(items.formatted(.number.locale(Locale(identifier: "en_US")))) items") }
        return parts.isEmpty ? nil : parts.joined(separator: " · ")
    }

    private var statusText: String {
        switch source.status {
        case .on: "On"
        case .connecting: "Connecting"
        case .error: "Needs attention"
        case .off: "Off"
        }
    }

    private var statusFill: Color {
        switch source.status {
        case .on: Color.sage.opacity(0.35)
        case .connecting: Color.ochre.opacity(0.3)
        case .error: Color.clay.opacity(0.18)
        case .off: .chip
        }
    }

    private var statusInk: Color {
        switch source.status {
        case .on: .sageText
        case .connecting: .ochreText
        case .error: .clayText
        case .off: .ink2
        }
    }

    private func chip(_ text: String, fill: Color, text ink: Color) -> some View {
        Text(text)
            .font(.caption.weight(.medium))
            .foregroundStyle(ink)
            .padding(.horizontal, 10)
            .padding(.vertical, 5)
            .background(fill, in: Capsule())
    }
}

/// Settings > Sources.
struct SourcesScreen: View {
    @Environment(SetupStore.self) private var setup

    private var isForgetting: Bool {
        setup.setup?.phases.contains(where: { $0.id == "forgetting" && $0.status != .done }) == true
    }

    var body: some View {
        ScrollView {
            SourcesList().padding(16)
        }
        .background(Color.paper)
        .navigationTitle("Sources")
        .navigationBarTitleDisplayMode(.inline)
        .task { await setup.load() }
        // Forgetting takes a while: check on it until it is done. Keyed on the phase, so it also starts
        // when the person disconnects and forgets while this screen is open.
        .task(id: isForgetting) {
            while !Task.isCancelled, isForgetting {
                try? await Task.sleep(for: .seconds(3))
                if Task.isCancelled { return }
                await setup.loadSetup()
            }
        }
        .alert("Could not finish", isPresented: Binding(get: { setup.errorMessage != nil },
                                                        set: { if !$0 { setup.errorMessage = nil } })) {
            Button("OK", role: .cancel) {}
        } message: { Text(setup.errorMessage ?? "") }
    }
}
