import SwiftUI

/// What the blocks can ask of their app: run an action, and know whether one is already running.
struct AppContext {
    var busy: Bool
    /// A suggested app only shows its view until it is kept: its rows, buttons and forms do nothing (the server says `409`).
    var locked = false
    var run: @MainActor (_ action: String, _ values: [String: String]?) async -> AppsStore.Outcome
}

/// The blocks of one app, top to bottom. Every block type has its own native view below.
struct AppBlocksView: View {
    let blocks: [Block]
    let context: AppContext

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            // Blocks have no ids; position is their identity, and a form keeps its own state by its `id`.
            ForEach(Array(blocks.enumerated()), id: \.offset) { _, block in
                AppBlockView(block: block, context: context)
                    .frame(maxWidth: .infinity, alignment: .leading)
            }
        }
    }
}

struct AppBlockView: View {
    let block: Block
    let context: AppContext

    var body: some View {
        switch block {
        case .heading(let text):
            Text(text)
                .serif(22, relativeTo: .title2)
                .foregroundStyle(Color.ink)
                .padding(.top, 6)
                .accessibilityAddTraits(.isHeader)
        case .text(let text, let style):
            Text(text)
                .font(style == .caption ? .footnote : .body)
                .foregroundStyle(style == .caption ? Color.ink2 : Color.ink)
                .fixedSize(horizontal: false, vertical: true)
        case .stats(let items):
            AppStatsView(items: items)
        case .progress(let label, let value, let max, let detail, let tone):
            AppProgressView(label: label, value: value, maxValue: max, detail: detail, tone: tone ?? .neutral)
        case .list(let items, let empty):
            AppListView(items: items, empty: empty, context: context)
        case .table(let columns, let rows):
            AppTableView(columns: columns, rows: rows)
        case .chart(let kind, let points, let unit):
            AppChartView(kind: kind, points: points, unit: unit)
        case .form(let id, let fields, let submit):
            AppFormView(fields: fields, submit: submit, context: context).id(id)
        case .buttons(let items):
            AppButtonsView(items: items, context: context)
        case .divider:
            Rectangle().fill(Color.line).frame(height: 1).padding(.vertical, 4).accessibilityHidden(true)
        }
    }
}

// MARK: Tone

extension Color {
    /// The darkest pebble blue, for neutral bars and lines (3:1 on paper).
    static let mistDeep = Color(hex: 0x5D7690)
}

extension Tone {
    /// Bars and lines.
    var fill: Color {
        switch self {
        case .neutral: .mistDeep
        case .good: .sageDeep
        case .warn: Color(hex: 0xC9933F)
        case .bad: .clay
        }
    }

    /// Text on paper or a card.
    var text: Color {
        switch self {
        case .neutral: .ink
        case .good: .sageText
        case .warn: .ochreText
        case .bad: .clayText
        }
    }

    /// Words for VoiceOver, so a tone never depends on its color.
    var spoken: String? {
        switch self {
        case .neutral, .good: nil
        case .warn: "warning"
        case .bad: "problem"
        }
    }
}

// MARK: Stats

private struct AppStatsView: View {
    let items: [Block.Stat]
    @Environment(\.dynamicTypeSize) private var typeSize

    /// Side by side while the text is small enough for the tiles to share a row, one under another beyond that.
    /// (The size decides, not `ViewThatFits`: the accessibility audit can't scale text inside it.)
    private var sideBySide: Bool {
        switch items.count {
        case 1: true
        case 2: typeSize <= .xLarge
        default: typeSize <= .large
        }
    }

    var body: some View {
        if sideBySide {
            HStack(alignment: .top, spacing: 10) { tiles }.fixedSize(horizontal: false, vertical: true)
        } else {
            VStack(spacing: 10) { tiles }
        }
    }

    private var tiles: some View {
        ForEach(Array(items.enumerated()), id: \.offset) { _, item in
            PaperCard(radius: 16) {
                VStack(alignment: .leading, spacing: 2) {
                    Text(item.label).font(.caption).foregroundStyle(Color.ink2)
                    Text(item.value)
                        .serif(24, relativeTo: .title2)
                        .foregroundStyle(item.tone == nil || item.tone == .neutral ? Color.ink : item.tone!.text)
                    if let detail = item.detail {
                        Text(detail).font(.caption).foregroundStyle(Color.ink2)
                    }
                }
                .padding(12)
                .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
                .accessibilityElement(children: .combine)
                .accessibilityLabel([item.label, item.value, item.detail, item.tone?.spoken].compactMap { $0 }.joined(separator: ", "))
                .accessibilityIdentifier("stat-\(item.label)")
            }
        }
    }
}

// MARK: Progress

private struct AppProgressView: View {
    let label: String
    let value: Double
    let maxValue: Double
    let detail: String?
    let tone: Tone
    @Environment(\.dynamicTypeSize) private var typeSize

    private var fraction: Double {
        guard maxValue > 0, value.isFinite, maxValue.isFinite else { return 0 }
        return min(max(value / maxValue, 0), 1)
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            if typeSize.isAccessibilitySize {
                VStack(alignment: .leading, spacing: 2) { title; note }
            } else {
                HStack(alignment: .firstTextBaseline) { title; Spacer(minLength: 8); note }
            }
            GeometryReader { geo in
                ZStack(alignment: .leading) {
                    Capsule().fill(Color.chip)
                    Capsule().fill(tone.fill).frame(width: geo.size.width * fraction)
                }
            }
            .frame(height: 10)
            .overlay(Capsule().stroke(Color.chipLine, lineWidth: 1))
        }
        .accessibilityElement(children: .ignore)
        .accessibilityLabel(label)
        .accessibilityValue([("\(Int((fraction * 100).rounded())) percent"), detail, tone.spoken].compactMap { $0 }.joined(separator: ", "))
    }

    private var title: some View {
        Text(label).font(.subheadline.weight(.medium)).foregroundStyle(Color.ink)
    }

    @ViewBuilder private var note: some View {
        if let detail {
            Text(detail).font(.caption).foregroundStyle(tone == .neutral ? Color.ink2 : tone.text)
        }
    }
}

// MARK: List

private struct AppListView: View {
    let items: [Block.Row]
    let empty: String?
    let context: AppContext
    @Environment(\.dynamicTypeSize) private var typeSize

    var body: some View {
        if items.isEmpty {
            if let empty {
                Text(empty).font(.subheadline).foregroundStyle(Color.ink2)
                    .frame(maxWidth: .infinity, minHeight: 44, alignment: .leading)
                    .padding(.horizontal, 4)
            }
        } else {
            PaperCard(radius: 16) {
                VStack(spacing: 0) {
                    ForEach(Array(items.enumerated()), id: \.offset) { index, item in
                        if index > 0 { Rectangle().fill(Color.line).frame(height: 1).accessibilityHidden(true) }
                        row(item)
                    }
                }
            }
        }
    }

    @ViewBuilder private func row(_ item: Block.Row) -> some View {
        if let action = item.actionId {
            Button {
                guard !context.busy, !context.locked else { return }
                Task { _ = await context.run(action, nil) }
            } label: { label(item, tappable: true) }
            .buttonStyle(.plain)
            .accessibilityElement(children: .combine)
        } else {
            label(item, tappable: false).accessibilityElement(children: .combine)
        }
    }

    private func label(_ item: Block.Row, tappable: Bool) -> some View {
        HStack(alignment: .firstTextBaseline, spacing: 10) {
            VStack(alignment: .leading, spacing: 1) {
                Text(item.title).font(.subheadline).foregroundStyle(Color.ink)
                if let detail = item.detail { Text(detail).font(.caption).foregroundStyle(Color.ink2) }
                // At accessibility sizes there is no room beside the title, so the value goes under it.
                if typeSize.isAccessibilitySize, let value = item.value { valueText(value, tone: item.tone) }
            }
            Spacer(minLength: 8)
            if !typeSize.isAccessibilitySize, let value = item.value { valueText(value, tone: item.tone) }
            if tappable {
                Image(systemName: "chevron.right").font(.caption.weight(.semibold)).foregroundStyle(Color.ink3)
                    .accessibilityHidden(true)
            }
        }
        .padding(.horizontal, 14)
        .padding(.vertical, 10)
        .frame(minHeight: 44)
        .contentShape(Rectangle())
    }

    private func valueText(_ value: String, tone: Tone?) -> some View {
        Text(value).font(.subheadline.monospacedDigit()).foregroundStyle((tone ?? .neutral).text)
            .multilineTextAlignment(typeSize.isAccessibilitySize ? .leading : .trailing)
    }
}

// MARK: Table

private struct AppTableView: View {
    let columns: [String]
    let rows: [[String]]
    @Environment(\.dynamicTypeSize) private var typeSize

    private var count: Int { max(columns.count, rows.map(\.count).max() ?? 0) }

    /// A column of numbers lines up on its right edge.
    private func isNumeric(_ column: Int) -> Bool {
        let cells = rows.compactMap { column < $0.count ? $0[column] : nil }.filter { !$0.isEmpty }
        return !cells.isEmpty && cells.allSatisfy { cell in
            cell.drop { "$€£¥+-−( ".contains($0) }.first?.isNumber ?? false
        }
    }

    var body: some View {
        if count > 0 {
            PaperCard(radius: 16) {
                // Columns share the width, so at large text sizes each row stacks its cells instead of clipping them.
                Group { typeSize > .xLarge ? AnyView(stacked) : AnyView(grid) }
                    .padding(14)
                    .frame(maxWidth: .infinity, alignment: .leading)
            }
        }
    }

    private var grid: some View {
        Grid(alignment: .topLeading, horizontalSpacing: 12, verticalSpacing: 8) {
            if !columns.isEmpty {
                GridRow {
                    ForEach(0..<count, id: \.self) { c in
                        Text(c < columns.count ? columns[c] : "")
                            .font(.caption.weight(.semibold)).foregroundStyle(Color.ink2)
                            .gridColumnAlignment(isNumeric(c) ? .trailing : .leading)
                            .accessibilityHidden(true)
                    }
                }
                Rectangle().fill(Color.line).frame(height: 1).accessibilityHidden(true)
            }
            ForEach(Array(rows.enumerated()), id: \.offset) { _, row in
                GridRow {
                    ForEach(0..<count, id: \.self) { c in
                        let cell = c < row.count ? row[c] : ""
                        Text(cell).font(.subheadline.monospacedDigit()).foregroundStyle(Color.ink)
                            .multilineTextAlignment(isNumeric(c) ? .trailing : .leading)
                            .fixedSize(horizontal: false, vertical: true)
                            .gridColumnAlignment(isNumeric(c) ? .trailing : .leading)
                            // Each cell names its column, since the header row is not read.
                            .accessibilityLabel(label(cell, column: c))
                    }
                }
            }
        }
    }

    /// One block for each row: the first cell as its title under its column name, the others as "Column: value".
    /// With no rows, the column names stand alone.
    private var stacked: some View {
        VStack(alignment: .leading, spacing: 12) {
            if rows.isEmpty {
                ForEach(0..<count, id: \.self) { c in
                    Text(c < columns.count ? columns[c] : "")
                        .font(.caption.weight(.semibold)).foregroundStyle(Color.ink2)
                }
            }
            ForEach(Array(rows.enumerated()), id: \.offset) { index, row in
                if index > 0 { Rectangle().fill(Color.line).frame(height: 1).accessibilityHidden(true) }
                VStack(alignment: .leading, spacing: 2) {
                    ForEach(0..<count, id: \.self) { c in
                        let cell = c < row.count ? row[c] : ""
                        if c == 0 {
                            if !columns.isEmpty, !columns[0].isEmpty {
                                Text(columns[0]).font(.caption).foregroundStyle(Color.ink2)
                            }
                            Text(cell).font(.subheadline.weight(.semibold)).foregroundStyle(Color.ink)
                        } else {
                            Text(label(cell, column: c)).font(.subheadline.monospacedDigit()).foregroundStyle(Color.ink2)
                        }
                    }
                }
                .frame(maxWidth: .infinity, alignment: .leading)
            }
        }
    }

    private func label(_ cell: String, column c: Int) -> String {
        c > 0 && c < columns.count && !columns[c].isEmpty ? "\(columns[c]): \(cell)" : cell
    }
}

// MARK: Buttons

private struct AppButtonsView: View {
    let items: [Block.ButtonItem]
    let context: AppContext
    @Environment(\.dynamicTypeSize) private var typeSize

    var body: some View {
        if items.count <= 2, typeSize <= .xLarge {
            HStack(spacing: 10) { buttons }
        } else {
            VStack(spacing: 10) { buttons }
        }
    }

    private var buttons: some View {
        ForEach(Array(items.enumerated()), id: \.offset) { _, item in
            AppActionButton(item: item, context: context)
        }
    }
}

private struct AppActionButton: View {
    let item: Block.ButtonItem
    let context: AppContext
    @State private var confirming = false

    var body: some View {
        Button {
            if item.resolvedStyle == .destructive { confirming = true } else { run() }
        } label: {
            Text(item.label).frame(maxWidth: .infinity, minHeight: 44)
        }
        .buttonStyle(style)
        .disabled(context.busy || context.locked)
        // A destructive button asks first.
        .alert("\(item.label)?", isPresented: $confirming) {
            Button("Cancel", role: .cancel) {}
            Button(item.label, role: .destructive) { run() }
        }
    }

    private func run() {
        Task { _ = await context.run(item.actionId, nil) }
    }

    private var style: PillButtonStyle {
        switch item.resolvedStyle {
        case .primary: PillButtonStyle(fill: .ink, foreground: .cream, height: 48)
        case .plain: PillButtonStyle(fill: .card, foreground: .ink, height: 48)
        case .destructive: PillButtonStyle(fill: .card, foreground: .clayText, height: 48)
        }
    }
}
