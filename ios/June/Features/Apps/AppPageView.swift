import SwiftUI

/// One app: its blocks, drawn natively. Pull down to run it again. A line at the top says when it could not run,
/// and a short note appears after an action.
struct AppPageView: View {
    let appID: String
    let close: () -> Void

    @Environment(AppsStore.self) private var apps
    @Environment(\.dismiss) private var dismiss
    @Environment(\.scenePhase) private var scenePhase
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @Environment(\.dynamicTypeSize) private var typeSize
    @State private var notice: Notice?
    @State private var confirmingDelete = false

    /// A short line shown over the page for a moment.
    private struct Notice: Identifiable, Equatable {
        let id = UUID()
        var text: String
        var isError: Bool
    }

    private var view: AppView? { apps.views[appID] }
    private var title: String { view?.title ?? apps.summaries.first { $0.id == appID }?.title ?? "App" }
    private var busy: Bool { apps.running.contains(appID) }

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 14) {
                if let view {
                    page(view)
                } else if apps.loading.contains(appID) {
                    ProgressView().frame(maxWidth: .infinity).padding(.top, 60)
                } else {
                    failed
                }
            }
            // Wide windows keep a readable column.
            .frame(maxWidth: 680, alignment: .leading)
            .frame(maxWidth: .infinity)
            .padding(20)
        }
        .scrollDismissesKeyboard(.interactively)
        .background(Color.paper.ignoresSafeArea())
        .navigationTitle(title)
        .navigationBarTitleDisplayMode(.inline)
        .toolbar {
            ToolbarItem(placement: .topBarTrailing) { menu }
            ToolbarItem(placement: .topBarTrailing) { Button("Done", action: close).frame(minHeight: 44) }
        }
        .refreshable { await apps.refresh(appID) }
        .task(id: appID) { await apps.load(appID) }
        // The server runs an app again when what it reads changes; coming back to June checks too.
        .onChange(of: scenePhase) { _, phase in
            if phase == .active { Task { await apps.refresh(appID) } }
        }
        .overlay(alignment: .bottom) { toast }
        .task(id: notice?.id) {
            guard notice != nil else { return }
            try? await Task.sleep(for: .seconds(3.5))
            if !Task.isCancelled { withAnimation(reduceMotion ? nil : .easeOut(duration: 0.2)) { notice = nil } }
        }
        .alert("Delete app?", isPresented: $confirmingDelete) {
            Button("Cancel", role: .cancel) {}
            Button("Delete", role: .destructive) { Task { await delete() } }
        } message: {
            Text("This removes \(title) and its data.")
        }
    }

    // MARK: Page

    @ViewBuilder private func page(_ view: AppView) -> some View {
        header(view)
        if view.status == .suggested { offer(view) }
        if let problem = view.problem { banner(problem) }
        if let error = apps.loadErrors[appID], error != view.problem { banner(error) }
        AppBlocksView(blocks: view.blocks, context: context)
    }

    private func header(_ view: AppView) -> some View {
        HStack(spacing: 8) {
            PebbleView(pebble: view.pebble, width: 22, dropShadow: false).accessibilityHidden(true)
            Text("Updated \(view.updatedAt.formatted(.dateTime.month(.abbreviated).day().hour().minute().locale(Locale(identifier: "en_US"))))")
                .font(.caption).foregroundStyle(Color.ink2)
        }
        .accessibilityElement(children: .combine)
    }

    /// A quiet line over the last view, for an app that could not run or a refresh that did not work.
    private func banner(_ text: String) -> some View {
        HStack(alignment: .firstTextBaseline, spacing: 8) {
            Image(systemName: "exclamationmark.circle").accessibilityHidden(true)
            Text(text)
            Spacer(minLength: 0)
        }
        .font(.footnote)
        .foregroundStyle(Color.ink2)
        .padding(.horizontal, 12).padding(.vertical, 10)
        .background(Color.chip, in: RoundedRectangle(cornerRadius: 12, style: .continuous))
        .accessibilityElement(children: .combine)
        .accessibilityIdentifier("app-problem")
    }

    /// June made this app on her own. Keep it, or not: until then its buttons and forms are off.
    private func offer(_ view: AppView) -> some View {
        PaperCard(radius: 16) {
            VStack(alignment: .leading, spacing: 10) {
                Text(view.why ?? "June made this for you.").font(.subheadline).foregroundStyle(Color.ink)
                    .fixedSize(horizontal: false, vertical: true)
                if typeSize <= .xLarge {
                    HStack(spacing: 10) { offerButtons(view) }
                } else {
                    VStack(spacing: 10) { offerButtons(view) }
                }
            }
            .padding(14)
            .frame(maxWidth: .infinity, alignment: .leading)
        }
    }

    @ViewBuilder private func offerButtons(_ view: AppView) -> some View {
        Button { Task { await answer(keep: true) } } label: { Text("Keep").frame(maxWidth: .infinity, minHeight: 44) }
            .buttonStyle(PillButtonStyle(fill: .ink, foreground: .cream, height: 48))
            .accessibilityIdentifier("app-keep")
        Button { Task { await answer(keep: false) } } label: { Text("Not now").frame(maxWidth: .infinity, minHeight: 44) }
            .buttonStyle(PillButtonStyle(fill: .card, foreground: .ink, height: 48))
            .accessibilityIdentifier("app-notnow")
    }

    private func answer(keep: Bool) async {
        guard await apps.decide(appID, keep: keep) else {
            show("Could not answer", isError: true)
            return
        }
        if keep { show("Kept \(title)", isError: false) } else { dismiss() }
    }

    private var failed: some View {
        ContentUnavailableView {
            Label("Could not load app", systemImage: "exclamationmark.triangle")
        } description: {
            Text(apps.loadErrors[appID] ?? "Try again in a moment.")
        } actions: {
            Button("Try again") { Task { await apps.load(appID) } }
                .buttonStyle(PillButtonStyle(height: 44))
        }
        .padding(.top, 40)
    }

    private var menu: some View {
        Menu {
            Button { Task { await apps.refresh(appID) } } label: { Label("Refresh", systemImage: "arrow.clockwise") }
            Button(role: .destructive) { confirmingDelete = true } label: { Label("Delete app", systemImage: "trash") }
        } label: {
            Image(systemName: "ellipsis.circle").frame(minWidth: 44, minHeight: 44)
        }
        .accessibilityLabel("App Menu")
        .accessibilityIdentifier("app-menu")
    }

    // MARK: Actions

    private var context: AppContext {
        AppContext(busy: busy, locked: view?.status == .suggested) { action, values in await perform(action, values) }
    }

    private func perform(_ action: String, _ values: [String: String]?) async -> AppsStore.Outcome {
        let outcome = await apps.run(appID, action: action, values: values)
        switch outcome {
        case .done(let message):
            if let message { show(message, isError: false) }
        case .invalid(_, let message):
            // A form shows its own field errors; a button or row has no field, so the page says it.
            if values == nil { show(message, isError: true) }
        case .failed(let message):
            show(message, isError: true)
        }
        return outcome
    }

    private func show(_ text: String, isError: Bool) {
        withAnimation(reduceMotion ? nil : .easeOut(duration: 0.2)) { notice = Notice(text: text, isError: isError) }
        AccessibilityNotification.Announcement(text).post()
    }

    private func delete() async {
        if await apps.delete(appID) {
            dismiss()
        } else {
            show("Could not delete app", isError: true)
        }
    }

    @ViewBuilder private var toast: some View {
        if let notice {
            Label(notice.text, systemImage: notice.isError ? "exclamationmark.circle" : "checkmark.circle")
                .font(.subheadline.weight(.medium))
                .foregroundStyle(Color.cream)
                .padding(.horizontal, 16).padding(.vertical, 12)
                .background(Color.ink, in: Capsule())
                .padding(.horizontal, 20).padding(.bottom, 16)
                .shadow(color: Color(hex: 0x0A0E16, opacity: 0.25), radius: 8, y: 4)
                .transition(.opacity)
                .allowsHitTesting(false)
                .accessibilityElement(children: .combine)
                .accessibilityIdentifier("app-notice")
        }
    }
}
