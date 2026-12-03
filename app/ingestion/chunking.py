"""Page-local chunking.

A chunk never crosses a page boundary, so every chunk has exactly one page and
a citation is always precise. Sizes follow the workshop (target ~400 tokens,
max 512, ~50 overlap), measured here in characters (about 4 per token) so no
tokenizer has to be downloaded: the Spark may be offline.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

TARGET_CHARS = 1600   # ~400 tokens
MAX_CHARS = 2048      # ~512 tokens
OVERLAP_CHARS = 200   # ~50 tokens


@dataclass
class Chunk:
    document_id: str
    filename: str
    page: int
    index: int          # order within the page
    text: str
    # --- metadata (defaults keep an older index.json loadable) ---
    title: str = ""             # document title (PDF metadata, else first heading, else file name)
    section: str = ""           # heading in effect where the chunk starts (carried across pages)
    method: str = ""            # native | ocr | native+ocr
    has_table: bool = False
    needs_review: bool = False  # page had low-confidence OCR lines: a human should look

    @property
    def chunk_id(self) -> str:
        return f"{self.document_id}:p{self.page}:c{self.index}"

    @property
    def embed_text(self) -> str:
        """What gets embedded: context + text. The stored/cited text stays exactly as extracted."""
        head = " - ".join(x for x in (self.title, self.section) if x)
        return f"{head}\n{self.text}" if head else self.text

    @property
    def label(self) -> str:
        """Source label for the LLM prompt."""
        return ", ".join(x for x in (self.title or self.filename, self.section, f"page {self.page}") if x)


def _units(text: str) -> list[str]:
    """Paragraphs, falling back to sentences, then hard cuts for huge units."""
    out: list[str] = []
    for para in re.split(r"\n{1,}", text):
        para = para.strip()
        if not para:
            continue
        if len(para) <= MAX_CHARS:
            out.append(para)
            continue
        for sent in re.split(r"(?<=[.!?])\s+", para):
            while len(sent) > MAX_CHARS:
                out.append(sent[:MAX_CHARS])
                sent = sent[MAX_CHARS:]
            if sent:
                out.append(sent)
    return out


def _is_row(unit: str) -> bool:
    return unit.count(" | ") >= 1


def _overlap(text: str) -> str:
    """Last whole lines of `text` that fit in OVERLAP_CHARS (never a half row)."""
    kept: list[str] = []
    size = 0
    for line in reversed(text.split("\n")):
        if size + len(line) + 1 > OVERLAP_CHARS:
            break
        kept.insert(0, line)
        size += len(line) + 1
    if kept:
        return "\n".join(kept)
    tail = text[-OVERLAP_CHARS:]
    return tail[tail.find(" ") + 1:] if " " in tail else tail


def heading_levels(pages) -> dict[str, int]:
    """Heading text -> level (1 = biggest). Sizes within 8% count as the same level; bold-at-body-size
    (size 0) is the lowest level. The level of a text is the one it has most often."""
    sizes = sorted({sz for p in pages for _, sz in p.headings if sz > 0}, reverse=True)
    groups: list[float] = []
    for sz in sizes:
        if not groups or sz < groups[-1] * 0.92:
            groups.append(sz)
    def level(sz: float) -> int:
        if sz <= 0:
            return len(groups) + 1
        return 1 + max(i for i, g in enumerate(groups) if sz <= g * 1.0001)
    out: dict[str, int] = {}
    for p in pages:
        for text, sz in p.headings:
            out.setdefault(text, level(sz))
    return out


MAX_PATH = 3
MAX_SECTION_CHARS = 140


def _push(stack: list[tuple[str, int]], text: str, level: int, wrapped: bool) -> None:
    """Heading stack: a new heading closes every open heading of the same or lower rank.
    A lower-case line right after a heading of the same level is its second line ("... bulky" + "uplift")."""
    if wrapped and stack and stack[-1][1] == level and text[:1].islower():
        stack[-1] = (f"{stack[-1][0]} {text}", level)
        return
    while stack and stack[-1][1] >= level:
        stack.pop()
    stack.append((text, level))


def section_of(stack: list[tuple[str, int]]) -> str:
    path = " > ".join(t for t, _ in stack[-MAX_PATH:])
    return path if len(path) <= MAX_SECTION_CHARS else path[-MAX_SECTION_CHARS:].split(" ", 1)[-1]


def chunk_page(document_id: str, filename: str, page: int, text: str, *, title: str = "",
               levels: dict[str, int] | None = None, stack: list[tuple[str, int]] | None = None,
               method: str = "", needs_review: bool = False) -> list[Chunk]:
    """A table that continues into the next chunk starts that chunk with its header row.
    `stack` is the open heading path (carried from the previous page, updated here as the text
    goes by). The section of a chunk is the path in effect where the chunk starts."""
    levels = levels or {}
    stack = stack if stack is not None else []
    chunks: list[tuple[str, str]] = []      # (text, section at start)
    current, current_sec = "", section_of(stack)
    prev_head = False
    header = ""          # first row of the table we are inside, "" outside tables
    prev_row = False
    for unit in _units(text):
        is_head = unit in levels
        if is_head:
            _push(stack, unit, levels[unit], prev_head)
        prev_head = is_head
        row = _is_row(unit)
        if row and not prev_row:
            header = unit
        elif not row:
            header = ""
        prev_row = row
        if current and len(current) + 1 + len(unit) > TARGET_CHARS:
            chunks.append((current, current_sec))
            current_sec = section_of(stack)
            if row and header and unit != header:
                current = f"{header}\n{unit}"       # table continues: repeat the header
            else:
                current = f"{_overlap(current)}\n{unit}"
        else:
            if not current:
                current_sec = section_of(stack)
            current = f"{current}\n{unit}" if current else unit
    if current.strip():
        chunks.append((current, current_sec))
    return [Chunk(document_id, filename, page, i, c.strip(), title, s_, method,
                  any(_is_row(u) for u in c.split("\n")), needs_review)
            for i, (c, s_) in enumerate(chunks, 1) if c.strip()]


def build_chunks(document_id: str, filename: str, pages, title: str = "") -> list[Chunk]:
    """All chunks of a document. The heading path is carried from page to page."""
    levels = heading_levels(pages)
    if not title:                                   # no metadata title: first heading, else file name
        first = next((h for p in pages for h, _ in p.headings), "")
        title = first or filename.rsplit(".", 1)[0]
    out: list[Chunk] = []
    stack: list[tuple[str, int]] = []
    for p in pages:
        out += chunk_page(document_id, filename, p.page, p.text, title=title, levels=levels,
                          stack=stack, method=p.method, needs_review=p.needs_review)
    return out
