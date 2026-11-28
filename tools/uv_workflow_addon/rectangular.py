"""Pack UV island bounds in pixel space across the usable rectangular canvas."""
from dataclasses import dataclass


@dataclass(frozen=True)
class Box:
    x: float
    y: float
    width: float
    height: float

    @property
    def right(self):
        return self.x + self.width

    @property
    def top(self):
        return self.y + self.height

    def contains(self, other):
        return (self.x <= other.x and self.y <= other.y and
                self.right >= other.right and self.top >= other.top)

    def split(self, used):
        if self.x >= used.right or self.right <= used.x or self.y >= used.top or self.top <= used.y:
            return [self]
        return [box for box in (
            Box(self.x, self.y, used.x - self.x, self.height),
            Box(used.right, self.y, self.right - used.right, self.height),
            Box(self.x, self.y, self.width, used.y - self.y),
            Box(self.x, used.top, self.width, self.top - used.top),
        ) if box.width > 0 and box.height > 0]


def place(items, width, height, border, gap, factor, rotate, obstacles=()):
    """Use deterministic best-short-side-fit with MaxRects free rectangles."""
    free = [Box(border, border, width - 2 * border + gap, height - 2 * border + gap)]

    def occupy(box):
        free[:] = list(dict.fromkeys(part for old in free for part in old.split(box)))
        free[:] = [part for part in free
                   if not any(other != part and other.contains(part) for other in free)]

    for x, y, w, h in obstacles:
        occupy(Box(x - gap, y - gap, w + 2 * gap, h + 2 * gap))
    placements = {}
    for key, width_px, height_px in sorted(items, key=lambda row: (-max(row[1:]), -min(row[1:]), row[0])):
        upright = (width_px * factor + gap, height_px * factor + gap, False)
        orientations = (upright, (upright[1], upright[0], True)) if rotate else (upright,)
        best = None
        for box in free:
            for w, h, rotated in orientations:
                if w <= box.width and h <= box.height:
                    dx, dy = box.width - w, box.height - h
                    score = (min(dx, dy), max(dx, dy), box.y, box.x, rotated)
                    if best is None or score < best[0]:
                        best = (score, Box(box.x, box.y, w, h), rotated)
        if best is None:
            return None
        _, box, rotated = best
        occupy(box)
        placements[key] = (box.x, box.y, rotated)
    return placements


def pack_tiles(pages, width, height, border, gap, *, scale, rotate, obstacles=()):
    """A single scale factor applies to all pages, preserving relative density."""
    # Buffer pixel tolerances before coordinates are rounded into Blender float32.
    border += 0.025
    gap += 0.025

    def trial(factor):
        placements = [place(page, width, height, border, gap, factor, rotate, obstacles)
                      for page in pages]
        return placements if all(page is not None for page in placements) else None

    if not scale:
        return 1.0, trial(1.0)
    longest = max(max(row[1:]) for page in pages for row in page)
    low, high = 0.0, max(width, height) / longest
    result = None
    for _ in range(24):
        factor = (low + high) / 2
        placements = trial(factor)
        if placements is None:
            high = factor
        else:
            low, result = factor, placements
    return low, result


def move(points, factor, x, y, rotate):
    if rotate:
        points = points[:, [1, 0]].copy()
        points[:, 0] *= -1
    return (points - points.min(axis=0)) * factor + [x, y]
