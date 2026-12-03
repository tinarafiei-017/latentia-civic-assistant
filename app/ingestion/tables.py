"""Rebuild tables from OCR line boxes (scanned pages and image regions).

Generic: no per-document annotations. Uses only the geometry OCR returns.

  1. lines on the same text row become one "visual row", split into cells where
     the horizontal gap is large;
  2. a table is a run of visual rows that have two or more cells, with wrapped
     lines (single cell, tight under the row above, aligned to a column) glued
     to the cell above;
  3. columns come from merging the x-ranges of the cells in the run; the first
     row is the header;
  4. a run is accepted only with a header and MIN_DATA_ROWS data rows, so a
     two-column page layout is not mistaken for a table. Anything not accepted
     stays plain text, in order.

Native PDF tables are handled by PyMuPDF in extract.py; this is for raster pages.
"""
from __future__ import annotations

import statistics
from dataclasses import dataclass

from ingestion.ocr import OcrLine

MIN_DATA_ROWS = 4
CELL_GAP = 0.3       # x gap, in line heights, that separates two cells of a row
ROW_TOL = 0.6        # y-centre distance, in line heights, within one visual row
WRAP_TIGHT = 0.5     # max y gap (line heights) for a wrapped line under a row
WRAP_LOOSE = 1.6     # max y gap for a single-cell paragraph/bullet inside a cell


@dataclass
class _Row:
    lines: list[OcrLine]
    cells: list[list[OcrLine]]

    @property
    def y0(self) -> float:
        return min(l.y0 for l in self.lines)

    @property
    def y1(self) -> float:
        return max(l.y1 for l in self.lines)


@dataclass
class Table:
    header: list[str]
    rows: list[list[str]]
    y0: float
    y1: float
    lines: list[OcrLine]
    continued: bool = False    # header carried over from the previous page
    cols: tuple = ()           # (x0, x1) of each column, for continuation matching

    @property
    def ncols(self) -> int:
        return len(self.header)

    def render(self) -> str:
        out = [" | ".join(self.header)]
        out += [" | ".join(r) for r in self.rows]
        return "\n".join(out)


def _text(lines: list[OcrLine]) -> str:
    return " ".join(l.text for l in sorted(lines, key=lambda l: (l.y0, l.x0)))


def _visual_rows(lines: list[OcrLine], h: float) -> list[_Row]:
    rows: list[list[OcrLine]] = []
    centre = []
    for l in sorted(lines, key=lambda l: (l.y0 + l.y1) / 2):
        c = (l.y0 + l.y1) / 2
        if rows and abs(c - centre[-1]) <= ROW_TOL * h:
            rows[-1].append(l)
            centre[-1] = statistics.mean((m.y0 + m.y1) / 2 for m in rows[-1])
        else:
            rows.append([l])
            centre.append(c)
    out = []
    for r in rows:
        r.sort(key=lambda l: l.x0)
        cells: list[list[OcrLine]] = [[r[0]]]
        for l in r[1:]:
            if l.x0 - cells[-1][-1].x1 > CELL_GAP * h:
                cells.append([l])
            else:
                cells[-1].append(l)
        out.append(_Row(r, cells))
    return out


def _is_wrap(row: _Row, above: _Row, h: float, recent: list[_Row] | None = None) -> bool:
    """Is `row` the continuation of a cell of `above` (a wrapped line)?

    Tight: every cell starts under a cell/line of the row above, almost touching.
    Loose: one cell only (paragraph or bullet inside a cell), a little further
    down and not left of what is above it.
    """
    gap = row.y0 - above.y1
    starts = [min(l.x0 for l in c) for c in row.cells]
    above_x = [l.x0 for r in (recent or [above]) for l in r.lines]
    if gap <= WRAP_TIGHT * h:
        spans = [(min(l.x0 for l in c), max(l.x1 for l in c)) for c in row.cells]
        above_span = [(l.x0, l.x1) for r in (recent or [above]) for l in r.lines]
        # each cell starts under a cell above (allows bullet indent) OR sits inside the
        # horizontal span of one (e.g. "locations" under a wide "Accepted Alternative" box)
        return all(any(a - 1.5 * h <= x0 <= a + 2.5 * h for a in above_x)
                   or any(a0 - 1.5 * h <= x0 and x1 <= a1 + 1.5 * h for a0, a1 in above_span)
                   for x0, x1 in spans)
    if len(row.cells) == 1 and gap <= WRAP_LOOSE * h:
        x = starts[0]
        # loose mode is for indented bullets/paragraphs only (a left-aligned single cell
        # this far down is a new row, not a wrapped line)
        return any(a + 0.8 * h <= x <= a + 5 * h for a in above_x)
    return False


def _columns(rows: list[_Row], width: float) -> list[tuple[float, float]]:
    spans = sorted((min(l.x0 for l in c), max(l.x1 for l in c))
                   for r in rows if len(r.cells) >= 2 for c in r.cells)
    spans = [s for s in spans if s[1] - s[0] < 0.6 * width]
    cols: list[list[float]] = []
    for a, b in spans:
        if cols and a <= cols[-1][1]:
            cols[-1][1] = max(cols[-1][1], b)
        else:
            cols.append([a, b])
    return [(a, b) for a, b in cols]


def _column_of(cell: list[OcrLine], cols: list[tuple[float, float]]) -> int:
    x = (min(l.x0 for l in cell) + max(l.x1 for l in cell)) / 2
    return min(range(len(cols)), key=lambda i: 0 if cols[i][0] <= x <= cols[i][1]
               else min(abs(x - cols[i][0]), abs(x - cols[i][1])))


def find_tables(lines: list[OcrLine], width: float, height: float = 0.0,
                carry: Table | None = None) -> tuple[list[Table], list[OcrLine]]:
    """Return (tables, remaining plain lines).

    `carry` is the last table of the previous page: a table that starts near the
    top of this page with the same number of columns is its continuation and
    takes over its header (continued tables repeat no header)."""
    if len(lines) < 2 * (MIN_DATA_ROWS + 1):
        return [], lines
    h = statistics.median(l.y1 - l.y0 for l in lines)
    rows = _visual_rows(lines, h)
    runs: list[list[int]] = []
    cur: list[int] = []
    for i, r in enumerate(rows):
        if cur and _is_wrap(r, rows[cur[-1]], h, [rows[j] for j in cur[-4:]]):
            cur.append(i)
        elif len(r.cells) >= 2:
            if cur and r.y0 - rows[cur[-1]].y1 > 4 * h:
                runs.append(cur)
                cur = []
            cur.append(i)
        else:
            if cur:
                runs.append(cur)
            cur = []
    if cur:
        runs.append(cur)

    tables: list[Table] = []
    used: set[int] = set()
    for run in runs:
        rr = [rows[i] for i in run]
        tabular = [r for r in rr if len(r.cells) >= 2]
        if len(tabular) < MIN_DATA_ROWS + 1:
            continue
        cols = _columns(rr, width)
        if len(cols) < 2:
            continue
        continued = bool(carry and height and not tables and rr[0].y0 < 0.25 * height
                         and len(cols) <= carry.ncols
                         and all(any(abs(c[0] - k[0]) <= 2 * h for k in carry.cols) for c in cols))
        if continued:
            cols = list(carry.cols)   # empty trailing columns (no value on this page)
        header = list(carry.header) if continued else [""] * len(cols)
        body: list[list[str]] = []
        for k, r in enumerate(rr):
            is_wrap = k > 0 and _is_wrap(r, rr[k - 1], h, rr[max(0, k - 4):k])
            target = None if is_wrap else [""] * len(cols)
            for cell in r.cells:
                j = _column_of(cell, cols)
                text = _text(cell)
                if is_wrap:
                    dest = header if (not body and not continued) else body[-1]
                    dest[j] = f"{dest[j]} {text}".strip()
                else:
                    target[j] = f"{target[j]} {text}".strip()
            if target is not None:
                if k == 0 and not continued:
                    header = target
                else:
                    body.append(target)
        if not body:
            continue
        flat = [l for r in rr for l in r.lines]
        used.update(id(l) for l in flat)
        tables.append(Table(header, body, min(l.y0 for l in flat),
                            max(l.y1 for l in flat), flat, continued, tuple(cols)))
    rest = [l for l in lines if id(l) not in used]
    return tables, rest
