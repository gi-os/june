import SwiftUI

/// Desk, right page: the thread of one task, its approvals and the changes it made.
struct DeskTaskView: View {
    let taskID: String

    @Environment(DeskStore.self) private var desk

    var body: some View {
        let thread = desk.thread(taskID)
        let task = desk.task(taskID)
        let waiting = thread.status == .needsYou
        // The stream says what it waits for as soon as it plays; the list may know before that.
        let inBrowser = waiting && (thread.waitingFor ?? task?.waitingFor) == "browser"
        let stops = (thread.until ?? task?.until).map { DeskTask.clock($0) }
        ScrollView {
            VStack(alignment: .leading, spacing: 14) {
                VStack(alignment: .leading, spacing: 6) {
                    Text(task?.title ?? "Task").serif(28, relativeTo: .title).foregroundStyle(Color.ink)
                        .accessibilityAddTraits(.isHeader)
                    HStack(spacing: 8) {
                        StatusDot(status: thread.status)
                        Text(thread.status.label).font(.subheadline).foregroundStyle(Color.ink2)
                    }
                    .accessibilityElement(children: .combine)
                }
                if inBrowser { BrowserWaitCard(stops: stops) }
                if let failure = thread.failure {
                    Text(failure).font(.subheadline).foregroundStyle(Color.clayText)
                }
                ForEach(Array(thread.items.enumerated()), id: \.element.id) { index, item in
                    let latestApproval = isLatestApproval(thread.items, index)
                    row(item, thread: thread, open: waiting && latestApproval)
                }
                if thread.status == .working && thread.failure == nil {
                    ProgressView().padding(.vertical, 6).accessibilityLabel("Working")
                }
                if !thread.changes.isEmpty { changesBox(thread.changes) }
            }
            .padding(.horizontal, 16)
            .padding(.bottom, 24)
            .frame(maxWidth: .infinity, alignment: .leading)
        }
        .scrollIndicators(.hidden)
        .task(id: taskID) { await desk.follow(taskID) }
    }

    private func isLatestApproval(_ items: [ThreadItem], _ index: Int) -> Bool {
        guard case .approval = items[index] else { return false }
        return !items[(index + 1)...].contains { if case .approval = $0 { return true } else { return false } }
    }

    @ViewBuilder
    private func row(_ item: ThreadItem, thread: TaskThread, open: Bool) -> some View {
        switch item {
        case .step(_, let text):
            HStack(alignment: .firstTextBaseline, spacing: 8) {
                Image(systemName: "checkmark.circle").font(.caption).foregroundStyle(Color.sageDeep)
                Text(text).font(.subheadline).foregroundStyle(Color.ink2)
            }
            .accessibilityElement(children: .combine)
        case .message(let m):
            Text(m.text)
                .font(.body).foregroundStyle(Color.ink)
                .padding(12)
                .frame(maxWidth: .infinity, alignment: .leading)
                .background(m.role == .you ? Color.chip : Color.card, in: RoundedRectangle(cornerRadius: 16, style: .continuous))
                .overlay(RoundedRectangle(cornerRadius: 16, style: .continuous).stroke(Color.line, lineWidth: 1))
        case .approval(let id, let title, let command, let explain):
            ApprovalCard(taskID: taskID, approvalID: id, title: title, command: command, explain: explain,
                         answer: thread.answers[id], open: open)
        }
    }

    private func changesBox(_ changes: [TaskChange]) -> some View {
        VStack(alignment: .leading, spacing: 10) {
            Text("Changes").font(.headline).foregroundStyle(Color.ink)
            ForEach(changes) { change in
                VStack(alignment: .leading, spacing: 4) {
                    Text(change.label).font(.subheadline.weight(.semibold)).foregroundStyle(Color.ink)
                    HStack(alignment: .firstTextBaseline, spacing: 8) {
                        Text(change.before).strikethrough().foregroundStyle(Color.ink2)
                        Image(systemName: "arrow.right").font(.caption).foregroundStyle(Color.ink2).accessibilityHidden(true)
                        Text(change.after).foregroundStyle(Color.ink)
                    }
                    .font(.subheadline)
                }
                .accessibilityElement(children: .combine)
                .accessibilityLabel("\(change.label), from \(change.before) to \(change.after)")
            }
        }
        .padding(14)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(Color.card, in: RoundedRectangle(cornerRadius: 16, style: .continuous))
        .overlay(RoundedRectangle(cornerRadius: 16, style: .continuous).stroke(Color.line, lineWidth: 1))
    }
}

/// The task is parked in June's browser, waiting for you (a person check, say): where, until when, and a way in.
private struct BrowserWaitCard: View {
    @Environment(AppStore.self) private var store
    let stops: String?

    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            Label("Waiting for you in the browser", systemImage: "globe")
                .font(.caption.weight(.semibold)).foregroundStyle(Color.ochreText)
            if let stops {
                Text("It stops at \(stops) and finishes without you.").font(.subheadline).foregroundStyle(Color.ink2)
            }
            Button { store.openBrowser() } label: { Text("Open").frame(maxWidth: .infinity) }
                .buttonStyle(PillButtonStyle(fill: .ink, foreground: .cream, height: 48))
                .accessibilityIdentifier("deskOpenBrowser")
        }
        .padding(14)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(Color.card, in: RoundedRectangle(cornerRadius: 16, style: .continuous))
        .overlay(RoundedRectangle(cornerRadius: 16, style: .continuous).stroke(Color.ochre.opacity(0.6), lineWidth: 1))
        .accessibilityElement(children: .contain)
        .accessibilityIdentifier("deskBrowserWait")
    }
}

/// June asks before it does something. Approve or deny sends your answer to the task.
private struct ApprovalCard: View {
    let taskID: String
    let approvalID: String
    let title: String
    let command: String
    let explain: String
    let answer: ApprovalRequest.Decision?
    let open: Bool

    @Environment(DeskStore.self) private var desk

    var body: some View {
        let busy = desk.deciding.contains(approvalID)
        VStack(alignment: .leading, spacing: 10) {
            Label("Needs your OK", systemImage: "hand.raised")
                .font(.caption.weight(.semibold)).foregroundStyle(Color.ochreText)
            Text(title).serif(20, relativeTo: .title3).foregroundStyle(Color.ink)
            if !explain.isEmpty { Text(explain).font(.subheadline).foregroundStyle(Color.ink2) }
            if !command.isEmpty {
                Text(command)
                    .font(.mono()).foregroundStyle(Color.ink)
                    .padding(10)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .background(Color.chip, in: RoundedRectangle(cornerRadius: 10, style: .continuous))
                    .textSelection(.enabled)
            }
            if let answer {
                Text(answer == .approve ? "Approved" : "Denied").font(.subheadline.weight(.semibold))
                    .foregroundStyle(answer == .approve ? Color.sageText : Color.clayText)
            } else if open {
                HStack(spacing: 10) {
                    Button { send(.approve) } label: { Text("Approve").frame(maxWidth: .infinity) }
                        .buttonStyle(PillButtonStyle(fill: .ink, foreground: .cream, height: 48))
                    Button { send(.deny) } label: { Text("Deny").frame(maxWidth: .infinity) }
                        .buttonStyle(PillButtonStyle(height: 48))
                }
                .disabled(busy)
            } else {
                Text("Answered").font(.subheadline).foregroundStyle(Color.ink2)
            }
            if let message = desk.errorMessage, open {
                Text(message).font(.footnote).foregroundStyle(Color.clayText)
            }
        }
        .padding(14)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(Color.card, in: RoundedRectangle(cornerRadius: 16, style: .continuous))
        .overlay(RoundedRectangle(cornerRadius: 16, style: .continuous).stroke(Color.ochre.opacity(0.6), lineWidth: 1))
    }

    private func send(_ decision: ApprovalRequest.Decision) {
        Task { await desk.decide(taskId: taskID, approvalId: approvalID, decision) }
    }
}
