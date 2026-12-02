import SwiftUI

/// Your reminders, read on the phone: Today, Scheduled and each list, with a checkbox per reminder.
/// Ticking one marks it done in the Reminders app and tells June.
struct RemindersView: View {
    @Environment(RemindersStore.self) private var reminders
    @Environment(\.dismiss) private var dismiss
    @Environment(\.closeDetail) private var closeDetail
    @Environment(\.scenePhase) private var scenePhase

    var body: some View {
        NavigationStack {
            ScrollView {
                VStack(alignment: .leading, spacing: 16) {
                    content
                }
                .padding(20)
            }
            .background(Color.paper.ignoresSafeArea())
            .navigationTitle("Reminders")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .topBarTrailing) {
                    Button("Done") { if let closeDetail { closeDetail() } else { dismiss() } }.frame(minHeight: 44)
                }
            }
            .task { await reminders.load() }
            .refreshable { await reminders.load() }
            // Phone tasks changed the Reminders app, or you came back from it.
            .onReceive(NotificationCenter.default.publisher(for: .juneRemindersChanged)) { _ in
                Task { await reminders.load() }
            }
            .onChange(of: scenePhase) { _, phase in
                if phase == .active { Task { await reminders.load() } }
            }
        }
        .presentationDetents([.large])
        .presentationDragIndicator(.visible)
    }

    @ViewBuilder private var content: some View {
        if !reminders.hasLoaded {
            ProgressView().frame(maxWidth: .infinity).padding(.top, 40)
        } else if reminders.access == .notAsked {
            notice("June can show your reminders here, and check them off.", button: "Allow access") {
                Task { await reminders.allowAccess() }
            }
        } else if reminders.access == .denied {
            notice("Reminders access is off. Turn it on in Settings.", button: "Open Settings") {
                if let url = URL(string: UIApplication.openSettingsURLString) { UIApplication.shared.open(url) }
            }
        } else {
            filters
            if let error = reminders.errorMessage {
                Text(error).font(.footnote).foregroundStyle(Color.clayText)
            }
            rows
        }
    }

    private func notice(_ text: String, button: String, action: @escaping () -> Void) -> some View {
        VStack(spacing: 12) {
            Text(text).font(.subheadline).foregroundStyle(Color.ink2).multilineTextAlignment(.center)
            Button(button, action: action).buttonStyle(PillButtonStyle(height: 44))
        }
        .frame(maxWidth: .infinity).padding(.top, 40)
    }

    // MARK: Filters

    private var choices: [(filter: ReminderFilter, title: String)] {
        [(.today, "Today"), (.scheduled, "Scheduled")] + reminders.lists.map { (.list($0.id), $0.title) }
    }

    private var filters: some View {
        ScrollView(.horizontal, showsIndicators: false) {
            HStack(spacing: 8) {
                ForEach(choices, id: \.filter) { choice in
                    let selected = reminders.filter == choice.filter
                    Button { reminders.filter = choice.filter } label: {
                        HStack(spacing: 6) {
                            Text(choice.title)
                            Text("\(reminders.remaining(choice.filter))")
                                .foregroundStyle(selected ? Color.cream.opacity(0.85) : Color.ink2)
                        }
                        .font(.subheadline.weight(.medium))
                        .foregroundStyle(selected ? Color.cream : Color.ink)
                        .padding(.horizontal, 14)
                        .frame(minHeight: 44)
                        .background(selected ? Color.ink : Color.card, in: Capsule())
                        .overlay(Capsule().stroke(Color.line, lineWidth: 1))
                        .contentShape(Capsule())
                    }
                    .buttonStyle(.plain)
                    .accessibilityElement(children: .ignore)
                    .accessibilityIdentifier("reminderFilter_\(choice.title)")
                    .accessibilityLabel(choice.title)
                    .accessibilityValue("\(reminders.remaining(choice.filter))")
                    .accessibilityAddTraits(selected ? [.isButton, .isSelected] : .isButton)
                }
            }
        }
        .scrollClipDisabled()
    }

    // MARK: Reminders

    private var emptyText: String {
        switch reminders.filter {
        case .today: "Nothing due today."
        case .scheduled: "Nothing scheduled."
        case .list: "No reminders in this list."
        }
    }

    @ViewBuilder private var rows: some View {
        let list = reminders.shown(reminders.filter)
        if list.isEmpty {
            Text(emptyText)
                .font(.subheadline).foregroundStyle(Color.ink2)
                .frame(maxWidth: .infinity).padding(.top, 24)
        } else {
            VStack(spacing: 0) {
                ForEach(list) { item in
                    ReminderRow(item: item, showsList: showsList)
                    if item.id != list.last?.id { Divider() }
                }
            }
        }
    }

    /// Today and Scheduled mix lists, so each reminder names its own.
    private var showsList: Bool {
        if case .list = reminders.filter { false } else { true }
    }
}

private struct ReminderRow: View {
    @Environment(RemindersStore.self) private var reminders
    let item: ReminderItem
    let showsList: Bool

    private var done: Bool { reminders.isTicked(item) }

    private var detail: String {
        var parts: [String] = []
        if let due = item.due { parts.append(ReminderDueText.text(due)) }
        if showsList { parts.append(item.list) }
        return parts.joined(separator: " · ")
    }

    private var overdue: Bool { item.due.map { ReminderDueText.isOverdue($0) } ?? false }

    var body: some View {
        HStack(alignment: .top, spacing: 8) {
            Button { Task { await reminders.complete(item) } } label: {
                Image(systemName: done ? "checkmark.circle.fill" : "circle")
                    .font(.system(size: 24))
                    .foregroundStyle(done ? Color.sageText : Color.ink2)
                    .frame(width: 44, height: 44)
                    .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .disabled(done)
            .accessibilityLabel("Mark \(item.title) done")
            .accessibilityValue(done ? "Done" : "Not done")

            VStack(alignment: .leading, spacing: 2) {
                Text(item.title)
                    .font(.body).foregroundStyle(done ? Color.ink2 : Color.ink)
                    .strikethrough(done)
                if !detail.isEmpty {
                    Text(detail).font(.footnote).foregroundStyle(overdue && !done ? Color.clayText : Color.ink2)
                }
            }
            .padding(.vertical, 10)
            .frame(maxWidth: .infinity, alignment: .leading)
            .accessibilityElement(children: .combine)
        }
        .frame(minHeight: 52)
    }
}
