#!/usr/bin/env python3
"""Generate the GoonR OS login banner: solid white droplet with a grey glow.

Geometry is computed on a square-pixel grid (a console cell is 8x16 px, so one
cell holds two vertical pixels) and quantized to half-block characters. The
glow is a two ring dilation of the silhouette, dithered in greys so it fades
out; the droplet itself is solid bright white.

The result is a drop-in `/etc/issue`: 22 art lines + 1 blank + the login prompt
= 24 of the 25 rows of the smallest console (80x25 VGA text), so it can never
be scrolled off. agetty prints it as-is (the `getty` dinit service passes no
`-i`), therefore no runtime helper is involved.

Usage (stdout is the new /etc/issue):

    tools/make-logo.py > iso-profiles/common/root-overlay/etc/issue
    tools/make-logo.py --preview          # plain ASCII, no escapes
    tools/make-logo.py --R 13 --tip 0.9   # bigger / rounder droplet
    tools/make-logo.py --rings '▒:37,░:90'

The fastfetch logo (`/usr/share/goonros/logo.txt`) is the same art encoded
with `$1..$9` colour placeholders, which is what fastfetch `file` logos use:

    tools/make-logo.py --fastfetch > \
        iso-profiles/xfce/root-overlay/usr/share/goonros/logo.txt

Every colour switch is emitted as ESC[0;<n>m: the Linux console keeps the
bright bit when only 30..37 / 90..97 changes, so a bare ESC[37m after ESC[90m
stays bright (white instead of light grey) — verified on a real VGA VT.
"""
import argparse
import math
import re
import sys

# SGR colour numbers. Every switch is emitted as ESC[0;<n>m: the Linux console
# keeps the bright bit when only 30..37 / 90..97 changes, so a bare ESC[37m
# after ESC[90m would stay bright (white instead of light grey).
WHITE = 97   # bright white -> the droplet
GREY = 90    # dark grey    -> glow, outer ring
LGREY = 37   # light grey   -> glow, inner ring
ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")

# fastfetch file-logo placeholders: $1 bright white, $2 light grey, $3 dark
# grey. config.jsonc maps them back to the same SGR numbers (logo.color).
FF_COLOURS = {WHITE: 1, LGREY: 2, GREY: 3}


def droplet_pixels(R=12.0, tip=1.0):
    """Teardrop: round bottom (circle radius R) + tangent cone to a sharp tip."""
    d = tip * R
    ph = int(round(d + 2 * R))
    pw = int(round(2 * R))
    cy, cx = d + R, R
    dist = R + d
    alpha = math.asin(min(1.0, R / dist))
    p1 = (cx + R * math.sin(alpha), cy - R * math.cos(alpha))
    p2 = (cx - R * math.sin(alpha), cy - R * math.cos(alpha))
    T = (cx, 0.0)

    def side(p, a, b):
        return (p[0] - b[0]) * (a[1] - b[1]) - (a[0] - b[0]) * (p[1] - b[1])

    def in_tri(p):
        d1, d2, d3 = side(p, T, p1), side(p, p1, p2), side(p, p2, T)
        return not (((d1 < 0) or (d2 < 0) or (d3 < 0)) and
                    ((d1 > 0) or (d2 > 0) or (d3 > 0)))

    px = []
    for y in range(ph):
        row = []
        for x in range(pw):
            X, Y = x + 0.5, y + 0.5
            row.append(((X - cx) ** 2 + (Y - cy) ** 2 <= R * R) or in_tri((X, Y)))
        px.append(row)

    ys = [y for y in range(ph) if any(px[y])]
    xs = [x for x in range(pw) if any(px[y][x] for y in range(ph))]
    return [r[xs[0]:xs[-1] + 1] for r in px[ys[0]:ys[-1] + 1]]


def to_cells(px):
    if len(px) % 2:
        px = px + [[False] * len(px[0])]
    out = []
    for y in range(0, len(px), 2):
        row = []
        for x in range(len(px[0])):
            top, bot = px[y][x], px[y + 1][x]
            row.append("█" if top and bot else "▀" if top else "▄" if bot else " ")
        out.append(row)
    return out


def add_glow(cells, rings):
    """Dilate the silhouette one ring at a time, in cell space.

    rings is a list of (glyph, colour) for the 1st, 2nd, ... ring.
    """
    h, w = len(cells), len(cells[0])
    ink = {(y, x) for y in range(h) for x in range(w) if cells[y][x] != " "}
    out = [[(g, None) for g in row] for row in cells]
    for glyph, colour in rings:
        grow = set()
        for y, x in ink:
            for dy in (-1, 0, 1):
                for dx in (-1, 0, 1):
                    yy, xx = y + dy, x + dx
                    if 0 <= yy < h and 0 <= xx < w and (yy, xx) not in ink:
                        grow.add((yy, xx))
        for y, x in grow:
            out[y][x] = (glyph, colour)
        ink |= grow
    return out


def render(cells, indent=4):
    lines = []
    for row in cells:
        while row and row[-1][0] == " ":
            row.pop()
        if not row:
            lines.append("")
            continue
        lead = 0
        while lead < len(row) and row[lead][0] == " ":
            lead += 1
        txt, cur = [" " * lead], None
        for glyph, colour in row[lead:]:
            colour = colour or WHITE
            if colour != cur:
                txt.append("\033[0;%dm" % colour)
                cur = colour
            txt.append(glyph)
        txt.append("\033[0m")
        lines.append(" " * indent + "".join(txt))
    while lines and not ANSI.sub("", lines[0]).strip():
        lines.pop(0)
    while lines and not ANSI.sub("", lines[-1]).strip():
        lines.pop()
    return lines


def build(R=12.0, tip=1.0, indent=4, rings=(("▒", LGREY), ("░", GREY))):
    cells = to_cells(droplet_pixels(R, tip))
    # blank border so the glow rings are not clipped at the silhouette edge
    w = len(cells[0]) + 6
    cells = ([[" "] * w for _ in range(3)] +
             [[" "] * 3 + r + [" "] * 3 for r in cells] +
             [[" "] * w for _ in range(3)])
    return render(add_glow(cells, rings), indent=indent)


def issue_text(art):
    # hide the cursor and freeze autowrap while the banner paints, then restore
    # both: the login prompt must get a visible cursor and a wrapping terminal
    head = "\033[?25l\033[?7l\033%G\033[0m"
    tail = "\033[?7h\033[?25h\033[0m"
    # a blank line *below* the art separates it from the login prompt; the
    # banner is 23 lines, so art + prompt use 24 of the 25 rows of an 80x25
    # console and nothing is ever scrolled away
    return head + "\n".join(art) + "\n\n" + tail


def fastfetch_text(art):
    """Same art, encoded as a fastfetch `file` logo.

    fastfetch counts ANSI escapes as printable width, so the console banner
    cannot be used verbatim: every info line would start at a different
    column. `file` logos use $1..$9 instead (mapped back to the same SGR
    numbers by `logo.color` in config.jsonc). The getty-only control
    sequences (cursor hide, autowrap off, ESC%G) are meaningless here and are
    not emitted; trailing blank lines are trimmed so the module block is not
    pushed down.
    """
    out = []
    for line in art:
        def placeholder(match):
            number = int(match.group(1))
            if number not in FF_COLOURS:
                raise SystemExit("unexpected SGR colour: %d" % number)
            return "$%d" % FF_COLOURS[number]
        text = re.sub(r"\x1b\[0;(\d+)m", placeholder, line)
        text = text.replace("\x1b[0m", "")
        if "\x1b" in text:
            raise SystemExit("unexpected escape in logo line: %r" % text)
        out.append(text)
    while out and not out[-1].strip():
        out.pop()
    return "\n".join(out) + "\n"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--preview", action="store_true")
    ap.add_argument("--fastfetch", action="store_true",
                    help="print a fastfetch file logo ($1..$9 colours)")
    ap.add_argument("--rings", default="▒:37,░:90",
                    help="ring glyphs with SGR colour number, inner to outer")
    ap.add_argument("--R", type=float, default=12.0)
    ap.add_argument("--tip", type=float, default=1.0)
    a = ap.parse_args()
    rings = tuple((part.split(":")[0], int(part.split(":")[1]))
                  for part in a.rings.split(","))
    art = build(a.R, a.tip, rings=rings)
    if a.preview:
        print("\n".join(ANSI.sub("", line) for line in art))
    elif a.fastfetch:
        sys.stdout.write(fastfetch_text(art))
    else:
        sys.stdout.write(issue_text(art))


if __name__ == "__main__":
    main()
