# Design

Watercolor, clay, clean. Each screen sits on a Monet painting; paper cards float on top; June's state is a matte clay pebble.

## Principles

- **Paintings as places.** A public-domain Monet behind every screen. Paper cards on top.
- **Clay, not chrome.** Matte pebbles show what June is doing. Nothing shines.
- **One voice.** June speaks in serif. Everything else is plain sans. Handwriting only for the names of groups on the idea map and notes on the day page.

## Colors

| Token | Hex | Use |
|---|---|---|
| paper | `#F5EFE6` | Page ground |
| card | `#FFFCF7` | Cards, bars |
| line | `#E8DFD3` | Card borders |
| ink | `#2A2420` | Text |
| ink-2 | `#645A51` | Secondary text |
| ink-3 | `#4F463F` | Small secondary text, so it keeps 4.5:1 on paper and cards |
| clay | `#B8613F` | Accent, send button, "Awake" pebble |
| clay-text | `#9A4B2E` | Clay text on light |
| ochre | `#E2B56B` | "Thinking" pebble |
| sage | `#A9BCA0` | Home, done, local |
| mist | `#9DB4C8` | Tonight, calm |
| lilac | `#C3B2D3` | "Asleep", overnight, skills |

## Type

| Role | Design font | iOS |
|---|---|---|
| June's voice, headings | Instrument Serif | New York (system serif) |
| Interface, controls | SF Pro (system) | SF Pro (system) |
| Handwriting | Caveat | Bradley Hand |

## Pebbles

Rounded blob (`border-radius: 56% 44% 52% 48% / 60% 55% 45% 40%`), radial gradient light at top left, inner shadow bottom right, soft drop shadow. States: Awake (clay), Thinking (ochre), Asleep (lilac). In a call it slowly changes shape while June talks.

## Screens

| Screen | Painting | What's on it |
|---|---|---|
| Today | Impression, Sunrise | Greeting, 3 cards with thumbs up and down, ask bar |
| Days | none (grid paper) | Week strip, time-stamped entries in colored "ink", taped postcard, mood pebble, June's closing line |
| Chat | Water Lilies | One long conversation, memory chips, tool lines, skill chips, slash commands, model chip, call button |
| Map | Japanese Footbridge | Two views behind one switch: the places on a real map, and the idea map, a graph of pages (dots), links (ink lines) and groups (soft discs with handwritten names). See Idea map below |
| Learned | Water Lilies, Setting Sun | One pebble per night, June's note, how often June sounded like a bot, changes with Undo or Roll back |
| Call | Water Lilies, Setting Sun (dimmed) | Breathing pebble, captions, wiki card with an action, Mute, Audio, Captions, End |
| Desk (wide layouts only) | Water Lilies | Tasks, agent picker, steps, approval, changes |
| Apps | none (paper) | The apps June made, from Map's Apps button or `june://apps`. Each app is drawn from blocks (see Apps below) |

## Navigation

Use the system's own bars and let iOS place them. No custom tab pill, sidebar or index tabs.

- **Tabs:** a `TabView` with Today, Days, Chat, Map and Learned. Desk joins only on wide layouts. Every tab has an SF Symbol and its name.
- **Toolbar:** buttons that act on a screen go in `.toolbar`: Settings on Today, previous and next day on Days, attach, call, search and the model menu on Chat, Apps, show everything (places) and search on Map, New task on Desk. The navigation bar background is hidden so the painting shows; titles stay in the content, in serif.
- **Bottom bars:** the ask bar, Chat's composer and Map's search sit in `safeAreaBar(edge: .bottom)`, above the tab bar.
- **Full screen:** a call covers everything, with no tab bar or toolbar.

## Idea map

The idea map shows the wiki as a graph, on a paper panel over the painting. It is one drawing, not a view for each page, so it stays smooth with hundreds of pages.

- **Nodes:** a page is a dot in its group's pebble color. A page with more links is a larger dot. A page that needs attention has a thin clay ring.
- **Links:** thin ink lines. Nothing is drawn by hand: where things go comes from the links.
- **Groups:** linked pages pull together, every page pushes the others away, and the pages of one board lean toward each other, so groups form on their own. Each group sits on a soft disc of its color with its name in handwriting on a paper label. The same pages always give the same picture.
- **Moving:** drag to move, pinch to zoom. Two round paper buttons sit in the panel's top corner: List and Show everything, which brings the whole map back. They are on the panel and not in the toolbar because on wide layouts the tabs take the top bar.
- **Three zoom levels:** far out, *groups*: discs, dots and each group's name with its page count, no page names. In between, *pages*: page names appear, the pages with the most links first. Close, *close up*: every page in view is named. At every level a name is only drawn where it covers no other name, so the map stays readable as it grows. A map with a few dozen pages opens on *pages*; a large one opens on *groups*.
- **Tap:** from far out, a tap on a group zooms into it. Otherwise a tap on a page chooses it: a clay ring, its links in clay, everything it isn't linked to faded, and a paper card at the bottom with the title, its one line, its group and link count, Open and Close. Open shows the page (`WikiPageView`: a sheet on the phone, the right page on wide layouts). A tap on empty paper puts the card away.
- **Search:** the search bar goes to the page it finds, centers it and shows its card. While you type, pages that match stay bright and named and the rest fade. A search that finds nothing on the map opens the wiki search.
- **Links from June:** `june://map/<board id>` opens the idea map zoomed into that group.
- **Motion:** when the map opens the pages drift from a spiral to their places in under a second, and zooming into a group or to a found page glides. With Reduce Motion both happen at once, with no drift or glide.
- **Without sight or a pinch:** the graph is one element for VoiceOver ("Idea map", with the page and group counts and the zoom level; swipe up or down to zoom). List shows every page under its group, the pages with the most links first, and a row opens the page. That list is also the way in for Switch Control and Voice Control.
- **Empty:** a line under the title says there is nothing yet.

## Apps

Apps are made by June, so they are drawn in June's own design and never as a web page. The server sends blocks (contract 0.9); the phone has one native view for each type and skips a type it doesn't know.

- **Page:** paper background, content in one column up to 680 pt wide, a pebble and "Updated" line at the top. The app's title is the navigation title. The menu has Refresh and Delete App (which asks first).
- **Blocks:** `heading` and `text` as in the other screens. `stats` are paper cards (side by side, one under another at large type sizes). `progress` is a bar tinted by tone. `list`, `table`, `chart` and `form` sit on paper cards. `buttons` are pills; a destructive one asks first. `divider` is a hairline.
- **Tones:** neutral is pebble blue, good is sage, warn is ochre, bad is clay. Text uses the darker ink of each color, and a tone is also spoken ("warning", "problem") so it never depends on color.
- **Forms:** the right keyboard for each kind (decimal pad for money and number), a date picker, a menu for choices and a switch. A missing required field or a `422` puts its message under that field.
- **Feedback:** pull down to refresh. A line over the page says when the app could not run. A short note shows what an action did.
- **Charts:** Swift Charts, with an audio graph and a spoken summary for VoiceOver.

## Safe areas and iPhone Duo

- Read every edge's own inset. Never hard-code 20, 44, 47, 59, 34, 49 or 83, and never assume left equals right.
- Paintings, paper and gradients may run under every edge. Text and anything you can tap stays inside the safe area.
- **Closed Duo (466 × 678, measured in the simulator):** the status bar is a vertical strip on the right edge, away from the hinge: camera, time, battery. The system stacks toolbar buttons and the tab bar in Liquid Glass capsules in that strip (Files does the same). Content keeps 99 pt clear of the right edge and 34 pt off the bottom. Hinge corners are 8 pt, the others 59 pt.
- **Open Duo (951 × 669):** two pages. The left shows the current screen, the right shows the detail you opened (proposal, draft, wiki page, money, reminders, task). No crease or bar between them. Which side the status strip is on is read at run time (`toolbarVerticalEdge` in SwiftUI); it was not measured yet because the simulator could not unfold from this Mac.
- Folding keeps your place: a detail on the right page becomes a sheet on the closed screen.

## Voice

June's words follow `SOUL.md` at the repo root, including "Never like a bot": no assistant filler, no brochure words, no stock sentence shapes, no em dashes. Interface copy is plain and short ("Preview", "Could not load the map").


## The Mac

June runs on a Mac as a Mac Catalyst app: the iPad layout in a window (the spread shows from 900 points wide), with a menu bar. It replaces "Designed for iPad" on a Mac.

- **Menu.** Go has Today, Days, Chat, Map, Learned and Desk on ⌘1 to ⌘6; Settings is ⌘, in the app menu. The same shortcuts work with a keyboard on an iPad.
- **Window.** It can't go smaller than 720 × 560 points, which is as small as the layouts hold.
- **Sandbox.** `June/June.mac.entitlements` (used only for the Mac SDK) asks for the network, the camera, the microphone, and what June reads to fill in your days: calendar, contacts, location and photos. Nothing else.
- **Build.** `cd ios && xcodegen && xcodebuild build -scheme June -destination 'platform=macOS,variant=Mac Catalyst' CODE_SIGNING_ALLOWED=NO`. Checked on a Mac with Xcode 27: it builds, and the app stays up when started with `-useSampleData YES`.
- **Not checked.** What it looks like and how it feels in a window, the system's permission prompts, calls and the browser view, and signing for the Mac App Store. Those need someone at the Mac.
