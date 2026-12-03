import SwiftUI

/// One meeting: prep, notes, and recording for meetings June records.
struct MeetingView: View {
    @Environment(AppStore.self) private var store
    @Environment(MeetingsStore.self) private var meetings
    @Environment(\.openURL) private var openURL
    @Environment(\.dismiss) private var dismiss
    let id: String
    @State private var recorder = MeetingRecorder()
    @State private var waiting = false
    @State private var uploadFailed = false
    @State private var loadError: String?

    private var meeting: Meeting? { meetings.details[id] ?? meetings.meetings.first { $0.id == id } }

    static func serviceLink(_ target: String?) -> URL? {
        guard let target, let url = URL(string: target), url.scheme?.lowercased() == "https",
              let host = url.host(), !host.isEmpty else { return nil }
        return url
    }

    var body: some View {
        NavigationStack {
            ScrollView {
                if let meeting {
                    content(meeting).padding(20)
                } else if let loadError {
                    ContentUnavailableView("Could not load meeting", systemImage: "calendar.badge.exclamationmark",
                                           description: Text(loadError))
                } else {
                    ProgressView().padding(.top, 60).frame(maxWidth: .infinity)
                }
            }
            .background(Color.paper.ignoresSafeArea())
            .navigationTitle(meeting?.title ?? "Meeting")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar { ToolbarItem(placement: .confirmationAction) { Button("Done") { dismiss() } } }
        }
        .task(id: id) {
            recorder.adoptPending(meetingID: id)
            if await meetings.load(meeting: id) == nil {
                loadError = meetings.errorMessage
            }
        }
        .task(id: waiting) {
            guard waiting else { return }
            for _ in 0..<60 {
                try? await Task.sleep(for: .seconds(5))
                if Task.isCancelled { return }
                if let m = await meetings.load(meeting: id), m.recording == .done { waiting = false; return }
            }
            waiting = false
        }
        // Leaving mid-recording keeps the audio: stop and send it. The store outlives this screen.
        .onDisappear { if recorder.isRecording { stopAndUpload() } }
    }

    @ViewBuilder private func content(_ m: Meeting) -> some View {
        VStack(alignment: .leading, spacing: 18) {
            VStack(alignment: .leading, spacing: 4) {
                Text(m.title).serif(28, relativeTo: .title).accessibilityAddTraits(.isHeader)
                Text([m.timeText, m.location].compactMap { $0 }.joined(separator: " · "))
                    .font(.subheadline).foregroundStyle(Color.ink2)
            }
            if !m.people.isEmpty { peopleRow(m.people) }
            if let service = m.service {
                if let url = Self.serviceLink(service.url) {
                    Link(destination: url) {
                        Label("Open in \(service.name)", systemImage: "arrow.up.right")
                            .font(.subheadline.weight(.semibold))
                            .frame(minHeight: 44)
                    }
                    .tint(.clayText)
                }
            } else {
                recordSection(m)
            }
            if let notes = m.notes { notesSection(notes) }
            if let prep = m.prep { prepSection(prep) }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    private func heading(_ text: String) -> some View {
        Text(text).font(.caption.weight(.semibold)).tracking(0.6).textCase(.uppercase)
            .foregroundStyle(Color.ink2).accessibilityAddTraits(.isHeader)
    }

    private func bullets(_ items: [String]) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            ForEach(Array(items.enumerated()), id: \.offset) { _, item in
                HStack(alignment: .firstTextBaseline, spacing: 8) {
                    Text("•").foregroundStyle(Color.ink2)
                    Text(item).font(.subheadline).foregroundStyle(Color.ink)
                        .fixedSize(horizontal: false, vertical: true)
                }
                .accessibilityElement(children: .combine)
            }
        }
    }

    private func peopleRow(_ people: [Meeting.Person]) -> some View {
        ConsentFlow(spacing: 6) {
            ForEach(Array(people.enumerated()), id: \.offset) { _, person in
                if let page = person.pageId {
                    Button { dismiss(); store.openPage(page) } label: { personChip(person.name, link: true) }
                        .buttonStyle(.plain)
                        .accessibilityLabel(person.name)
                        .accessibilityHint("Opens the page")
                } else {
                    personChip(person.name, link: false).accessibilityLabel(person.name)
                }
            }
        }
    }

    private func personChip(_ name: String, link: Bool) -> some View {
        HStack(spacing: 5) {
            Image(systemName: "person").font(.system(size: 11, weight: .semibold))
            Text(name).font(.caption)
        }
        .foregroundStyle(Color.ink3)
        .padding(.horizontal, 12).frame(minHeight: 44)
        .contentShape(Rectangle())
        .background(Color.chip, in: Capsule())
    }

    // MARK: Prep

    private func prepSection(_ prep: Meeting.Prep) -> some View {
        VStack(alignment: .leading, spacing: 10) {
            heading("Prep")
            if !prep.summary.isEmpty { Text(prep.summary).font(.body).foregroundStyle(Color.ink) }
            if !prep.docs.isEmpty {
                VStack(alignment: .leading, spacing: 4) {
                    ForEach(Array(prep.docs.enumerated()), id: \.offset) { _, doc in docRow(doc) }
                }
            }
            if !prep.openItems.isEmpty {
                Text("Open items").font(.subheadline.weight(.semibold)).padding(.top, 4)
                bullets(prep.openItems)
            }
        }
    }

    @ViewBuilder private func docRow(_ doc: Meeting.Prep.Doc) -> some View {
        let row = HStack(spacing: 8) {
            Image(systemName: "doc").font(.system(size: 13))
            Text(doc.title).font(.subheadline)
            Spacer(minLength: 0)
        }
        .foregroundStyle(Color.ink)
        .padding(.horizontal, 14).frame(minHeight: 44)
        .background(Color.card, in: RoundedRectangle(cornerRadius: 14, style: .continuous))
        .overlay(RoundedRectangle(cornerRadius: 14, style: .continuous).stroke(Color.line, lineWidth: 1))
        if let text = doc.source.url, let url = URL(string: text) {
            Button { openURL(url) } label: { row }.buttonStyle(.plain)
                .accessibilityLabel(doc.title).accessibilityHint("Opens the link")
        } else if doc.source.kind == .note {
            Button { dismiss(); store.openPage(doc.source.id) } label: { row }.buttonStyle(.plain)
                .accessibilityLabel(doc.title).accessibilityHint("Opens the page")
        } else {
            row.accessibilityElement(children: .combine)
        }
    }

    // MARK: Notes

    private func notesSection(_ notes: Meeting.Notes) -> some View {
        VStack(alignment: .leading, spacing: 10) {
            heading("Notes")
            if !notes.summary.isEmpty { Text(notes.summary).font(.body).foregroundStyle(Color.ink) }
            if !notes.decisions.isEmpty {
                Text("Decisions").font(.subheadline.weight(.semibold)).padding(.top, 4)
                bullets(notes.decisions)
            }
            if !notes.actionItems.isEmpty {
                Text("Action items").font(.subheadline.weight(.semibold)).padding(.top, 4)
                bullets(notes.actionItems)
            }
            if let owed = notes.owed, !owed.isEmpty {
                Text("What you owe").font(.subheadline.weight(.semibold)).padding(.top, 4)
                ForEach(Array(owed.enumerated()), id: \.offset) { _, item in
                    VStack(alignment: .leading, spacing: 2) {
                        Text(item.text).font(.subheadline).foregroundStyle(Color.ink)
                        if let to = item.to { Text("To \(to)").font(.footnote).foregroundStyle(Color.ink2) }
                        if let due = item.due {
                            let date = DayKey.date(due)?.formatted(date: .abbreviated, time: .omitted) ?? due
                            Text("Due \(date)").font(.footnote).foregroundStyle(Color.ink2)
                        }
                    }
                    .accessibilityElement(children: .combine)
                }
            }
        }
    }

    // MARK: Record

    @ViewBuilder private func recordSection(_ m: Meeting) -> some View {
        VStack(alignment: .leading, spacing: 10) {
            if recorder.isRecording {
                HStack(spacing: 8) {
                    Image(systemName: "record.circle.fill").foregroundStyle(Color(hex: 0xB43A2A)).accessibilityHidden(true)
                    Text("Recording. Let everyone know.").font(.subheadline.weight(.semibold))
                }
                .padding(.horizontal, 14).padding(.vertical, 10)
                .frame(maxWidth: .infinity, alignment: .leading)
                .background(Color(hex: 0xF7E3DD), in: RoundedRectangle(cornerRadius: 14, style: .continuous))
                .foregroundStyle(Color(hex: 0x8A3F24))
                .accessibilityElement(children: .combine)
                Text(MeetingRecorder.clock(recorder.elapsed))
                    .font(.system(.title, design: .monospaced).weight(.semibold))
                    .accessibilityLabel("Recording time \(MeetingRecorder.clock(recorder.elapsed))")
                Button { stopAndUpload() } label: {
                    Label("Stop", systemImage: "stop.fill").frame(maxWidth: .infinity)
                }
                .buttonStyle(PillButtonStyle(fill: .ink, foreground: .cream, height: 44))
            } else if meetings.uploading.contains(id) || waiting || m.recording == .processing {
                HStack(spacing: 8) {
                    ProgressView()
                    Text("Processing").font(.subheadline).foregroundStyle(Color.ink2)
                }
                .frame(minHeight: 44)
                .accessibilityElement(children: .combine)
            } else {
                if recorder.fileURL != nil {
                    HStack(spacing: 10) {
                        Button { stopAndUpload() } label: {
                            Label(uploadFailed ? "Try again" : "Send recording", systemImage: "arrow.up.circle")
                                .frame(maxWidth: .infinity)
                        }
                        .buttonStyle(PillButtonStyle(fill: .ink, foreground: .cream, height: 44))
                        Button("Discard") { recorder.discard(); uploadFailed = false }
                            .buttonStyle(PillButtonStyle(fill: .card, height: 44))
                    }
                }
                Button { Task { await recorder.start(meetingID: id) } } label: {
                    Label(m.recording == .done ? "Record again" : "Record", systemImage: "mic.fill")
                        .frame(maxWidth: .infinity)
                }
                .buttonStyle(PillButtonStyle(fill: .card, height: 44))
            }
            switch recorder.state {
            case .denied:
                Text("Microphone is off for June. Turn it on in Settings.").font(.footnote).foregroundStyle(Color.ink2)
            case .failed:
                Text("Could not record. Try again.").font(.footnote).foregroundStyle(Color.ink2)
            default: EmptyView()
            }
            if let error = meetings.errorMessage {
                Text(error).font(.footnote).foregroundStyle(Color(hex: 0x8A3F24))
            }
        }
    }

    /// Sends the recording: stops a running one first, or sends the one kept after a failed upload.
    /// The file stays until the server has it.
    private func stopAndUpload() {
        guard !meetings.uploading.contains(id) else { return }
        let url = recorder.isRecording ? recorder.stop() : recorder.fileURL
        guard let url else { return }
        waiting = true
        uploadFailed = false
        let recorder = recorder, meetings = meetings, id = id
        Task {
            let ok = await meetings.uploadRecording(meeting: id, fileURL: url)
            if ok { recorder.discard() } else { waiting = false; uploadFailed = true }
        }
    }
}
