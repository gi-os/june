#if canImport(ActivityKit) && !targetEnvironment(macCatalyst)
import ActivityKit
#endif
import AppIntents
import SwiftUI
import WidgetKit

@main
struct JuneWidgetBundle: WidgetBundle {
    var body: some Widget {
        TodayGlanceWidget()
        #if canImport(ActivityKit) && !targetEnvironment(macCatalyst)
        JuneLiveActivityWidget()
        #endif
        CallJuneControl()
    }
}

// MARK: Today on the Home Screen and Lock Screen

struct GlanceEntry: TimelineEntry {
    enum State: Equatable { case ready(Glance), notConnected, unavailable }
    var date: Date
    var state: State
}

/// Reads `GET /glance` with the connection the app saved for the extensions (the shared Keychain group). Without one
/// (not paired, or a build that can't share it) the widget says to open June.
struct GlanceProvider: TimelineProvider {
    func placeholder(in context: Context) -> GlanceEntry {
        GlanceEntry(date: .now, state: .ready(Glance(date: nil, cards: [.init(id: "p", kind: nil, tag: nil, pebble: "sage", title: "Your day", proposalId: nil)],
                                                      waiting: 1, working: 0, updatedAt: nil)))
    }

    func getSnapshot(in context: Context, completion: @escaping @Sendable (GlanceEntry) -> Void) {
        if context.isPreview { completion(placeholder(in: context)); return }
        Task { completion(await entry()) }
    }

    func getTimeline(in context: Context, completion: @escaping @Sendable (Timeline<GlanceEntry>) -> Void) {
        Task {
            let current = await entry()
            // Ask again in a quarter of an hour; the system decides when it really does.
            completion(Timeline(entries: [current], policy: .after(.now.addingTimeInterval(15 * 60))))
        }
    }

    private func entry() async -> GlanceEntry {
        let connection = KeychainSharedConnectionStore().load()
        guard connection != nil else { return GlanceEntry(date: .now, state: .notConnected) }
        do { return GlanceEntry(date: .now, state: .ready(try await GlanceFetch.fetch(connection: connection))) }
        catch { return GlanceEntry(date: .now, state: .unavailable) }
    }
}

struct TodayGlanceWidget: Widget {
    var body: some WidgetConfiguration {
        StaticConfiguration(kind: "io.github.gi-os.june.today", provider: GlanceProvider()) { entry in
            GlanceView(entry: entry)
                .containerBackground(.fill.tertiary, for: .widget)
                .widgetURL(URL(string: "june://today"))
        }
        .configurationDisplayName("Today")
        .description("What is waiting for you, and Today's top cards.")
        .supportedFamilies([.systemSmall, .systemMedium, .accessoryRectangular, .accessoryInline, .accessoryCircular])
    }
}

struct GlanceView: View {
    @Environment(\.widgetFamily) private var family
    let entry: GlanceEntry

    var body: some View {
        switch entry.state {
        case .notConnected: message("Open June to connect")
        case .unavailable: message("June is out of reach")
        case .ready(let glance): ready(glance)
        }
    }

    private func message(_ text: String) -> some View {
        Text(text).font(.footnote).multilineTextAlignment(.leading)
    }

    @ViewBuilder
    private func ready(_ glance: Glance) -> some View {
        switch family {
        case .accessoryInline:
            Text(glance.headline).privacySensitive()
        case .accessoryCircular:
            VStack(spacing: 0) {
                Text("\(glance.waiting)").font(.title2.bold())
                Text("waiting").font(.caption2)
            }
        case .accessoryRectangular:
            VStack(alignment: .leading, spacing: 2) {
                Text(glance.waiting > 0 ? "\(glance.waiting) waiting" : "June").font(.headline)
                // The titles may be on a Lock Screen: the system hides them while the phone is locked if you chose that.
                if let first = glance.cards.first { Text(first.title).font(.caption).lineLimit(2).privacySensitive() }
            }
        case .systemSmall:
            VStack(alignment: .leading, spacing: 6) {
                Text("Today").font(.caption.weight(.semibold)).foregroundStyle(.secondary)
                Text(glance.waiting > 0 ? "\(glance.waiting)" : "—").font(.largeTitle.bold())
                Text(glance.waiting > 0 ? "waiting for you" : "Nothing waiting").font(.footnote)
                Spacer(minLength: 0)
            }
        default:
            VStack(alignment: .leading, spacing: 6) {
                HStack {
                    Text("Today").font(.caption.weight(.semibold)).foregroundStyle(.secondary)
                    Spacer()
                    if glance.waiting > 0 { Text("\(glance.waiting) waiting").font(.caption.weight(.semibold)) }
                    if glance.working > 0 { Text("\(glance.working) working").font(.caption).foregroundStyle(.secondary) }
                }
                ForEach(glance.cards.prefix(3)) { card in
                    HStack(spacing: 6) {
                        Circle().fill(dot(card.pebble)).frame(width: 8, height: 8)
                        Text(card.title).font(.footnote).lineLimit(1).privacySensitive()
                    }
                }
                if glance.cards.isEmpty { Text(Glance.nothingToday).font(.footnote) }
                Spacer(minLength: 0)
            }
        }
    }

    private func dot(_ pebble: String?) -> Color {
        switch pebble {
        case "sage": .green
        case "ochre": .orange
        case "mist": .blue
        case "lilac": .purple
        default: .red
        }
    }
}

// MARK: Live Activity

#if canImport(ActivityKit) && !targetEnvironment(macCatalyst)
struct JuneLiveActivityWidget: Widget {
    var body: some WidgetConfiguration {
        ActivityConfiguration(for: JuneLiveAttributes.self) { context in
            LiveLockScreenView(attributes: context.attributes, state: context.state)
                .padding()
                .widgetURL(URL(string: context.attributes.link))
        } dynamicIsland: { context in
            DynamicIsland {
                DynamicIslandExpandedRegion(.leading) { Image(systemName: LiveText.symbol(context.state)) }
                DynamicIslandExpandedRegion(.trailing) {
                    if let eta = context.state.eta { Text(eta, style: .time).font(.caption) }
                }
                DynamicIslandExpandedRegion(.center) { Text(context.attributes.title).font(.headline).lineLimit(1) }
                DynamicIslandExpandedRegion(.bottom) {
                    Text(LiveText.line(attributes: context.attributes, state: context.state)).font(.subheadline)
                }
            } compactLeading: {
                Image(systemName: LiveText.symbol(context.state))
            } compactTrailing: {
                if let step = context.state.step, let steps = context.attributes.steps { Text("\(step)/\(steps.count)").font(.caption2) }
            } minimal: {
                Image(systemName: LiveText.symbol(context.state))
            }
            .widgetURL(URL(string: context.attributes.link))
        }
    }
}

#endif

struct LiveLockScreenView: View {
    let attributes: JuneLiveAttributes
    let state: JuneLiveAttributes.ContentState

    var body: some View {
        HStack(spacing: 12) {
            Image(systemName: LiveText.symbol(state)).font(.title2)
            VStack(alignment: .leading, spacing: 2) {
                Text(attributes.title).font(.headline).lineLimit(1)
                Text(LiveText.line(attributes: attributes, state: state)).font(.subheadline).foregroundStyle(.secondary)
            }
            Spacer(minLength: 0)
            if let eta = state.eta, !state.isFinished { Text(eta, style: .time).font(.subheadline.monospacedDigit()) }
        }
    }
}

/// Words for a Live Activity: the status and the current step's name.
enum LiveText {
    static func symbol(_ state: JuneLiveAttributes.ContentState) -> String {
        switch state.status {
        case .working: "hourglass"
        case .needsYou: "hand.raised"
        case .done: "checkmark.circle"
        case .failed: "exclamationmark.triangle"
        }
    }

    static func line(attributes: JuneLiveAttributes, state: JuneLiveAttributes.ContentState) -> String {
        switch state.status {
        case .needsYou: return "Needs your OK"
        case .failed: return "Did not finish"
        case .done: return attributes.steps?.last ?? "Done"
        case .working: return attributes.stepName(for: state) ?? "Working"
        }
    }
}

// MARK: Control Center

struct CallJuneControl: ControlWidget {
    var body: some ControlWidgetConfiguration {
        StaticControlConfiguration(kind: "io.github.gi-os.june.call") {
            ControlWidgetButton(action: CallJuneIntent()) {
                Label("Call June", systemImage: "phone.fill")
            }
        }
        .displayName("Call June")
        .description("Starts a call with June.")
    }
}
