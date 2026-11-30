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
| clay | `#B8613F` | Accent, send button, "Awake" pebble |
| clay-text | `#9A4B2E` | Clay text on light |
| ochre | `#E2B56B` | "Thinking" pebble |
| sage | `#A9BCA0` | Home, done, local |
| mist | `#9DB4C8` | Tonight, calm |
| lilac | `#C3B2D3` | "Asleep", overnight, skills |

## Type

| Role | Design font | iOS for now |
|---|---|---|
| June's voice, headings | Instrument Serif | New York (system serif) |
| Interface | Inter | SF Pro (system) |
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
| Learned | Water Lilies, Setting Sun | One pebble per night, June's note, changes with Undo or Roll back |
| Call | Water Lilies, Setting Sun (dimmed) | Breathing pebble, captions, wiki card with an action, Mute, Audio, Captions, End |
| Desk (iPad and Mac later) | Water Lilies | Tasks, agent picker, steps, approval, changes |

Bottom bar: Today, Days, Chat, Map, Learned. The active tab shows its label.
