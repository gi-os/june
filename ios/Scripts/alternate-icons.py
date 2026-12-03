#!/usr/bin/env python3
"""Rebuilds the alternate app icons from ios/June/AppIcon.icon.

Each alternate is a copy of AppIcon.icon with the pebble in another of the app's pebble colors. Run this after
changing AppIcon.icon, so the copies keep the same wash, ripples and settings:

    ios/Scripts/alternate-icons.py

A new color also needs its name in ASSETCATALOG_COMPILER_ALTERNATE_APPICON_NAMES (ios/project.yml) and a case in
AppIconChoice (ios/June/App/AppIconChoice.swift). AppIconTests fails when the three disagree.
"""
import re
import shutil
from pathlib import Path

JUNE = Path(__file__).resolve().parent.parent / "June"
PRIMARY = JUNE / "AppIcon.icon"

# The pebble gradients and shadow tints of ios/June/Design/Tokens.swift: (location, color) stops, then the tint.
PEBBLES = {
    "Ochre": ([(0, "F8E5C2"), (0.42, "E2B56B"), (0.8, "C9933F"), (1, "A87828")], "5A3C0F"),
    "Sage": ([(0, "E4ECDD"), (0.42, "A9BCA0"), (0.8, "7F9676"), (1, "6A8062")], "233020"),
    "Mist": ([(0, "E6EEF5"), (0.45, "9DB4C8"), (0.85, "6F8AA3"), (1, "5D7690")], "1C2C3C"),
    "Lilac": ([(0, "EEE7F4"), (0.42, "C3B2D3"), (0.8, "9F8AB5"), (1, "85709B")], "2E2140"),
}
# How the clay pebble of AppIcon.icon relates to the app's clay gradient, measured on the icon: the app's stops
# sit 1.45 times further out, and the outer two stops are mixed with the shadow tint (the app's inner shadow).
OFFSETS = [0, 0.27, 0.55, 0.82, 1]
STRETCH = 1.45
SHADE = [0, 0, 0, 0.16, 0.25]


def rgb(hex6):
    return [int(hex6[i:i + 2], 16) for i in (0, 2, 4)]


def mix(a, b, t):
    return [x + (y - x) * t for x, y in zip(a, b)]


def sample(stops, at):
    """The color of a gradient at one location."""
    for (l0, c0), (l1, c1) in zip(stops, stops[1:]):
        if at <= l1:
            return mix(rgb(c0), rgb(c1), (at - l0) / (l1 - l0))
    return rgb(stops[-1][1])


def icon_stops(stops, tint):
    out = []
    for offset, shade in zip(OFFSETS, SHADE):
        color = mix(sample(stops, offset / STRETCH), rgb(tint), shade)
        out.append((offset, "#%02X%02X%02X" % tuple(round(v) for v in color)))
    return out


def main():
    svg = (PRIMARY / "Assets" / "pebble.svg").read_text()
    for name, (stops, tint) in PEBBLES.items():
        icon = JUNE / f"AppIcon{name}.icon"
        shutil.rmtree(icon, ignore_errors=True)
        shutil.copytree(PRIMARY, icon)
        lines = "\n".join(f'      <stop offset="{o:g}" stop-color="{c}"/>' for o, c in icon_stops(stops, tint))
        recolored, count = re.subn(r"(?:[ \t]*<stop [^>]*/>\n)+", lines + "\n", svg, count=1)
        if count != 1:
            raise SystemExit("pebble.svg has no gradient stops to replace")
        (icon / "Assets" / "pebble.svg").write_text(recolored)
        print(icon.relative_to(JUNE.parent))


if __name__ == "__main__":
    main()
