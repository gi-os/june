# Design

Watercolor, clay, clean. Each screen sits on a Monet painting; paper cards float on top; June's state is a matte clay pebble.

## Principles

- **Paintings as places.** A public-domain Monet behind every screen. Paper cards on top.
- **Clay, not chrome.** Matte pebbles show what June is doing. Nothing shines.
- **One voice.** June speaks in serif. Everything else is plain sans. Handwriting only for notes on the map and the day page.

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
| Map | Japanese Footbridge | Boards with handwritten labels, item cards, ink links, featured card |
| Learned | Water Lilies, Setting Sun | One pebble per night, June's note, how often June sounded like a bot, changes with Undo or Roll back |
| Call | Water Lilies, Setting Sun (dimmed) | Breathing pebble, captions, wiki card with an action, Mute, Audio, Captions, End |
| Desk (wide layouts only) | Water Lilies | Tasks, agent picker, steps, approval, changes |

## Navigation

Use the system's own bars and let iOS place them. No custom tab pill, sidebar or index tabs.

- **Tabs:** a `TabView` with Today, Days, Chat, Map and Learned. Desk joins only on wide layouts. Every tab has an SF Symbol and its name.
- **Toolbar:** buttons that act on a screen go in `.toolbar`: Settings on Today, previous and next day on Days, attach, call, search and the model menu on Chat, show everything and search on Map, New task on Desk. The navigation bar background is hidden so the painting shows; titles stay in the content, in serif.
- **Bottom bars:** the ask bar, Chat's composer and Map's search sit in `safeAreaBar(edge: .bottom)`, above the tab bar.
- **Full screen:** a call covers everything, with no tab bar or toolbar.

## Safe areas and iPhone Duo

- Read every edge's own inset. Never hard-code 20, 44, 47, 59, 34, 49 or 83, and never assume left equals right.
- Paintings, paper and gradients may run under every edge. Text and anything you can tap stays inside the safe area.
- **Closed Duo (466 × 678, measured in the simulator):** the status bar is a vertical strip on the right edge, away from the hinge: camera, time, battery. The system stacks toolbar buttons and the tab bar in Liquid Glass capsules in that strip (Files does the same). Content keeps 99 pt clear of the right edge and 34 pt off the bottom. Hinge corners are 8 pt, the others 59 pt.
- **Open Duo (951 × 669):** two pages. The left shows the current screen, the right shows the detail you opened (proposal, draft, wiki page, money, reminders, task). No crease or bar between them. Which side the status strip is on is read at run time (`toolbarVerticalEdge` in SwiftUI); it was not measured yet because the simulator could not unfold from this Mac.
- Folding keeps your place: a detail on the right page becomes a sheet on the closed screen.

## Voice

June's words follow `SOUL.md` at the repo root, including "Never like a bot": no assistant filler, no brochure words, no stock sentence shapes, no em dashes. Interface copy is plain and short ("Preview", "Could not load the map").
