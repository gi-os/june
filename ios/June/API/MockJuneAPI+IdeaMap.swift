import Foundation

/// The sample idea map: about 60 pages in six groups, with links inside a group and a few between groups.
/// Every name here is invented.
enum SampleIdeaMap {
    struct Page: Sendable {
        var id: String
        var title: String
        var subtitle: String
        var warn = false
    }

    struct Group: Sendable {
        var id: String
        var title: String
        var pebble: Pebble
        var pages: [Page]
    }

    private static func page(_ id: String, _ title: String, _ subtitle: String, warn: Bool = false) -> Page {
        Page(id: "pg_\(id)", title: title, subtitle: subtitle, warn: warn)
    }

    static let groups: [Group] = [
        Group(id: "board_home", title: "home lab", pebble: .sage, pages: [
            page("gpu_box", "Model server", "Runs the model · 128 GB"),
            page("mac_mini", "Mac mini", "Wi-Fi drops overnight", warn: true),
            page("home_server", "Home server", "Always on · runs June"),
            page("gpu_setup", "Model server notes", "Steps to get it ready"),
            page("router", "Router", "Reserve two addresses"),
            page("backup_drive", "Backup drive", "Weekly copy on Sunday"),
            page("printer", "Printer", "Low on black ink", warn: true),
            page("smart_plugs", "Smart plugs", "Four in the living room"),
            page("network_shelf", "Network shelf", "Needs a longer cable"),
            page("media_library", "Media library", "Films and family videos"),
            page("power_strip", "Power strip", "The one with the switch")
        ]),
        Group(id: "board_promises", title: "promises", pebble: .clay, pages: [
            page("call_plumber", "Call the plumber", "About the kitchen tap"),
            page("library_books", "Return the library books", "Due on Friday", warn: true),
            page("send_photos", "Send Robin the photos", "From the lake weekend"),
            page("renew_passport", "Renew the passport", "Before the spring trip"),
            page("book_dentist", "Book the dentist", "A checkup is due"),
            page("bike_light", "Fix the bike light", "New battery or new light"),
            page("reply_landlord", "Reply to the landlord", "About the boiler visit"),
            page("water_plants", "Water the plants next door", "While they are away")
        ]),
        Group(id: "board_travel", title: "travel", pebble: .ochre, pages: [
            page("lake_weekend", "Lake weekend", "Two nights at the cabin"),
            page("coast_trip", "Coast trip in spring", "A week by train"),
            page("train_passes", "Train passes", "Cheaper before March"),
            page("packing_list", "Packing list", "The short one"),
            page("trip_budget", "Trip budget", "Split with Robin"),
            page("cabin_booking", "Cabin booking", "Paid in part"),
            page("ferry_times", "Ferry times", "First boat at seven"),
            page("hiking_route", "Hiking route", "Four hours, one steep part"),
            page("travel_insurance", "Travel insurance", "Runs out in May"),
            page("phone_abroad", "Phone plan abroad", "Check the daily price")
        ]),
        Group(id: "board_ideas", title: "ideas", pebble: .lilac, pages: [
            page("shed_office", "Garden shed office", "A desk by the window"),
            page("weekly_review", "Weekly review", "Sunday evening, twenty minutes"),
            page("reading_list", "Reading list", "Nine books waiting"),
            page("recipe_notebook", "Recipe notebook", "The ones worth repeating"),
            page("photo_book", "Photo book", "One for each year"),
            page("birthday_surprise", "Birthday surprise", "Keep it quiet"),
            page("bake_bread", "Learn to bake bread", "Start with a plain loaf"),
            page("balcony_herbs", "Balcony herbs", "Basil, mint and thyme"),
            page("morning_routine", "Morning routine", "Walk before the phone"),
            page("podcast_notes", "Podcast notes", "Three episodes to finish"),
            page("budget_app", "Budget tracker app", "June could make this"),
            page("winter_project", "Winter project", "Sort the old photos")
        ]),
        Group(id: "board_people", title: "people", pebble: .mist, pages: [
            page("robin", "Robin", "Travels with you"),
            page("sam", "Sam", "Runs on Saturdays"),
            page("alex", "Alex", "Knows about networks"),
            page("jordan", "Jordan", "Hosts the book club"),
            page("neighbors", "The neighbors", "Away until the tenth"),
            page("book_club", "Book club", "First Thursday of the month"),
            page("running_group", "Running group", "Saturday at nine"),
            page("family_dinner", "Family dinner", "Every other Sunday"),
            page("landlord", "Landlord", "Answers in the morning"),
            page("plumber", "Plumber", "Comes on weekdays")
        ]),
        Group(id: "board_health", title: "health", pebble: .sage, pages: [
            page("running_plan", "Running plan", "Three runs a week"),
            page("sleep", "Sleep", "Better before midnight"),
            page("dentist", "Dentist", "Last visit in spring"),
            page("eye_test", "Eye test", "Every two years"),
            page("stretching", "Stretching", "Ten minutes after a run"),
            page("meal_plan", "Meal plan", "Cook twice, eat four times"),
            page("water", "Water", "A glass with every meal"),
            page("vitamins", "Vitamins", "With breakfast"),
            page("checkup", "Yearly checkup", "Book in January")
        ])
    ]

    /// Pairs of page ids, without the `pg_` in front.
    private static let pairs: [(String, String)] = [
        // home lab
        ("gpu_box", "mac_mini"), ("home_server", "gpu_box"), ("gpu_setup", "gpu_box"), ("gpu_setup", "home_server"),
        ("router", "gpu_box"), ("router", "mac_mini"), ("router", "home_server"), ("router", "network_shelf"),
        ("router", "smart_plugs"), ("router", "printer"), ("backup_drive", "home_server"), ("media_library", "home_server"),
        ("media_library", "backup_drive"), ("power_strip", "network_shelf"), ("power_strip", "gpu_box"), ("printer", "mac_mini"),
        // promises
        ("call_plumber", "reply_landlord"), ("renew_passport", "book_dentist"), ("library_books", "bike_light"),
        ("send_photos", "water_plants"),
        // travel
        ("lake_weekend", "cabin_booking"), ("lake_weekend", "packing_list"), ("lake_weekend", "hiking_route"),
        ("lake_weekend", "trip_budget"), ("coast_trip", "train_passes"), ("coast_trip", "ferry_times"),
        ("coast_trip", "packing_list"), ("coast_trip", "trip_budget"), ("coast_trip", "travel_insurance"),
        ("coast_trip", "phone_abroad"), ("trip_budget", "cabin_booking"), ("trip_budget", "train_passes"),
        ("hiking_route", "packing_list"),
        // ideas
        ("weekly_review", "morning_routine"), ("weekly_review", "reading_list"), ("weekly_review", "budget_app"),
        ("weekly_review", "podcast_notes"), ("recipe_notebook", "bake_bread"), ("recipe_notebook", "balcony_herbs"),
        ("photo_book", "winter_project"), ("photo_book", "birthday_surprise"), ("shed_office", "winter_project"),
        ("reading_list", "podcast_notes"), ("bake_bread", "balcony_herbs"),
        // people
        ("robin", "sam"), ("robin", "family_dinner"), ("sam", "running_group"), ("jordan", "book_club"),
        ("alex", "jordan"), ("neighbors", "landlord"), ("landlord", "plumber"), ("book_club", "robin"),
        // health
        ("running_plan", "stretching"), ("running_plan", "sleep"), ("meal_plan", "water"), ("meal_plan", "vitamins"),
        ("checkup", "dentist"), ("checkup", "eye_test"), ("sleep", "vitamins"), ("checkup", "running_plan"),
        // between groups
        ("call_plumber", "plumber"), ("reply_landlord", "landlord"), ("send_photos", "robin"), ("send_photos", "lake_weekend"),
        ("water_plants", "neighbors"), ("renew_passport", "coast_trip"), ("book_dentist", "dentist"),
        ("trip_budget", "robin"), ("trip_budget", "budget_app"), ("lake_weekend", "robin"), ("photo_book", "lake_weekend"),
        ("birthday_surprise", "robin"), ("reading_list", "book_club"), ("library_books", "reading_list"),
        ("running_plan", "running_group"), ("running_plan", "sam"), ("meal_plan", "recipe_notebook"),
        ("morning_routine", "sleep"), ("alex", "router"), ("shed_office", "power_strip"), ("budget_app", "home_server"),
        ("media_library", "photo_book"), ("bike_light", "running_group"), ("family_dinner", "recipe_notebook")
    ]

    static let links: [Board.Link] = pairs.map { Board.Link(from: "pg_\($0.0)", to: "pg_\($0.1)") }

    static func boards() -> [Board] { boards(groups, links) }

    /// "Quiet harbor 1", "Small harbor 1" and so on: a different title for each page of the generated map.
    static func generatedTitle(_ i: Int) -> String {
        let first = ["Quiet", "Small", "Old", "New", "Late", "Early", "Long", "Short", "Blue", "Green", "Warm", "Cold"]
        let second = ["harbor", "window", "garden", "letter", "bridge", "kettle", "ladder", "meadow", "lantern", "orchard",
                      "notebook", "station"]
        return "\(first[i % first.count]) \(second[(i / first.count) % second.count]) \(i / (first.count * second.count) + 1)"
    }

    /// A larger map for tests: `count` pages in groups of about forty, each page linked to one or two earlier pages of
    /// its group (so a few pages gather many links) and now and then to a page of another group. The same count always
    /// gives the same map.
    static func generated(count: Int) -> [Board] {
        let names = ["garden", "kitchen", "reading", "trips", "work", "music", "house", "friends", "money", "sport",
                     "school", "plans", "repairs", "films", "recipes", "walks"]
        var seed: UInt64 = 0x9E37_79B9_7F4A_7C15
        func next(_ below: Int) -> Int {
            seed = seed &* 6_364_136_223_846_793_005 &+ 1_442_695_040_888_963_407
            return Int((seed >> 33) % UInt64(max(below, 1)))
        }
        let groupCount = max(1, min(names.count, (count + 39) / 40))
        var made: [Group] = (0..<groupCount).map {
            Group(id: "board_gen_\($0)", title: names[$0], pebble: Pebble.allCases[$0 % Pebble.allCases.count], pages: [])
        }
        var placed: [(group: Int, place: Int)] = []
        var links: [Board.Link] = []
        for i in 0..<max(count, 0) {
            // Uneven groups: the first ones are larger.
            let g = min(next(groupCount), next(groupCount))
            let id = "pg_gen_\(i)"
            let mates = made[g].pages
            made[g].pages.append(Page(id: id, title: generatedTitle(i), subtitle: "Page \(i + 1) of the test map"))
            if !mates.isEmpty {
                for _ in 0..<(1 + (next(3) == 0 ? 1 : 0)) {
                    links.append(Board.Link(from: id, to: mates[min(next(mates.count), next(mates.count))].id))
                }
            }
            if !placed.isEmpty, next(14) == 0 {
                let other = placed[next(placed.count)]
                if other.group != g { links.append(Board.Link(from: id, to: made[other.group].pages[other.place].id)) }
            }
            placed.append((g, made[g].pages.count - 1))
        }
        return boards(made, links)
    }

    /// The links go on the board of the page they start from. Where a page sits on its board is no longer drawn; the
    /// numbers only keep the shape of what a server sends.
    private static func boards(_ groups: [Group], _ links: [Board.Link]) -> [Board] {
        var home: [String: Int] = [:]
        for (g, group) in groups.enumerated() { for page in group.pages { home[page.id] = g } }
        return groups.enumerated().map { g, group in
            let items = group.pages.enumerated().map { k, page -> Board.Item in
                let turn = Double(k) / Double(max(group.pages.count, 1)) * 2 * .pi
                return Board.Item(pageId: page.id, title: page.title, subtitle: page.subtitle, status: page.warn ? .warn : .ok,
                                  x: 0.5 + 0.5 * cos(turn), y: 0.5 + 0.5 * sin(turn))
            }
            return Board(id: group.id, title: group.title, pebble: group.pebble, count: items.count, items: items,
                         links: links.filter { home[$0.from] == g }, notes: [])
        }
    }

    /// A page for every sample node, so Open on its card shows something: the line from the map, one fact, and its links.
    static func pages(except taken: Set<String>) -> [WikiPage] {
        var titles: [String: String] = [:]
        for group in groups { for page in group.pages { titles[page.id] = page.title } }
        var linked: [String: [String]] = [:]
        for link in links {
            linked[link.from, default: []].append(link.to)
            linked[link.to, default: []].append(link.from)
        }
        let updated = DayKey.date("2026-11-28") ?? .now
        return groups.flatMap { group in
            group.pages.filter { !taken.contains($0.id) }.map { page in
                WikiPage(id: page.id, title: page.title, summary: "\(page.subtitle).",
                         facts: [.init(id: "f_\(page.id)", date: "2026-11-28", text: "Filed under \(group.title).", source: nil, setBy: .june)],
                         history: [],
                         links: (linked[page.id] ?? []).map { .init(id: $0, title: titles[$0] ?? $0) },
                         updatedAt: updated, images: [])
            }
        }
    }

    /// A page for a node of the generated test map.
    static func generatedPage(id: String) -> WikiPage? {
        guard id.hasPrefix("pg_gen_"), let n = Int(id.dropFirst("pg_gen_".count)) else { return nil }
        return WikiPage(id: id, title: generatedTitle(n), summary: "Page \(n + 1) of the test map.", facts: [], history: [],
                        links: [], updatedAt: DayKey.date("2026-11-28") ?? .now, images: [])
    }
}
