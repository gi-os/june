import SwiftUI

/// What June Did: everything she changed, on her own or after you asked, newest first, with Undo.
/// Pushed inside Settings, or wrapped in `ActivitySheet` when a link opens it.
struct ActivityView: View {
    @Environment(AppStore.self) private var store
    @Environment(ActivityStore.self) private var activity
    @State private var asking: Activity?

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 22) {
                if activity.items.isEmpty {
                    emptyState
                } else {
                    ForEach(ActivityDay.group(activity.items)) { day in
                        VStack(alignment: .leading, spacing: 10) {
                            Text(day.title()).font(.footnote.weight(.semibold)).foregroundStyle(Color.ink2)
                                .accessibilityAddTraits(.isHeader)
                            ForEach(day.items) { item in
                                ActivityRow(item: item, undoing: activity.undoing.contains(item.id),
                                            notice: activity.notices[item.id]) { ask(item) }
                            }
                        }
                    }
                    footer
                }
            }
            .padding(20)
        }
        .background(Color.paper.ignoresSafeArea())
        .navigationTitle("What June Did")
        .navigationBarTitleDisplayMode(.inline)
        .task(id: store.apiVersion) { await activity.load() }
        .refreshable { await activity.load() }
        .confirmationDialog(asking?.undo?.label ?? "Undo", isPresented: Binding(get: { asking != nil }, set: { if !$0 { asking = nil } }),
                            titleVisibility: .visible, presenting: asking) { item in
            Button(item.undo?.label ?? "Undo", role: .destructive) { Task { await activity.undo(item) } }
            Button("Cancel", role: .cancel) {}
        } message: { item in
            Text(item.title)
        }
    }

    /// Undo goes straight through, except for labels that take something away: those ask first.
    private func ask(_ item: Activity) {
        guard let undo = item.undo else { return }
        if undo.isDestructive { asking = item } else { Task { await activity.undo(item) } }
    }

    @ViewBuilder private var emptyState: some View {
        if let error = activity.loadError {
            VStack(spacing: 12) {
                Text(error).font(.subheadline).foregroundStyle(Color.ink2).multilineTextAlignment(.center)
                Button("Try again") { Task { await activity.load() } }
                    .buttonStyle(PillButtonStyle(height: 44))
            }
            .frame(maxWidth: .infinity).padding(.top, 40)
        } else if activity.hasLoaded {
            VStack(spacing: 6) {
                Text("Nothing yet").serif(22, relativeTo: .title3).foregroundStyle(Color.ink)
                Text("When June changes something, it shows up here.")
                    .font(.subheadline).foregroundStyle(Color.ink2).multilineTextAlignment(.center)
            }
            .frame(maxWidth: .infinity).padding(.top, 40)
            .accessibilityElement(children: .combine)
        } else {
            ProgressView().frame(maxWidth: .infinity).padding(.top, 40)
        }
    }

    @ViewBuilder private var footer: some View {
        if activity.more {
            Button {
                Task { await activity.loadMore() }
            } label: {
                if activity.isLoadingMore { ProgressView() } else { Text("Show more").frame(maxWidth: .infinity) }
            }
            .buttonStyle(PillButtonStyle(height: 44))
            .disabled(activity.isLoadingMore)
            .accessibilityIdentifier("activityMore")
        }
        if let error = activity.loadError {
            Text(error).font(.footnote).foregroundStyle(Color.clayText)
        }
    }
}

private struct ActivityRow: View {
    let item: Activity
    let undoing: Bool
    let notice: String?
    let onUndo: () -> Void

    var body: some View {
        PaperCard(radius: 16) {
            HStack(alignment: .top, spacing: 12) {
                Image(systemName: item.kind.symbol)
                    .font(.system(size: 15, weight: .regular))
                    .foregroundStyle(Color.ink2)
                    .frame(width: 34, height: 34)
                    .background(Color.chip, in: Circle())
                    .accessibilityHidden(true)
                VStack(alignment: .leading, spacing: 6) {
                    text
                    footer
                }
                .frame(maxWidth: .infinity, alignment: .leading)
            }
            .padding(14)
        }
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("activity-\(item.id)")
    }

    private var text: some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(item.title).font(.body.weight(.semibold)).foregroundStyle(item.isUndone ? Color.ink2 : Color.ink)
            if let detail = item.detail { Text(detail).font(.subheadline).foregroundStyle(Color.ink3) }
            if let why = item.why { Text(why).font(.footnote).foregroundStyle(Color.ink2) }
            HStack(spacing: 8) {
                Text(item.at.formatted(date: .omitted, time: .shortened)).font(.footnote).foregroundStyle(Color.ink2)
                if item.onHerOwn {
                    Text("On her own")
                        .font(.caption2.weight(.semibold)).foregroundStyle(Color.ink3)
                        .padding(.horizontal, 8).padding(.vertical, 2)
                        .background(Color.chip, in: Capsule())
                }
            }
        }
        .accessibilityElement(children: .combine)
    }

    @ViewBuilder private var footer: some View {
        if let undone = item.undoneAt {
            Label("Undone at \(undone.formatted(date: .omitted, time: .shortened))", systemImage: "arrow.uturn.backward")
                .font(.footnote.weight(.medium)).foregroundStyle(Color.sageText)
                .accessibilityIdentifier("undone-\(item.id)")
        } else if let undo = item.undo {
            VStack(alignment: .leading, spacing: 6) {
                HStack(spacing: 10) {
                    Button(action: onUndo) {
                        if undoing { ProgressView().frame(minWidth: 40) } else { Text(undo.label) }
                    }
                    .buttonStyle(PillButtonStyle(height: 44))
                    .disabled(undoing)
                    .accessibilityLabel("\(undo.label) \(item.title)")
                    .accessibilityIdentifier("undo-\(item.id)")
                    if let until = undo.until {
                        Text("Until \(until.formatted(.dateTime.weekday(.abbreviated).hour().minute()))")
                            .font(.footnote).foregroundStyle(Color.ink2)
                    }
                }
                if let notice { Text(notice).font(.footnote).foregroundStyle(Color.clayText) }
            }
        } else if let notice {
            Text(notice).font(.footnote).foregroundStyle(Color.clayText)
                .accessibilityIdentifier("notice-\(item.id)")
        }
    }
}

extension Activity.Kind {
    var symbol: String {
        switch self {
        case .made: "plus"
        case .changed: "pencil"
        case .removed: "trash"
        case .sent: "paperplane"
        case .filed: "tray.full"
        case .scheduled: "calendar.badge.clock"
        case .connected: "link"
        case .remembered: "bookmark"
        case .ran: "play"
        case .bought: "bag"
        case .other: "circle"
        }
    }
}

/// What June Did as a sheet of its own, for `june://activity` and the recap card.
struct ActivitySheet: View {
    @Environment(\.dismiss) private var dismiss

    var body: some View {
        NavigationStack {
            ActivityView()
                .toolbar {
                    ToolbarItem(placement: .topBarTrailing) { Button("Done") { dismiss() }.frame(minHeight: 44) }
                }
        }
        .presentationDetents([.large])
        .presentationDragIndicator(.visible)
    }
}
