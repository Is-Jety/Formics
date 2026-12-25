"""Zooming, wires and layout for the Map.

Adapted to Python from LiteGraph.js by Javi Agenjo (github.com/jagenjo/litegraph.js, commit 0555a2f):
DragAndScale, renderLink, computeConnectionPoint, computeExecutionOrder, arrange and alignToGrid.
The licence of that code:

Copyright (C) 2013 by Javi Agenjo

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in
all copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN
THE SOFTWARE."""
import math
from collections import deque

GRID = 10


class Viewport:
    """Turns map positions into screen positions: screen = (position + offset) * scale."""
    def __init__(self, scale=1.0, low=.3, high=2.0):
        self.scale, self.low, self.high = scale, low, high
        self.x = self.y = 0.0

    def screen(self, x, y):
        return (x+self.x)*self.scale, (y+self.y)*self.scale

    def world(self, sx, sy):
        return sx/self.scale-self.x, sy/self.scale-self.y

    def pan(self, dx, dy):
        self.x += dx/self.scale
        self.y += dy/self.scale

    def zoom(self, scale, sx, sy):
        """Change the scale and keep what is under this screen point where it is. False when nothing changed."""
        scale = max(self.low, min(self.high, scale))
        if scale == self.scale:
            return False
        before = self.world(sx, sy)
        self.scale = scale
        after = self.world(sx, sy)
        self.x += after[0]-before[0]
        self.y += after[1]-before[1]
        return True

    def centre(self, box, width, height):
        x, y, w, h = box
        self.x, self.y = width/2/self.scale-x-w/2, height/2/self.scale-y-h/2


def spline(a, b):
    """The four control points of a wire that leaves a to the right and enters b from the left."""
    reach = math.dist(a, b)*.25
    return a, (a[0]+reach, a[1]), (b[0]-reach, b[1]), b


def along(points, t):
    """The position on a wire, t from 0 to 1."""
    k = ((1-t)**3, 3*(1-t)**2*t, 3*(1-t)*t*t, t**3)
    return tuple(sum(c*p[i] for c, p in zip(k, points)) for i in (0, 1))


def levels(names, needs):
    """{name: column}, from 1. Everything sits to the right of all that it needs. Loops do not hang:
    what is in one stays in the last column it reached."""
    names = list(names)
    known = set(names)
    left = {n: len({d for d in needs.get(n, ()) if d in known and d != n}) for n in names}
    used = {n: [] for n in names}
    for n in names:
        for d in {d for d in needs.get(n, ()) if d in known and d != n}:
            used[d].append(n)
    out = {n: 1 for n in names}
    ready = deque(n for n in names if not left[n])
    while ready:
        n = ready.popleft()
        for m in used[n]:
            out[m] = max(out[m], out[n]+1)
            left[m] -= 1
            if not left[m]:
                ready.append(m)
    return out


def snap(x, y):
    return round(x/GRID)*GRID, round(y/GRID)*GRID
