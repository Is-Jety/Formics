"""Small symbols drawn by Formics itself, sharp at every screen scale. No font has to have them."""
import tkinter as tk

SMOOTH = 5          # samples per pixel side
# The classic information i with its serifs, in parts of the box: rectangles (left, top, right, bottom) and the dot (x, y, radius).
STEM = ((.43, .42, .58, .80), (.335, .42, .58, .485), (.335, .755, .675, .83))
DOT = (.505, .255, .09)


def _inside(x, y, round_):
    """'i' for the letter, 'box' for the box around it, '' for its rounded corners. x and y go from 0 to 1."""
    if any(l <= x < r and t <= y < b for l, t, r, b in STEM) or (x-DOT[0])**2+(y-DOT[1])**2 <= DOT[2]**2:
        return 'i'
    dx, dy = max(round_-x, x-1+round_, 0), max(round_-y, y-1+round_, 0)
    return 'box' if dx*dx+dy*dy <= round_*round_ else ''


def info(widget, size, letter, box, behind, round_=.16):
    """The i in a square box as a PhotoImage. letter, box and behind are colours."""
    colours = {k: widget.winfo_rgb(c) for k, c in (('i', letter), ('box', box), ('', behind))}
    n, rows = SMOOTH, []
    for py in range(size):
        row = []
        for px_ in range(size):
            seen = [colours[_inside((px_+(a+.5)/n)/size, (py+(b+.5)/n)/size, round_)] for a in range(n) for b in range(n)]
            row.append('#%02x%02x%02x' % tuple(sum(c[k] for c in seen)//len(seen) >> 8 for k in range(3)))
        rows.append('{'+' '.join(row)+'}')
    image = tk.PhotoImage(master=widget, width=size, height=size)
    image.put(' '.join(rows))
    return image
