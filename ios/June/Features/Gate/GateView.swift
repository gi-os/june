import SwiftUI

/// June's gate: whether she is acting, what she spent today, and the way into devices and autonomy (contract 0.10).
struct GateView: View {
    @Environment(GateStore.self) private var gate

    var body: some View {
        SheetForm {
            if let current = gate.gate {
                statusSection(current)
                if let count = current.unsignedApprovers, count > 0 { unsignedSection(count) }
                limitsSection(current)
            } else if gate.isLoading {
                Section { ProgressView().frame(maxWidth: .infinity) }
            }
            Section {
                NavigationLink("Devices") { DevicesView() }
                    .frame(minHeight: 44)
                    .accessibilityIdentifier("openDevices")
                if gate.autonomyAvailable != false {
                    NavigationLink("What June may do on her own") { AutonomyView() }
                        .frame(minHeight: 44)
                        .accessibilityIdentifier("openAutonomy")
                }
            }
            if let message = gate.errorMessage {
                Section { Text(message).foregroundStyle(Color.clayText).accessibilityIdentifier("gateError") }
            }
        }
        .navigationTitle("Safety")
        .navigationBarTitleDisplayMode(.inline)
        .task { await gate.load() }
        .refreshable { await gate.load() }
    }

    @ViewBuilder
    private func statusSection(_ current: Gate) -> some View {
        Section {
            Label(current.paused ? "June is paused" : "June is working",
                  systemImage: current.paused ? "pause.circle.fill" : "checkmark.circle.fill")
                .font(.headline)
                .foregroundStyle(current.paused ? Color.clayText : Color.sageText)
                .frame(minHeight: 44, alignment: .leading)
                .accessibilityIdentifier("gateStatus")
            if current.paused, let line = GateText.pausedLine(current) {
                Text(line).foregroundStyle(Color.ink3)
            }
            if current.hasProblem, let problem = current.problem {
                Label(problem, systemImage: "exclamationmark.triangle")
                    .foregroundStyle(Color.clayText)
                    .accessibilityIdentifier("gateProblem")
            }
            if gate.canPause == false {
                // This server has the gate but no pause or resume: nothing to press.
                EmptyView()
            } else if current.paused {
                Button {
                    Task { await gate.resume() }
                } label: {
                    HStack {
                        Text("Resume")
                        if gate.working.contains("resume") { Spacer(); ProgressView() }
                    }
                }
                .frame(minHeight: 44)
                .disabled(current.hasProblem || gate.working.contains("resume"))
                .accessibilityIdentifier("resumeJune")
            } else {
                Button(role: .destructive) {
                    Task { await gate.pause() }
                } label: {
                    HStack {
                        Text("Pause June")
                        if gate.working.contains("pause") { Spacer(); ProgressView() }
                    }
                }
                .frame(minHeight: 44)
                .disabled(gate.working.contains("pause"))
                .accessibilityIdentifier("pauseJune")
            }
        } footer: {
            if gate.canPause == false {
                if current.paused { Text("June will not act until she is resumed on the server. Chat and reading still work.") }
            } else {
                Text(GateText.pauseFooter(paused: current.paused))
            }
        }
    }

    private func unsignedSection(_ count: Int) -> some View {
        Section {
            Label(GateText.unsignedLine(count), systemImage: "exclamationmark.shield")
                .foregroundStyle(Color.ochreText)
                .accessibilityIdentifier("unsignedApprovers")
        }
    }

    @ViewBuilder
    private func limitsSection(_ current: Gate) -> some View {
        let rows = GateText.limitRows(current)
        if !rows.isEmpty {
            Section("Today") {
                ForEach(rows, id: \.label) { row in
                    LabeledContent(row.label, value: row.value)
                        .accessibilityElement(children: .combine)
                }
            }
        }
    }
}

/// Words for the gate screens, kept apart so they can be tested.
enum GateText {
    /// "Paused from iPhone, 5 minutes ago. Reason." Nil when there is nothing to say.
    static func pausedLine(_ gate: Gate, now: Date = .now) -> String? {
        var parts: [String] = []
        if let by = gate.by, !by.isEmpty {
            parts.append(by == "server" ? "Paused from the server" : by == "June" ? "June paused herself" : "Paused from \(by)")
        }
        if let since = gate.since { parts.append(relative(since, now: now)) }
        var line = parts.joined(separator: ", ")
        if let why = gate.why, !why.isEmpty { line += (line.isEmpty ? "" : ". ") + why }
        return line.isEmpty ? nil : line
    }

    /// Under the pause button: what pausing and resuming do.
    static func pauseFooter(paused: Bool, biometry: Biometry = .current) -> String {
        paused ? "June will not act until you resume. Chat and reading still work."
               : "Pausing stops June at once. Resuming asks for \(biometry.name)."
    }

    /// Devices that approve without checking it is you. The word is this device's own: the app cannot know another one's.
    static func unsignedLine(_ count: Int, biometry: Biometry = .current) -> String {
        count == 1 ? "1 device can approve without \(biometry.name). Update June on it."
                   : "\(count) devices can approve without \(biometry.name). Update June on them."
    }

    struct Row { var label: String; var value: String }

    static func limitRows(_ gate: Gate, biometry: Biometry = .current) -> [Row] {
        var rows: [Row] = []
        if let spent = gate.spentToday { rows.append(.init(label: "Spent today", value: spent.formatted)) }
        if let cap = gate.caps?.perDay { rows.append(.init(label: "Daily limit", value: cap.formatted)) }
        if let cap = gate.caps?.perPurchase { rows.append(.init(label: "Per purchase", value: cap.formatted)) }
        if let on = gate.signedOnly { rows.append(.init(label: AutonomyText.signedOnlyTitle(biometry), value: on ? "On" : "Off")) }
        if let entries = gate.log?.entries { rows.append(.init(label: "Decisions logged", value: entries.formatted())) }
        return rows
    }

    static func relative(_ date: Date, now: Date = .now, locale: Locale = .autoupdatingCurrent) -> String {
        let f = RelativeDateTimeFormatter()
        f.locale = locale
        f.unitsStyle = .full
        return f.localizedString(for: date, relativeTo: now)
    }
}

/// Where a link to the gate or Autonomy goes.
enum GateRoute: Equatable, Hashable {
    case gate, autonomy

    enum Screen: Equatable { case loading, gate, autonomy, nothing }

    /// What to show, from what the server has answered so far. `june://gate` on a server with no gate opens Autonomy.
    func screen(gateAvailable: Bool?, autonomyAvailable: Bool?) -> Screen {
        switch self {
        case .gate:
            if gateAvailable == true { return .gate }
            if gateAvailable == nil { return .loading }
            return autonomyAvailable == true ? .autonomy : (autonomyAvailable == nil ? .loading : .nothing)
        case .autonomy:
            if autonomyAvailable == true { return .autonomy }
            return autonomyAvailable == nil ? .loading : .nothing
        }
    }
}

/// A sheet over whatever is showing, for a `june://gate` or `june://settings/autonomy` link.
struct GateRouteSheet: View {
    @Environment(GateStore.self) private var gate
    @Environment(\.dismiss) private var dismiss
    let route: GateRoute

    var body: some View {
        NavigationStack {
            content
                .toolbar {
                    ToolbarItem(placement: .topBarTrailing) { Button("Done") { dismiss() }.frame(minHeight: 44) }
                }
        }
        .task { await gate.load() }
    }

    @ViewBuilder
    private var content: some View {
        switch route.screen(gateAvailable: gate.available, autonomyAvailable: gate.autonomyAvailable) {
        case .gate: GateView()
        case .autonomy: AutonomyView()
        case .loading:
            if !gate.isLoading, let message = gate.errorMessage {
                Text(message).foregroundStyle(Color.clayText).frame(maxWidth: .infinity, maxHeight: .infinity)
            } else {
                ProgressView().frame(maxWidth: .infinity, maxHeight: .infinity)
            }
        case .nothing:
            Text("This server does not have that.")
                .foregroundStyle(Color.ink3)
                .frame(maxWidth: .infinity, maxHeight: .infinity)
        }
    }
}
