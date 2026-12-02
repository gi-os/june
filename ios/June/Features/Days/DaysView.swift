import SwiftUI

struct DaysView: View {
    @Environment(AppStore.self) private var store
    @Environment(MeetingsStore.self) private var meetings
    @Environment(\.dynamicTypeSize) private var typeSize

    private var key: String { store.selectedDay ?? store.todayKey }
    private var week: [String] { (0..<7).map { DayKey.shift(store.todayKey, days: $0 - 6) } }

    var body: some View {
        VStack(spacing: 0) {
            header
                .padding(.horizontal, 20)
                .padding(.top, 6)
            weekStrip
                .padding(.horizontal, 14)
                .padding(.top, 14)
            DaySheet(page: store.dayPages[key], meetings: meetings.meetings, onOpenMeeting: { store.meetingRoute = $0 })
                .padding(.horizontal, 12)
                .padding(.top, 12)
                .padding(.bottom, 8)
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .top)
        .background(Color(hex: 0xECE4D8).ignoresSafeArea())
        .toolbar {
            ToolbarItemGroup(placement: .topBarTrailing) {
                Button { store.selectedDay = DayKey.shift(key, days: -1) } label: { Image(systemName: "chevron.left") }
                    .accessibilityLabel("Previous day")
                Button { store.selectedDay = DayKey.shift(key, days: 1) } label: { Image(systemName: "chevron.right") }
                    .accessibilityLabel("Next day")
                    .disabled(key >= store.todayKey)
            }
        }
        .toolbarBackground(.hidden, for: .navigationBar)
        .navigationBarTitleDisplayMode(.inline)
        .task(id: key) { await store.loadDay(key) }
        .task(id: key) { await meetings.load(date: key) }
        .task {
            if let id = store.launchMeetingID {
                store.launchMeetingID = nil
                if store.meetingRoute == nil { store.meetingRoute = id }
            }
        }
    }

    private var header: some View {
        let page = store.dayPages[key]
        let moon = page.map { Label(moonLabel($0.moon), systemImage: moonSymbol($0.moon)).font(.caption).foregroundStyle(Color.ink3) }
        let day = Text(DayKey.dayNumber(key)).serif(72, relativeTo: .largeTitle)
            .lineLimit(1)
            .accessibilityHidden(true)
        let names = VStack(alignment: .leading, spacing: 2) {
            Text(DayKey.weekdayWide(key)).font(.subheadline.weight(.semibold))
            Text(DayKey.monthYear(key)).font(.footnote).foregroundStyle(Color.ink3)
        }
        .accessibilityElement(children: .combine)
        .accessibilityLabel(DayKey.ariaDay(key))
        return Group {
            if typeSize.isAccessibilitySize {
                VStack(alignment: .leading, spacing: 4) {
                    day
                    names
                    moon
                }
                .frame(maxWidth: .infinity, alignment: .leading)
            } else {
                HStack(alignment: .bottom, spacing: 12) {
                    day
                    names.padding(.bottom, 2).layoutPriority(1)
                    Spacer(minLength: 0)
                    moon.multilineTextAlignment(.trailing).padding(.bottom, 4)
                }
            }
        }
    }

    private func moonLabel(_ m: DayPage.Moon) -> String {
        switch m {
        case .new: "New moon"
        case .waxing: "Waxing moon"
        case .full: "Full moon"
        case .waning: "Waning moon"
        }
    }

    private func moonSymbol(_ m: DayPage.Moon) -> String {
        switch m {
        case .new: "moonphase.new.moon"
        case .waxing: "moonphase.waxing.gibbous"
        case .full: "moonphase.full.moon"
        case .waning: "moonphase.waning.gibbous"
        }
    }

    private var weekStrip: some View {
        Group {
            if typeSize.isAccessibilitySize {
                // Seven columns no longer fit, so the week scrolls sideways.
                ScrollView(.horizontal, showsIndicators: false) {
                    HStack(spacing: 4) { ForEach(week, id: \.self) { dayButton($0, fixedWidth: false) } }
                }
                .defaultScrollAnchor(.trailing)
            } else {
                HStack(spacing: 4) { ForEach(week, id: \.self) { dayButton($0, fixedWidth: true) } }
            }
        }
        .accessibilityElement(children: .contain)
        .accessibilityLabel("This week")
    }

    private func dayButton(_ day: String, fixedWidth: Bool) -> some View {
        let on = day == key
        return Button {
            store.selectedDay = day
        } label: {
            VStack(spacing: 2) {
                Text(DayKey.weekdayShort(day)).font(.caption)
                    .lineLimit(1)
                    .foregroundStyle(on ? Color.cream.opacity(0.8) : Color.ink3)
                Text(DayKey.dayNumber(day)).font(.subheadline.weight(.semibold))
                    .foregroundStyle(on ? Color.cream : Color.ink)
            }
            .padding(.horizontal, fixedWidth ? 0 : 12)
            .frame(maxWidth: fixedWidth ? .infinity : nil, minHeight: 50)
            .background(on ? Color.ink : Color.card, in: RoundedRectangle(cornerRadius: 14, style: .continuous))
            .overlay(RoundedRectangle(cornerRadius: 14, style: .continuous)
                .stroke(on ? Color.ink : Color(hex: 0xE2D8CB), lineWidth: 1))
        }
        .buttonStyle(.plain)
        .accessibilityLabel(DayKey.ariaDay(day))
        .accessibilityAddTraits(on ? [.isSelected] : [])
    }
}

/// Grid-paper sheet with the day's entries.
private struct DaySheet: View {
    @Environment(\.dynamicTypeSize) private var typeSize
    let page: DayPage?
    var meetings: [Meeting] = []
    var onOpenMeeting: (String) -> Void = { _ in }

    var body: some View {
        VStack(spacing: 0) {
            ScrollView {
                VStack(alignment: .leading, spacing: 0) {
                    Group {
                        if typeSize >= .xLarge {
                            VStack(alignment: .leading, spacing: 2) {
                                Text("FILLED IN BY JUNE").font(.caption.weight(.semibold)).tracking(0.6)
                                Text("Calendar · Mail · Chats · Photos").font(.caption)
                            }
                        } else {
                            HStack(spacing: 6) {
                                Text("FILLED IN BY JUNE").font(.caption.weight(.semibold)).tracking(0.6)
                                Spacer(minLength: 4)
                                Text("Calendar · Mail · Chats · Photos").font(.caption)
                            }
                        }
                    }
                    .foregroundStyle(Color.ink3)
                    .background(Color.gridPaper)
                    .padding(.top, 12)

                    Group {
                        if typeSize.isAccessibilitySize, let page {
                            // No room for a side column, so the postcard and mood go under the entries.
                            VStack(alignment: .leading, spacing: 16) {
                                entries.frame(maxWidth: .infinity, alignment: .leading)
                                sideColumn(page)
                            }
                        } else {
                            HStack(alignment: .top, spacing: 8) {
                                entries.frame(maxWidth: .infinity, alignment: .leading)
                                if let page { sideColumn(page) }
                            }
                        }
                    }
                    .padding(.top, 16)

                    if !meetings.isEmpty { meetingsSection.padding(.top, 14) }

                    if let page {
                        Text(page.note)
                            .serif(17, italic: true, relativeTo: .callout)
                            .foregroundStyle(Color.ink3)
                            .frame(maxWidth: .infinity, alignment: .leading)
                            .background(Color.gridPaper)
                            .padding(.top, 10)
                            .overlay(alignment: .top) {
                                Line().stroke(Color(hex: 0xD6CABB), style: StrokeStyle(lineWidth: 1, dash: [4, 3])).frame(height: 1)
                            }
                            .padding(.top, 14)
                            .padding(.bottom, 12)
                    }
                }
                .padding(.horizontal, 14)
            }
            .scrollIndicators(.hidden)
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .background(GridPaper())
        .clipShape(RoundedRectangle(cornerRadius: 18, style: .continuous))
        .shadow(color: Color(hex: 0x3C2814, opacity: 0.08), radius: 1, y: 1)
        .shadow(color: Color(hex: 0x3C2814, opacity: 0.12), radius: 15, y: 14)
    }

    private var meetingsSection: some View {
        VStack(alignment: .leading, spacing: 4) {
            Text("MEETINGS").font(.caption.weight(.semibold)).tracking(0.6).foregroundStyle(Color.ink3)
                .background(Color.gridPaper)
                .accessibilityAddTraits(.isHeader)
            ForEach(meetings) { meeting in
                Button { onOpenMeeting(meeting.id) } label: {
                    HStack(alignment: .top, spacing: 8) {
                        Text(meeting.timeText).font(.caption.weight(.semibold)).foregroundStyle(Color.ink3)
                            .background(Color.gridPaper)
                            .frame(width: 58, alignment: .leading)
                        VStack(alignment: .leading, spacing: 3) {
                            Text(meeting.title).font(.subheadline.weight(.semibold)).foregroundStyle(Color.ink)
                                .multilineTextAlignment(.leading)
                                .background(Color.gridPaper)
                            if !meeting.people.isEmpty {
                                Text(meeting.people.map(\.name).joined(separator: ", "))
                                    .font(.caption).foregroundStyle(Color.ink3)
                                    .background(Color.gridPaper)
                            }
                            if !meeting.chipLabels.isEmpty {
                                ConsentFlow(spacing: 4) {
                                    ForEach(Array(meeting.chipLabels.enumerated()), id: \.offset) { _, label in
                                        MeetingChip(text: label)
                                    }
                                }
                            }
                        }
                        Spacer(minLength: 0)
                    }
                    .padding(.vertical, 6)
                    .frame(maxWidth: .infinity, minHeight: 44, alignment: .leading)
                    .contentShape(Rectangle())
                }
                .buttonStyle(.plain)
                .accessibilityElement(children: .combine)
                .accessibilityHint("Opens the meeting")
            }
        }
    }

    @ViewBuilder private var entries: some View {
        if let page {
            VStack(alignment: .leading, spacing: 0) {
                ForEach(page.entries) { entry in
                    row(time: Self.clock(entry.time), text: entry.text, sub: entry.source?.title,
                        color: entry.ink.inkColor, minHeight: 54)
                }
                ForEach(page.next) { next in
                    row(time: "Next", text: next.text, sub: next.time.map { "Reminder, \($0)" },
                        color: Color.ink3, minHeight: 44)
                }
            }
        } else {
            ProgressView().padding(.top, 40).frame(maxWidth: .infinity)
        }
    }

    /// The contract sends `HH:MM`; the page shows "7:45".
    private static func clock(_ time: String) -> String {
        time.count == 5 && time.hasPrefix("0") ? String(time.dropFirst()) : time
    }

    private func row(time: String, text: String, sub: String?, color: Color, minHeight: CGFloat) -> some View {
        HStack(alignment: .firstTextBaseline, spacing: 0) {
            Text(time).font(.caption.weight(.semibold)).foregroundStyle(Color.ink3)
                .background(Color.gridPaper)
                .frame(width: 42, alignment: .leading)
            VStack(alignment: .leading, spacing: 1) {
                Text(text).font(.hand(19, relativeTo: .title3)).foregroundStyle(color)
                    .lineSpacing(-2)
                if let sub { Text(sub).font(.caption).foregroundStyle(Color.ink3) }
            }
            .background(Color.gridPaper)
        }
        .frame(maxWidth: .infinity, minHeight: minHeight, alignment: .topLeading)
    }

    private func sideColumn(_ page: DayPage) -> some View {
        VStack(spacing: 18) {
            // Taped postcard
            VStack {
                if let photo = page.photos?.first {
                    JuneImage(ref: photo, size: .thumb)
                        .frame(width: 96, height: 96)
                        .overlay(alignment: .bottomTrailing) {
                            let more = (page.photos?.count ?? 1) - 1
                            if more > 0 {
                                Text("+\(more)").font(.caption.weight(.semibold))
                                    .foregroundStyle(Color.cream)
                                    .padding(.horizontal, 6).frame(minHeight: 20)
                                    .background(Color.ink.opacity(0.75), in: Capsule())
                                    .padding(4)
                                    .accessibilityLabel("\(more) more photos")
                            }
                        }
                } else {
                    Image("WaterLilies")
                        .resizable().scaledToFill()
                        .frame(width: 96, height: 96)
                        .clipped()
                        .accessibilityLabel("Postcard of Claude Monet, Water Lilies")
                }
            }
            .padding(EdgeInsets(top: 6, leading: 6, bottom: 18, trailing: 6))
            .background(Color.card)
            .overlay(alignment: .top) { Tape(color: Color(hex: 0xC9933F, opacity: 0.55), rotation: -6).offset(y: -10) }
            .shadow(color: Color(hex: 0x3C2814, opacity: 0.16), radius: 7, y: 6)
            .rotationEffect(.degrees(3))
            .padding(.top, 8)

            if let mood = page.mood {
                VStack(spacing: 4) {
                    Text("MOOD").font(.caption.weight(.semibold)).tracking(0.6).foregroundStyle(Color.ink3)
                        .accessibilityHidden(true)
                    PebbleView(pebble: mood.pebble, width: 40, height: 34)
                    Text(mood.label).font(.caption).foregroundStyle(Color.ink3)
                        .accessibilityLabel("Mood, \(mood.label)")
                }
                .padding(4)
                .background(Color.gridPaper)
            }
        }
        .frame(maxWidth: typeSize.isAccessibilitySize ? .infinity : 112)
    }
}

private struct Tape: View {
    let color: Color
    let rotation: Double
    var body: some View {
        Rectangle().fill(color).frame(width: 52, height: 18).rotationEffect(.degrees(rotation))
    }
}

private struct Line: Shape {
    func path(in rect: CGRect) -> Path {
        var p = Path()
        p.move(to: CGPoint(x: rect.minX, y: rect.midY))
        p.addLine(to: CGPoint(x: rect.maxX, y: rect.midY))
        return p
    }
}

/// 12 pt grid lines on warm paper.
private struct GridPaper: View {
    var body: some View {
        Canvas { ctx, size in
            ctx.fill(Path(CGRect(origin: .zero, size: size)), with: .color(.gridPaper))
            let line = GraphicsContext.Shading.color(Color(hex: 0x968773, opacity: 0.14))
            var x: CGFloat = 0
            while x <= size.width {
                ctx.fill(Path(CGRect(x: x, y: 0, width: 1, height: size.height)), with: line)
                x += 12
            }
            var y: CGFloat = 0
            while y <= size.height {
                ctx.fill(Path(CGRect(x: 0, y: y, width: size.width, height: 1)), with: line)
                y += 12
            }
        }
    }
}

extension String: @retroactive Identifiable { public var id: String { self } }
