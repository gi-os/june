import SwiftUI

/// What June will do on her own, and when (contract 0.11, Jobs).
struct JobsView: View {
    @Environment(JobsStore.self) private var jobs

    var body: some View {
        SheetList {
            if jobs.jobs.isEmpty, !jobs.isLoading {
                Text("No jobs yet. Ask June in chat to remind you of something, or to do it on a schedule.").foregroundStyle(Color.ink3)
            }
            ForEach(jobs.jobs) { job in
                NavigationLink {
                    JobDetailView(jobID: job.id)
                } label: {
                    row(job)
                }
                .accessibilityElement(children: .ignore)
                .accessibilityLabel(JobText.spoken(job))
                .accessibilityIdentifier("job-\(job.id)")
            }
            if let message = jobs.errorMessage {
                Text(message).foregroundStyle(Color.clayText).accessibilityIdentifier("jobsError")
            }
        }
        .navigationTitle("Jobs")
        .navigationBarTitleDisplayMode(.inline)
        .task { await jobs.load() }
        .refreshable { await jobs.load() }
    }

    private func row(_ job: Job) -> some View {
        VStack(alignment: .leading, spacing: 3) {
            Text(job.title).font(.body.weight(.semibold)).foregroundStyle(Color.ink)
            Text(job.when).font(.subheadline).foregroundStyle(Color.ink3)
            if let next = JobText.next(job) {
                Text(next).font(.footnote).foregroundStyle(job.paused ? Color.ochreText : Color.ink3)
            }
            if let last = job.last {
                Text(JobText.runLine(last)).font(.footnote).foregroundStyle(last.result == .failed ? Color.clayText : Color.ink3)
                    .lineLimit(2)
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .frame(minHeight: 44)
    }
}

/// One job: how it ran lately, and Pause, Run now and Delete. An app's background part and the nightly work are read-only rows:
/// they say where they are looked after instead.
struct JobDetailView: View {
    let jobID: String
    @Environment(JobsStore.self) private var jobs
    @Environment(\.dismiss) private var dismiss
    @Environment(AppStore.self) private var store
    @State private var confirmingDelete = false

    private var job: Job? { jobs.jobs.first { $0.id == jobID } }

    var body: some View {
        SheetForm {
            if let job {
                Section {
                    LabeledContent("Runs", value: job.when)
                    if let next = JobText.next(job) { LabeledContent("Next", value: next) }
                    LabeledContent("What it may do", value: JobText.acts(job))
                    if let grants = job.grantIds, !grants.isEmpty {
                        LabeledContent("What you allowed", value: grants.count == 1 ? "1 allowed action" : "\(grants.count) allowed actions")
                    }
                    if let prompt = job.prompt, !prompt.isEmpty { LabeledContent("Does", value: prompt) }
                } header: {
                    Text(JobText.kind(job))
                }
                if JobsStore.isReadOnly(job) {
                    Section {
                        if job.paused { Text("Paused").foregroundStyle(Color.ochreText) }
                        if job.kind == .app, let appId = job.appId {
                            Button("Open app") { store.openApps(appId) }
                                .frame(minHeight: 44)
                                .accessibilityIdentifier("openJobApp")
                        }
                    } footer: {
                        Text(JobText.readOnlyNote(job)).accessibilityIdentifier("jobReadOnlyNote")
                    }
                } else {
                    Section {
                        Button(job.paused ? "Resume" : "Pause") { Task { await jobs.setPaused(!job.paused, for: job) } }
                            .frame(minHeight: 44)
                            .disabled(jobs.working.contains(job.id))
                            .accessibilityIdentifier("pauseJob")
                        Button("Run now") { Task { await jobs.runNow(job) } }
                            .frame(minHeight: 44)
                            .disabled(jobs.working.contains(job.id) || job.running == true)
                            .accessibilityIdentifier("runJob")
                        if JobsStore.canDelete(job) {
                            Button("Delete", role: .destructive) { confirmingDelete = true }
                                .frame(minHeight: 44)
                                .disabled(jobs.working.contains(job.id))
                                .accessibilityIdentifier("deleteJob")
                        }
                    } footer: {
                        if !JobsStore.canDelete(job) { Text("This one can be paused, not deleted.") }
                    }
                    Section("Recent runs") {
                        let list = jobs.runs[job.id] ?? []
                        if list.isEmpty { Text("No runs yet.").foregroundStyle(Color.ink3) }
                        ForEach(list) { run in
                            Text(JobText.runLine(run)).font(.subheadline)
                                .foregroundStyle(run.result == .failed ? Color.clayText : Color.ink)
                                .frame(minHeight: 44, alignment: .leading)
                        }
                    }
                }
            } else {
                Text("This job is gone.").foregroundStyle(Color.ink3)
            }
            if let message = jobs.errorMessage {
                Section { Text(message).foregroundStyle(Color.clayText) }
            }
        }
        .navigationTitle(job?.title ?? "Job")
        .navigationBarTitleDisplayMode(.inline)
        .task { if let job, !JobsStore.isReadOnly(job) { await jobs.loadRuns(job) } }
        // A run that was started is followed until it is over (cancelled when this screen goes).
        .task(id: job?.running) { if job?.running == true { await jobs.followRun(id: jobID) } }
        .confirmationDialog("Delete this job?", isPresented: $confirmingDelete, titleVisibility: .visible) {
            Button("Delete", role: .destructive) {
                guard let job else { return }
                Task { await jobs.delete(job); dismiss() }
            }
            Button("Cancel", role: .cancel) {}
        } message: {
            Text("It stops running, and what you allowed for it ends.")
        }
    }
}
