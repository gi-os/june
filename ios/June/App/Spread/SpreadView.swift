import SwiftUI

/// One tab's content. On the phone it is just the screen. On wide layouts it is two pages like an
/// two pages: the screen on the left, the detail on the right paper.
struct TabPage: View {
    let tab: JuneTab
    let wide: Bool

    var body: some View {
        if wide {
            GeometryReader { geo in
                let page = max(0, geo.size.width / 2)
                HStack(spacing: 0) {
                    TabScreen(tab: tab)
                        .frame(width: page)
                        .clipped()
                    DetailPane()
                        .frame(width: page)
                }
            }
            .environment(\.juneWide, true)
        } else {
            TabScreen(tab: tab)
        }
    }
}
