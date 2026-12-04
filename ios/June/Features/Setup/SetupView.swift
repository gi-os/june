import SwiftUI

/// First-run setup: a short guided flow with a progress pebble.
struct SetupView: View {
    @Environment(AppStore.self) private var store
    @Environment(SetupStore.self) private var setup
    @Environment(PrivacyStore.self) private var privacy
    @Environment(\.dismiss) private var dismiss

    enum Step: Int, CaseIterable { case welcome, sources, reading, questions, styleCheck, review, done }

    @State private var step: Step = .welcome
    @State private var questionTotal = 0
    @State private var visitedStyleCheck = false
    @State private var checkingStyle = false

    private var displayedSteps: [Step] {
        Step.allCases.filter { $0 != .styleCheck || setup.styleCheck != nil || visitedStyleCheck }
    }

    var body: some View {
        ZStack {
            PaintingBackground(name: "Sunrise", focus: UnitPoint(x: 0.44, y: 0.5))
            VStack(spacing: 0) {
                header
                ScrollView {
                    PaperCard(radius: 24) {
                        content
                            .padding(20)
                            .frame(maxWidth: .infinity, alignment: .leading)
                    }
                    .padding(.horizontal, 16)
                    .padding(.bottom, 12)
                }
                .scrollBounceBehavior(.basedOnSize)
                footer
            }
        }
        .task { await setup.load() }
        .alert(setup.errorTitle ?? "Could not finish", isPresented: Binding(get: { setup.errorMessage != nil },
                                                        set: { if !$0 { setup.errorMessage = nil } })) {
            Button("OK", role: .cancel) {}
        } message: { Text(setup.errorMessage ?? "") }
        .presentationDetents([.large])
        .interactiveDismissDisabled(false)
    }

    // MARK: Header and footer

    private var header: some View {
        HStack(spacing: 12) {
            PebbleView(pebble: pebbleColor, width: 26 + CGFloat(step.rawValue) * 5, dropShadow: false)
                .frame(width: 56, height: 44)
                .animation(.easeInOut(duration: 0.3), value: step)
            VStack(alignment: .leading, spacing: 0) {
                Text("Step \((displayedSteps.firstIndex(of: step) ?? 0) + 1) of \(displayedSteps.count)")
                    .font(.footnote.weight(.semibold))
                    .foregroundStyle(.white)
                    .shadow(color: .black.opacity(0.35), radius: 3, y: 1)
            }
            .accessibilityElement(children: .combine)
            Spacer()
            if step != .done {
                Button("Not now") { finish() }
                    .accessibilityIdentifier("setupNotNow")
                    .font(.subheadline.weight(.medium))
                    .foregroundStyle(Color.ink)
                    .padding(.horizontal, 14)
                    .frame(minHeight: 44)
                    .background(Color.card.opacity(0.92), in: Capsule())
            }
        }
        .padding(.horizontal, 16)
        .padding(.top, 14)
        .padding(.bottom, 8)
    }

    private var pebbleColor: Pebble {
        switch step {
        case .welcome: .clay
        case .sources: .ochre
        case .reading: .mist
        case .questions, .styleCheck: .lilac
        case .review, .done: .sage
        }
    }

    private var footer: some View {
        VStack(spacing: 8) {
            Button { advance() } label: {
                Text(primaryTitle).frame(maxWidth: .infinity, minHeight: 44)
            }
            .buttonStyle(PillButtonStyle(fill: .clay, foreground: .white, height: 48))
            .disabled((step == .reading && setup.isLoading) || checkingStyle || setup.answeringStyleCheck)
            if step != .welcome && step != .done {
                Button { back() } label: {
                    Text("Back").frame(minHeight: 44).padding(.horizontal, 24)
                }
                .buttonStyle(.plain)
                .font(.subheadline.weight(.medium))
                .foregroundStyle(.white)
                .shadow(color: .black.opacity(0.35), radius: 3, y: 1)
                .disabled(checkingStyle || setup.answeringStyleCheck)
            }
        }
        .padding(.horizontal, 16)
        .padding(.bottom, 12)
    }

    private var primaryTitle: String {
        switch step {
        case .welcome: "Get started"
        case .sources: "Continue"
        case .reading: "Keep going in the background"
        case .questions: setup.questions.isEmpty ? "Continue" : "Skip all"
        case .styleCheck: "Skip"
        case .review: "Looks good"
        case .done: "Done"
        }
    }

    // MARK: Navigation

    private func advance() {
        switch step {
        case .welcome: step = .sources
        case .sources:
            step = .reading
        case .reading:
            questionTotal = setup.questions.count
            if setup.questions.isEmpty { advanceToStyleCheck() } else { step = .questions }
        case .questions: advanceToStyleCheck()
        case .styleCheck: step = .review
        case .review: step = .done
        case .done: finish()
        }
    }

    private func back() {
        if step == .review {
            step = setup.styleCheck != nil ? .styleCheck : setup.questions.isEmpty ? .reading : .questions
            return
        }
        if step == .styleCheck {
            step = setup.questions.isEmpty ? .reading : .questions
            return
        }
        if let previous = Step(rawValue: step.rawValue - 1) { step = previous }
    }

    private func advanceToStyleCheck() {
        guard !checkingStyle else { return }
        checkingStyle = true
        Task {
            await setup.loadStyleCheck()
            checkingStyle = false
            if setup.styleCheck != nil {
                visitedStyleCheck = true
                step = .styleCheck
            } else {
                step = .review
            }
        }
    }

    private func finish() {
        store.setupDismissed = true
        dismiss()
    }

    // MARK: Content

    @ViewBuilder private var content: some View {
        switch step {
        case .welcome: welcome
        case .sources: sources
        case .reading: ReadingStep()
        case .questions: QuestionsStep(total: questionTotal) { advanceToStyleCheck() }
        case .styleCheck:
            if let check = setup.styleCheck { styleCheck(check) }
        case .review: ReviewStep()
        case .done: done
        }
    }

    private func styleCheck(_ check: StyleCheck) -> some View {
        VStack(alignment: .leading, spacing: 12) {
            Text("Which sounds more like you?")
                .serif(26, relativeTo: .title)
                .foregroundStyle(Color.ink)
                .accessibilityAddTraits(.isHeader)
            Text("Pick one way to say the same thing. June uses it to check how well drafts match your writing, not to train on it.")
                .font(.subheadline).foregroundStyle(Color.ink2)
            ForEach(check.choices) { choice in
                Button {
                    Task {
                        if await setup.answerStyleCheck(check, choice: choice) { step = .review }
                    }
                } label: {
                    Text(choice.text)
                        .font(.body)
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .padding(12)
                        .frame(minHeight: 44)
                        .background(Color.paper, in: RoundedRectangle(cornerRadius: 12))
                }
                .buttonStyle(.plain)
                .foregroundStyle(Color.ink)
                .disabled(setup.answeringStyleCheck)
            }
        }
    }

    private var welcome: some View {
        VStack(alignment: .leading, spacing: 14) {
            Text("June gets to know you")
                .serif(30, relativeTo: .largeTitle)
                .foregroundStyle(Color.ink)
                .accessibilityAddTraits(.isHeader)
            Text("Everything stays on your machines at home.")
                .serif(18, italic: true, relativeTo: .title3)
                .foregroundStyle(Color.ink3)
            Text("Connect a few things and June reads the last 90 days first, so it is useful today. Older history follows in the background.")
                .font(.body)
                .foregroundStyle(Color.ink2)
        }
    }

    private var sources: some View {
        VStack(alignment: .leading, spacing: 14) {
            Text("Connect your sources")
                .serif(26, relativeTo: .title)
                .foregroundStyle(Color.ink)
                .accessibilityAddTraits(.isHeader)
            Text("Pick what June may read. You can change this later in Settings.")
                .font(.subheadline)
                .foregroundStyle(Color.ink2)
            if let work = privacy.privacy?.spaces?.first(where: { $0.id == "work" }) {
                Text("\(work.label) privacy")
                    .font(.headline)
                    .accessibilityAddTraits(.isHeader)
                Text("Check your company's rules before connecting a work account.")
                    .font(.footnote)
                    .foregroundStyle(Color.ink2)
                WorkPrivacyControls(space: work)
            }
            SourcesList()
        }
        .task { await privacy.load() }
    }

    private var done: some View {
        VStack(alignment: .leading, spacing: 14) {
            Text("You're all set")
                .serif(30, relativeTo: .largeTitle)
                .foregroundStyle(Color.ink)
                .accessibilityAddTraits(.isHeader)
            Text("June keeps learning as you go. Add more sources any time in Settings.")
                .font(.body)
                .foregroundStyle(Color.ink2)
        }
    }
}

// MARK: Reading

private struct ReadingStep: View {
    @Environment(SetupStore.self) private var setup

    private func number(_ value: Int) -> String { CountText.number(value) }

    var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            Text("Reading")
                .serif(26, relativeTo: .title)
                .foregroundStyle(Color.ink)
                .accessibilityAddTraits(.isHeader)
            if let state = setup.setup {
                VStack(alignment: .leading, spacing: 4) {
                    ForEach(state.phases) { phase in
                        HStack(spacing: 12) {
                            Image(systemName: icon(phase.status))
                                .foregroundStyle(phase.status == .done ? Color.sageDeep : Color.ink2)
                                .frame(width: 28)
                                .accessibilityHidden(true)
                            Text(phase.label).font(.body).foregroundStyle(Color.ink)
                            Spacer(minLength: 8)
                            Text(label(phase)).font(.footnote).foregroundStyle(Color.ink2)
                        }
                        .frame(minHeight: 44)
                        .accessibilityElement(children: .combine)
                    }
                }
                if let progress = state.progress {
                    VStack(alignment: .leading, spacing: 8) {
                        if let total = progress.itemsTotal, total > 0 {
                            ProgressView(value: Double(min(progress.itemsRead, total)), total: Double(total))
                                .tint(.clay)
                        }
                        stat("Items read", number(progress.itemsRead) + (progress.itemsTotal.map { " of \(number($0))" } ?? ""))
                        stat("Pages made", number(progress.pagesMade))
                        if let eta = progress.etaMinutes { stat("Time left", etaText(eta)) }
                    }
                }
                Text("June keeps reading while you use the app.")
                    .font(.footnote).foregroundStyle(Color.ink2)
            } else if setup.isLoading {
                ProgressView().frame(maxWidth: .infinity)
            } else {
                Text("Could not load progress.").font(.subheadline).foregroundStyle(Color.ink2)
            }
        }
        // Refresh while this step is on screen.
        .task {
            while !Task.isCancelled {
                try? await Task.sleep(for: .seconds(4))
                await setup.loadSetup()
            }
        }
    }

    private func stat(_ name: String, _ value: String) -> some View {
        HStack {
            Text(name).font(.subheadline).foregroundStyle(Color.ink2)
            Spacer(minLength: 8)
            Text(value).font(.subheadline.weight(.medium)).foregroundStyle(Color.ink)
        }
        .accessibilityElement(children: .combine)
    }

    private func etaText(_ minutes: Int) -> String {
        minutes >= 90 ? "About \((Double(minutes) / 60).formatted(.number.precision(.fractionLength(0)))) hours" : "About \(minutes) min"
    }

    private func icon(_ status: Setup.Phase.Status) -> String {
        switch status {
        case .done: "checkmark.circle.fill"
        case .running: "circle.dotted"
        case .waiting: "circle"
        }
    }

    private func label(_ phase: Setup.Phase) -> String {
        switch phase.status {
        case .done: "Done"
        case .running: phase.id == "forgetting" ? "Removing" : "Reading"
        case .waiting: "Waiting"
        }
    }
}

// MARK: Questions

private struct QuestionsStep: View {
    @Environment(SetupStore.self) private var setup
    let total: Int
    let onFinished: () -> Void
    @State private var text = ""
    @FocusState private var focused: Bool

    var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            if let question = setup.questions.first {
                let index = max(total - setup.questions.count, 0) + 1
                Text("Question \(index) of \(max(total, index))")
                    .font(.footnote.weight(.semibold)).foregroundStyle(Color.ink2)
                Text(question.text)
                    .serif(24, relativeTo: .title2)
                    .foregroundStyle(Color.ink)
                    .accessibilityAddTraits(.isHeader)
                if let choices = question.choices, !choices.isEmpty {
                    VStack(spacing: 8) {
                        ForEach(choices, id: \.self) { choice in
                            Button { submit(question, choice) } label: {
                                Text(choice).frame(maxWidth: .infinity, alignment: .leading).frame(minHeight: 44)
                            }
                            .buttonStyle(PillButtonStyle(fill: .paper, foreground: .ink, height: 44))
                        }
                    }
                } else {
                    TextField("Your answer", text: $text, axis: .vertical)
                        .focused($focused)
                        .padding(12)
                        .frame(minHeight: 44)
                        .background(Color.paper, in: RoundedRectangle(cornerRadius: 12, style: .continuous))
                        .submitLabel(.send)
                        .onSubmit { submit(question, text) }
                    Button { submit(question, text) } label: {
                        Text("Send").frame(maxWidth: .infinity, minHeight: 44)
                    }
                    .buttonStyle(PillButtonStyle(fill: .clay, foreground: .white, height: 44))
                    .disabled(text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
                }
                Button { skip(question) } label: {
                    Text("Skip").frame(minHeight: 44)
                }
                .buttonStyle(.plain)
                .font(.subheadline.weight(.medium))
                .foregroundStyle(Color.clayText)
            } else {
                Text("That's all the questions")
                    .serif(24, relativeTo: .title2).foregroundStyle(Color.ink)
                Button { onFinished() } label: { Text("See what June learned").frame(minHeight: 44) }
                    .buttonStyle(.plain).foregroundStyle(Color.clayText)
            }
        }
        .onChange(of: setup.questions.isEmpty) { _, empty in if empty { onFinished() } }
    }

    private func submit(_ question: Question, _ answer: String) {
        let trimmed = answer.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !trimmed.isEmpty else { return }
        text = ""
        Task { await setup.answer(question, with: trimmed) }
    }

    private func skip(_ question: Question) {
        text = ""
        setup.skip(question)
    }
}

// MARK: Review

private struct ReviewStep: View {
    @Environment(SetupStore.self) private var setup
    @State private var editing: String?
    @State private var draft = ""

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            Text("What June learned about you")
                .serif(26, relativeTo: .title)
                .foregroundStyle(Color.ink)
                .accessibilityAddTraits(.isHeader)
            if setup.profile.isEmpty {
                Text(setup.isLoading ? "Loading…" : "Nothing yet. June learns more as she reads.")
                    .font(.subheadline).foregroundStyle(Color.ink2)
            }
            ForEach(setup.profile) { item in
                row(item)
                if item.id != setup.profile.last?.id { Divider().overlay(Color.line) }
            }
        }
    }

    @ViewBuilder private func row(_ item: ProfileItem) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            if editing == item.id {
                TextField("What is right?", text: $draft, axis: .vertical)
                    .padding(12)
                    .frame(minHeight: 44)
                    .background(Color.paper, in: RoundedRectangle(cornerRadius: 12, style: .continuous))
                HStack(spacing: 10) {
                    Button("Save") {
                        let text = draft.trimmingCharacters(in: .whitespacesAndNewlines)
                        editing = nil
                        if !text.isEmpty { Task { await setup.decide(item, .fix, text: text) } }
                    }
                    .buttonStyle(PillButtonStyle(fill: .clay, foreground: .white, height: 44))
                    Button("Cancel") { editing = nil }
                        .buttonStyle(PillButtonStyle(height: 44))
                }
            } else {
                HStack(alignment: .firstTextBaseline) {
                    Text(item.text)
                        .font(.body)
                        .foregroundStyle(item.status == .hidden ? Color.ink2 : Color.ink)
                        .strikethrough(item.status == .hidden)
                    Spacer(minLength: 8)
                    if let label = statusLabel(item.status) {
                        Text(label).font(.caption.weight(.medium)).foregroundStyle(Color.sageText)
                    }
                }
                if let source = item.source {
                    Text("From \(source.title)").font(.footnote).foregroundStyle(Color.ink2)
                }
                HStack(spacing: 8) {
                    Button(item.status == .hidden ? "Show" : "Confirm") { Task { await setup.decide(item, .confirm) } }
                        .buttonStyle(PillButtonStyle(fill: item.status == .confirmed ? Color.sage.opacity(0.35) : .paper, height: 44))
                        .accessibilityLabel("\(item.status == .hidden ? "Show" : "Confirm"): \(item.text)")
                    Button("Fix") { draft = item.text; editing = item.id }
                        .buttonStyle(PillButtonStyle(height: 44))
                        .accessibilityLabel("Fix: \(item.text)")
                    Button("Hide") { Task { await setup.decide(item, .hide) } }
                        .buttonStyle(PillButtonStyle(height: 44))
                        .accessibilityLabel("Hide: \(item.text)")
                        .disabled(item.status == .hidden)
                }
            }
        }
        .padding(.vertical, 6)
    }

    private func statusLabel(_ status: ProfileItem.Status) -> String? {
        switch status {
        case .confirmed: "Confirmed"
        case .fixed: "Fixed"
        case .hidden: "Hidden"
        case .new: nil
        }
    }
}
