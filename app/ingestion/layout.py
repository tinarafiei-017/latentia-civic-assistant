"""Reading order for OCR lines (recursive XY-cut).

OCR returns lines sorted by height only, so in a two-column block the left and right
columns are interleaved. XY-cut fixes that without any document-specific rule:
  1. cut at every empty vertical gap (column gutter) and read columns left to right;
  2. inside a column, cut at every empty horizontal gap (paragraph / block break), top to bottom;
  3. otherwise sort by height.
Works on anything with x0, y0, x1, y1 (OcrLine, or a table's bounding box)."""
from __future__ import annotations

from statistics import median

H_GAP = 1.2   # empty band between blocks, in line heights
V_GAP = 1.0   # empty gutter between columns, in line heights (gutters can be narrow)
MIN_SIDE = 3  # a column must hold at least this many lines


def _split(items, lo, hi, gap, min_side):
    """Split sorted-by-`lo` items wherever the running max of `hi` leaves an empty gap >= gap."""
    items = sorted(items, key=lambda it: getattr(it, lo))
    parts, cur, reach = [], [], None
    for it in items:
        if cur and getattr(it, lo) - reach >= gap:
            parts.append(cur)
            cur, reach = [], None
        cur.append(it)
        reach = getattr(it, hi) if reach is None else max(reach, getattr(it, hi))
    parts.append(cur)
    if len(parts) < 2:
        return None
    if min_side > 1 and any(len(p) < min_side for p in parts):
        # merge too-small parts into a neighbour instead of cutting there
        merged = [parts[0]]
        for p in parts[1:]:
            if len(p) < min_side or len(merged[-1]) < min_side:
                merged[-1] = merged[-1] + p
            else:
                merged.append(p)
        parts = merged
        if len(parts) < 2:
            return None
    return parts


def reading_order(items: list) -> list:
    if len(items) <= 1:
        return list(items)
    h = median(max(it.y1 - it.y0, 1.0) for it in items)
    # columns first: when a gutter runs through the whole block, read one column at a time
    # (cutting by height first would interleave blocks that happen to line up across columns)
    cols = _split(items, "x0", "x1", V_GAP * h, MIN_SIDE)
    if cols:
        return [x for c in cols for x in reading_order(c)]
    bands = _split(items, "y0", "y1", H_GAP * h, 1)
    if bands:
        return [x for b in bands for x in reading_order(b)]
    return sorted(items, key=lambda it: (it.y0, it.x0))
