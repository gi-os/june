import SwiftUI

/// Desk, left page: your tasks and a way to start one.
struct DeskListView: View {
    @Environment(AppStore.self) private var store
    @Environment(DeskStore.self) private var desk
    @State private var creating = false
    @State private var headerHeight: CGFloat = 0

    var body: some View {
        ZStack {
            // Water Lilies, as `docs/design.md` says, with the same light wash and header scrim as the Map.
            PaintingBackground(name: "WaterLilies", focus: UnitPoint(x: 0.5, y: 0.6))
            Color.paper.opacity(0.35).ignoresSafeArea().allowsHitTesting(false)
            EdgeScrim(height: headerHeight + 4)
            VStack(alignment: .leading, spacing: 0) {
                header.readHeight($headerHeight)
                if desk.tasks.isEmpty {
                    empty
                } else {
                    ScrollView {
                        LazyVStack(spacing: 10) {
                            ForEach(desk.tasks) { task in row(task) }
                        }
                        .padding(.horizontal, 20)
                        .padding(.vertical, 12)
                    }
                    .scrollIndicators(.hidden)
                }
            }
        }
        .task(id: store.apiVersion) { await desk.load() }
        .toolbarBackground(.hidden, for: .navigationBar)
        .navigationBarTitleDisplayMode(.inline)
        .sheet(isPresented: $creating) { NewTaskSheet() }
    }

    private var header: some View {
        HStack(alignment: .firstTextBaseline, spacing: 10) {
            VStack(alignment: .leading, spacing: 6) {
                Text("Desk").serif(36, relativeTo: .largeTitle).accessibilityAddTraits(.isHeader)
                Text("Tasks June is working on for you")
                    .font(.footnote).foregroundStyle(Color.ink3)
            }
            Spacer()
            // Desk only shows on the wide layout, where the tab bar floats over this page's top corner (the iPad),
            // so the button sits in the header and not in the toolbar slot under the bar.
            Button { creating = true } label: {
                Image(systemName: "plus").font(.title3).frame(minWidth: 44, minHeight: 44)
            }
            .accessibilityLabel("New task")
        }
        .padding(.horizontal, 20)
        .padding(.top, 6)
    }

    private var empty: some View {
        VStack(spacing: 8) {
            Spacer()
            Text(desk.isLoading ? "Loading" : (desk.errorMessage ?? "No tasks yet. Tap the plus button to give June one."))
                .font(.subheadline).foregroundStyle(Color.ink2)
                .padding(.horizontal, 16).padding(.vertical, 12)
                .background(Color.card, in: RoundedRectangle(cornerRadius: 16, style: .continuous))
                .overlay(RoundedRectangle(cornerRadius: 16, style: .continuous).stroke(Color.line, lineWidth: 1))
                .padding(.horizontal, 20)
            Spacer()
        }
        .frame(maxWidth: .infinity)
    }

    private func row(_ task: DeskTask) -> some View {
        let selected = store.deskTaskID == task.id
        let agent = desk.agent(task.agentId)?.name ?? "June"
        return Button {
            store.proposalRoute = nil; store.draftRoute = nil; store.wikiRoute = nil; store.moneyRoute = false
            store.deskTaskID = task.id
        } label: {
            HStack(spacing: 12) {
                StatusDot(status: task.status)
                VStack(alignment: .leading, spacing: 3) {
                    Text(task.title).font(.subheadline.weight(.semibold)).foregroundStyle(Color.ink)
                        .multilineTextAlignment(.leading)
                    Text("\(agent) · \(task.waitsInBrowser ? "Needs you in the browser" : task.status.label)")
                        .font(.caption).foregroundStyle(Color.ink2)
                }
                Spacer(minLength: 0)
            }
            .padding(.horizontal, 14).padding(.vertical, 10)
            .frame(minHeight: 56)
            .background(selected ? Color.chip : Color.card, in: RoundedRectangle(cornerRadius: 16, style: .continuous))
            .overlay(RoundedRectangle(cornerRadius: 16, style: .continuous).stroke(selected ? Color.clay : Color.line, lineWidth: 1))
            .contentShape(RoundedRectangle(cornerRadius: 16, style: .continuous))
        }
        .buttonStyle(.plain)
        .accessibilityElement(children: .combine)
        .accessibilityAddTraits(selected ? [.isSelected] : [])
        .accessibilityHint("Opens the task")
    }
}

extension DeskTask.Status {
    var label: String {
        switch self {
        case .working: "Working"
        case .needsYou: "Needs your OK"
        case .done: "Done"
        case .failed: "Failed"
        }
    }

    var color: Color {
        switch self {
        case .working: .mist
        case .needsYou: .ochre
        case .done: .sage
        case .failed: .clay
        }
    }
}

extension DeskTask {
    /// Waiting for you in June's browser: a task that parks there for a person check instead of giving up.
    var waitsInBrowser: Bool { status == .needsYou && waitingFor == "browser" }

    /// A time as a clock reads it: "8:00 AM", and "Fri 8:00 AM" when that is not today. For when a waiting task stops.
    static func clock(_ date: Date, now: Date = .now, calendar: Calendar = .current, locale: Locale = .current,
                      timeZone: TimeZone = .current) -> String {
        var cal = calendar
        cal.timeZone = timeZone
        let time = date.formatted(Date.FormatStyle(date: .omitted, time: .shortened, locale: locale, calendar: cal, timeZone: timeZone))
        if cal.isDate(date, inSameDayAs: now) { return time }
        let weekday = date.formatted(Date.FormatStyle(locale: locale, calendar: cal, timeZone: timeZone).weekday(.abbreviated))
        return "\(weekday) \(time)"
    }
}

struct StatusDot: View {
    let status: DeskTask.Status
    var body: some View {
        Circle().fill(status.color).frame(width: 12, height: 12).accessibilityHidden(true)
    }
}

/// Starts a task: a title, who runs it and what to do.
struct NewTaskSheet: View {
    @Environment(AppStore.self) private var store
    @Environment(DeskStore.self) private var desk
    @Environment(\.dismiss) private var dismiss
    @State private var title = ""
    @State private var prompt = ""
    @State private var agentId = ""
    @State private var sending = false

    private var ready: [Agent] { desk.agents.filter(\.ready) }
    private var canStart: Bool {
        !title.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty && !agentId.isEmpty && !sending
    }

    var body: some View {
        NavigationStack {
            SheetForm {
                Section {
                    TextField("Title", text: $title)
                        .frame(minHeight: 44)
                    Picker("Agent", selection: $agentId) {
                        ForEach(ready) { agent in
                            Text("\(agent.name) · \(agent.where == .cloud ? "Cloud" : "At home")").tag(agent.id)
                        }
                    }
                    .frame(minHeight: 44)
                }
                Section("What to do") {
                    TextEditor(text: $prompt).frame(minHeight: 120)
                }
                if let message = desk.errorMessage {
                    Section { Text(message).foregroundStyle(Color.clayText) }
                }
            }
            .navigationTitle("New task")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .topBarLeading) { Button("Cancel") { dismiss() }.frame(minHeight: 44) }
                ToolbarItem(placement: .topBarTrailing) {
                    Button("Start") { start() }.disabled(!canStart).frame(minHeight: 44)
                }
            }
            .onAppear { if agentId.isEmpty { agentId = ready.first?.id ?? "" } }
            .onChange(of: desk.agents) { if agentId.isEmpty { agentId = ready.first?.id ?? "" } }
        }
    }

    private func start() {
        sending = true
        Task {
            let task = await desk.create(title: title.trimmingCharacters(in: .whitespacesAndNewlines),
                                         agentId: agentId, prompt: prompt)
            sending = false
            if let task {
                store.proposalRoute = nil; store.draftRoute = nil; store.wikiRoute = nil; store.moneyRoute = false
                store.deskTaskID = task.id
                dismiss()
            }
        }
    }
}
