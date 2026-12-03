"""Generic PDF text extraction: native text, OCR where the page needs it.

No manifest, no per-document annotations: it must work for PDFs never seen
before. Decision per page:

  * native text blocks are always read (PyMuPDF);
  * an image region is OCR'd when it is big enough to carry content
    (side >= MIN_IMAGE_SIDE pt and area >= MIN_IMAGE_AREA of the page).
    Small logos and icons are skipped, the same intent as the workshop's
    "logos / icons: exclude";
  * a page with (almost) no native text is OCR'd as a whole.

Results are in reading order (top to bottom) and carry 1-based page numbers.
"""
from __future__ import annotations

import unicodedata
from dataclasses import dataclass, field

import re

import pymupdf

from ingestion.ocr import ACCEPT_SCORE, OcrEngine, OcrLine
from ingestion.layout import reading_order
from ingestion.tables import Table, find_tables

MIN_IMAGE_SIDE = 80.0     # points
MIN_IMAGE_AREA = 0.03     # share of the page area
MIN_NATIVE_CHARS = 40     # below this the page is treated as scanned
MIN_KEEP_SCORE = 0.50     # OCR lines below this are dropped as noise


_INVISIBLE = dict.fromkeys(map(ord, "\u200b\u200c\u200d\u2060\ufeff"))
# Targeted look-alike fixes (not full NFKC, which would also rewrite legitimate
# characters such as the fullwidth colon in the Chinese language-line entry).
_LOOKALIKES = {"\ufb00": "ff", "\ufb01": "fi", "\ufb02": "fl", "\ufb03": "ffi",
               "\ufb04": "ffl", "\u037e": ";", "\u2011": "-",
               "\u2018": "'", "\u2019": "'", "\u201c": '"', "\u201d": '"', "\u2026": "..."}


def clean_text(text: str) -> str:
    """Conservative character clean-up only: no-break and other special spaces
    become a normal space, soft hyphens become a hyphen, zero-width characters are removed,
    trailing spaces are trimmed. Words and numbers are never altered.

    U+00AD (soft hyphen) is NOT dropped: in these browser-printed PDFs it stands
    for a real hyphen or dash ("high-level", "sewers - these"), so it becomes "-"."""
    text = "".join(" " if unicodedata.category(ch) == "Zs" else ch for ch in text)
    text = text.replace("\u00ad", "-").translate(_INVISIBLE)
    for bad, good in _LOOKALIKES.items():
        text = text.replace(bad, good)
    # Private-use glyphs are icon-font symbols (e.g. the page-feedback icons):
    # they carry no text, so they are removed together with the lines they leave empty.
    text = "".join(ch for ch in text if not "\ue000" <= ch <= "\uf8ff")
    return "\n".join(l.rstrip() for l in text.split("\n") if l.strip())


@dataclass
class PageText:
    page: int                       # 1-based
    text: str
    method: str                     # native | ocr | native+ocr | empty
    ocr_regions: int = 0
    ocr_lines: int = 0
    ocr_low_confidence: int = 0     # kept lines with score < ACCEPT_SCORE
    ocr_dropped: int = 0            # lines dropped (score < MIN_KEEP_SCORE)
    tables: int = 0                 # native tables kept as rows
    notes: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)   # header/footer lines taken out
    ocr_tables: int = 0             # tables rebuilt from OCR geometry
    headings: list[tuple[str, float]] = field(default_factory=list)   # (heading line, size) in reading order; size 0 = bold at body size

    @property
    def needs_review(self) -> bool:
        return self.ocr_low_confidence > 0


def _ocr_regions(page: pymupdf.Page) -> list[pymupdf.Rect]:
    page_area = page.rect.get_area()
    regions: list[pymupdf.Rect] = []
    for info in page.get_image_info():
        r = pymupdf.Rect(info["bbox"]) & page.rect
        if r.is_empty or min(r.width, r.height) < MIN_IMAGE_SIDE:
            continue
        if r.get_area() / page_area < MIN_IMAGE_AREA:
            continue
        regions.append(r)
    # drop regions contained in another, keep the larger
    regions = [r for r in regions
               if not any(o is not r and o.contains(r) for o in regions)]
    return sorted(regions, key=lambda r: (r.y0, r.x0))


def _lines_in(page: pymupdf.Page, rect: pymupdf.Rect) -> list[tuple[float, float, float, float, str]]:
    """(x0, y0, x1, y1, text) of every text line inside `rect`, in reading order."""
    out = []
    for b in page.get_text("dict", clip=rect, sort=True)["blocks"]:
        if b.get("type") != 0:
            continue
        for ln in b["lines"]:
            text = "".join(sp["text"] for sp in ln["spans"]).strip()
            if text:
                out.append((*ln["bbox"], text))
    return out


def _native_blocks(page: pymupdf.Page) -> tuple[list[tuple[float, str]], int, list[pymupdf.Rect]]:
    """Text blocks in reading order. Tables found by PyMuPDF are kept together,
    one line per row ("cell | cell | cell"), and their area is removed from the
    plain text so nothing appears twice. Returns (blocks, number_of_tables)."""
    tables = []
    for t in page.find_tables().tables:
        rows = [[" ".join((c or "").split()) for c in row] for row in t.extract()]
        rows = [r for r in rows if any(r)]
        if len(rows) >= 2 and max(len(r) for r in rows) >= 2:
            tables.append((pymupdf.Rect(t.bbox), rows))
    blocks: list[tuple[float, str]] = []
    for x0, y0, x1, y1, text, _no, kind in page.get_text("blocks", sort=True):
        if kind != 0 or not text.strip():
            continue
        centre = pymupdf.Point((x0 + x1) / 2, (y0 + y1) / 2)
        if not any(centre in rect for rect, _ in tables):
            blocks.append((y0, text.strip()))
            continue
        # The block sits (mostly) on a table, but it may also hold lines that are NOT in the
        # table (e.g. a note under the last row). Dropping the whole block lost such a line
        # (found by audit_extraction.py), so keep every line whose own centre is outside all tables.
        for line in _lines_in(page, pymupdf.Rect(x0, y0, x1, y1)):
            lc = pymupdf.Point((line[0] + line[2]) / 2, (line[1] + line[3]) / 2)
            if not any(lc in rect for rect, _ in tables):
                blocks.append((line[1], line[4]))
    for rect, rows in tables:
        blocks.append((rect.y0, "\n".join(" | ".join(r) for r in rows)))
    return blocks, len(tables), [r for r, _ in tables]



# ---- headings (section context for retrieval) -----------------------------------
HEADING_MAX_CHARS = 90      # a heading is a short line
HEADING_SIZE_RATIO = 1.12   # font at least 12% bigger than the body text
OCR_HEADING_RATIO = 1.30    # OCR line at least 30% taller than the page's median line


def _body_size(pdf) -> float:
    """Most common font size by character count over the whole document."""
    sizes: dict[float, int] = {}
    for page in pdf:
        for b in page.get_text("dict")["blocks"]:
            if b.get("type") != 0:
                continue
            for ln in b["lines"]:
                for sp in ln["spans"]:
                    n = len(sp["text"].strip())
                    if n:
                        sizes[round(sp["size"], 1)] = sizes.get(round(sp["size"], 1), 0) + n
    return max(sizes, key=sizes.get) if sizes else 0.0


def _heading_ok(text: str) -> bool:
    """A heading is a short label: not a sentence, address, phone number or table row."""
    return (3 <= len(text) <= HEADING_MAX_CHARS and any(c.isalpha() for c in text)
            and not text.endswith((".", ":", ",", ";")) and not any(x in text for x in ("@", "|", "http", "www."))
            and sum(c.isdigit() for c in text) <= 6)


def _native_headings(page: pymupdf.Page, body: float, tables: list[pymupdf.Rect]) -> list[tuple[str, float]]:
    """(text, font size) of lines set clearly bigger than the body text, or entirely bold, outside tables.
    Bold at body size gets size 0 (lowest level)."""
    out: list[tuple[str, float]] = []
    for b in page.get_text("dict", sort=True)["blocks"]:
        if b.get("type") != 0:
            continue
        for ln in b["lines"]:
            spans = [sp for sp in ln["spans"] if sp["text"].strip()]
            text = clean_text("".join(sp["text"] for sp in spans).strip())
            if not spans or not _heading_ok(text):
                continue
            c = pymupdf.Point((ln["bbox"][0] + ln["bbox"][2]) / 2, (ln["bbox"][1] + ln["bbox"][3]) / 2)
            if any(c in r for r in tables):
                continue
            size = min(sp["size"] for sp in spans)
            bold = all(sp["flags"] & 16 or "bold" in sp["font"].lower() for sp in spans)
            if size >= body * HEADING_SIZE_RATIO:
                out.append((text, round(size, 1)))
            elif bold and size >= body - 0.1:
                out.append((text, 0.0))
    return out


def _ocr_headings(lines: list[OcrLine]) -> list[tuple[str, float]]:
    """OCR has no font data: a heading is a short line clearly taller than the page's median line."""
    if len(lines) < 4:
        return []
    hs = sorted(l.y1 - l.y0 for l in lines)
    median = hs[len(hs) // 2]
    return [(clean_text(l.text), round(l.y1 - l.y0, 1)) for l in lines
            if (l.y1 - l.y0) >= OCR_HEADING_RATIO * median and _heading_ok(clean_text(l.text))]


def pdf_title(pdf_bytes: bytes) -> str:
    """Title from the PDF metadata ("" when absent or just a file name)."""
    try:
        with pymupdf.open(stream=pdf_bytes, filetype="pdf") as pdf:
            t = " ".join((pdf.metadata or {}).get("title", "").split())
    except Exception:
        return ""
    return "" if t.lower().endswith(".pdf") else t


@dataclass
class _Block:
    y0: float
    y1: float
    x0: float
    x1: float
    text: str
    is_table: bool


# ---- header / footer (browser print-outs: date, title, URL, "1/3") --------------
ZONE = 0.08   # top / bottom share of the page height where headers/footers live
_PATTERNS = [
    re.compile(r"^\d{1,2}/\d{1,2}/\d{2,4},?\s+\d{1,2}:\d{2}"),   # print timestamp
    re.compile(r"^\d+\s*/\s*\d+$"),                               # page counter n/m
    re.compile(r"^(https?://|www\.)\S+$"),                          # URL alone
]


def _norm(text: str) -> str:
    return re.sub(r"\d+", "#", " ".join(text.lower().split()))


def strip_boilerplate(items: list[list[tuple[float, float, str, bool]]],
                      heights: list[float]) -> list[list[str]]:
    """items[page] = [(sort_key, y, text, is_table)]. Returns the removed texts per page.
    A line is header/footer when it sits in the top/bottom zone AND (it matches a
    print pattern OR the same text, digits ignored, sits in the zone of another
    page of the same document). Edited in place."""
    zone_keys: list[set[str]] = []
    for its, h in zip(items, heights):
        zone_keys.append({_norm(t) for _, y, t, tab in its
                          if not tab and (y < ZONE * h or y > (1 - ZONE) * h)})
    removed: list[list[str]] = []
    for p, (its, h) in enumerate(zip(items, heights)):
        gone, keep = [], []
        for key, y, t, tab in its:
            in_zone = y < ZONE * h or y > (1 - ZONE) * h
            single = " ".join(t.split())
            repeated = any(_norm(t) in zone_keys[q] for q in range(len(items)) if q != p)
            if (not tab and in_zone
                    and (repeated or any(r.match(single) for r in _PATTERNS))):
                gone.append(single)
            else:
                keep.append((key, y, t, tab))
        its[:] = keep
        removed.append(gone)
    return removed


def extract_pdf(pdf_bytes: bytes, ocr: OcrEngine | None) -> list[PageText]:
    """Extract every page. `ocr` may be None (then scanned pages stay empty
    and say so in `notes`, instead of failing silently)."""
    metas: list[dict] = []
    items: list[list[tuple[float, float, str, bool]]] = []
    heights: list[float] = []
    carry: Table | None = None
    head_lists: list[list[str]] = []
    with pymupdf.open(stream=pdf_bytes, filetype="pdf") as pdf:
        if pdf.needs_pass:
            raise ValueError("PDF is password protected")
        body = _body_size(pdf)
        for index, page in enumerate(pdf, 1):
            blocks, n_tables, table_rects = _native_blocks(page)
            page_heads = _native_headings(page, body, table_rects)
            native_chars = sum(len(t) for _, t in blocks)
            regions = _ocr_regions(page)
            whole_page = native_chars < MIN_NATIVE_CHARS
            if whole_page:
                regions = [page.rect]
            page_items = [(y, y, t, "\n" in t and " | " in t) for y, t in blocks]
            notes: list[str] = []
            dropped = low = n_ocr = n_ocr_tables = 0
            last_table: Table | None = None
            if regions and ocr is None:
                notes.append("page needs OCR but no OCR engine is configured")
            elif regions:
                for region in regions:
                    lines = []
                    for line in ocr.recognize(page, region):
                        if line.score < MIN_KEEP_SCORE or not any(c.isalnum() for c in line.text):
                            dropped += 1       # low confidence, or only symbols (icons read as "• •")
                            continue
                        low += line.score < ACCEPT_SCORE
                        lines.append(line)
                    n_ocr += len(lines)
                    page_heads += _ocr_headings(lines)
                    tabs, rest = find_tables(lines, region.width, page.rect.height, carry)
                    for t in tabs:
                        last_table = t
                    n_ocr_tables += len(tabs)
                    # tables and plain lines are put in reading order together (columns, bands)
                    blocks_ = [_Block(t.y0, t.y1, min(l.x0 for l in t.lines),
                                      max(l.x1 for l in t.lines), t.render(), True) for t in tabs]
                    blocks_ += [_Block(l.y0, l.y1, l.x0, l.x1, l.text, False) for l in rest]
                    for k, b in enumerate(reading_order(blocks_)):
                        page_items.append((region.y0 + k * 1e-4, b.y0, b.text, b.is_table))
            carry = last_table if (last_table and last_table.y1 > 0.75 * page.rect.height) else None
            items.append(page_items)
            head_lists.append(page_heads)
            heights.append(page.rect.height)
            metas.append(dict(index=index, whole_page=whole_page, regions=len(regions) if ocr else 0,
                              n_ocr=n_ocr, low=low, dropped=dropped, n_tables=n_tables,
                              n_ocr_tables=n_ocr_tables, notes=notes))
    removed = strip_boilerplate(items, heights)
    pages: list[PageText] = []
    for m, its, gone, heads in zip(metas, items, removed, head_lists):
        text = clean_text("\n".join(t for _, _, t, _ in sorted(its, key=lambda p: p[0])))
        method = ("empty" if not text else "ocr" if m["whole_page"] else
                  "native+ocr" if m["n_ocr"] else "native")
        if not text:
            m["notes"].append("no text could be extracted from this page")
        pages.append(PageText(m["index"], text, method, m["regions"], m["n_ocr"], m["low"],
                              m["dropped"], m["n_tables"], m["notes"],
                              [clean_text(g) for g in gone], m["n_ocr_tables"],
                              [h for h in heads if h[0] not in {clean_text(g) for g in gone}]))
    return pages
