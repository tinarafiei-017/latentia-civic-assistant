"""Did the extraction lose anything?  `python audit_extraction.py <folder-with-pdfs> [--no-ocr]`

For every PDF page that has native text, the raw words straight from PyMuPDF are compared with
what `extract_pdf` produced (same character clean-up on both sides). A word counts as kept when it
is in the output or in the lines we removed on purpose (header/footer, listed in `removed`).
Numbers (phone numbers, dates, codes) are reported separately: losing one is the worst case.
OCR pages cannot be compared with a text layer; for them the audit reports how many OCR lines were
dropped (low confidence / symbols only) and how many are flagged low confidence."""
from __future__ import annotations

import re
import sys
from collections import Counter
from pathlib import Path

import pymupdf

from ingestion.extract import clean_text, extract_pdf
from ingestion.ocr import OcrEngine


def toks(text: str) -> Counter:
    out = []
    for w in clean_text(text).split():
        w = re.sub(r"^\W+|\W+$", "", w.lower())      # punctuation around a word does not matter
        if w:
            out.append(w)
    return Counter(out)


def audit_pdf(path: Path, ocr) -> dict:
    data = path.read_bytes()
    pages = extract_pdf(data, ocr)
    rep = {"pages": len(pages), "native_pages": 0, "ocr_pages": 0, "raw_words": 0, "missing": Counter(),
           "extra": Counter(), "ocr_dropped": 0, "ocr_low": 0, "needs_review": []}
    with pymupdf.open(stream=data, filetype="pdf") as pdf:
        for page, pt in zip(pdf, pages):
            rep["ocr_dropped"] += pt.ocr_dropped
            rep["ocr_low"] += pt.ocr_low_confidence
            if pt.needs_review:
                rep["needs_review"].append(pt.page)
            raw = page.get_text("words")
            if pt.method == "ocr" or not raw:
                rep["ocr_pages"] += 1
                continue
            rep["native_pages"] += 1
            have = toks(pt.text) + toks(" ".join(pt.removed))
            want = toks(" ".join(w[4] for w in raw))
            rep["raw_words"] += sum(want.values())
            for w, n in want.items():
                if have[w] < n:
                    rep["missing"][w] += n - have[w]
            out_only = toks(pt.text)
            for w, n in out_only.items():          # words in the output that are not in the PDF (duplicates)
                if w != "|" and w and n > want[w]:
                    rep["extra"][w] += n - want[w]
    return rep


def main() -> None:
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    ocr = None if "--no-ocr" in sys.argv else OcrEngine()
    total_raw = total_missing = total_extra = 0
    for pdf in sorted(Path(args[0]).glob("*.pdf")):
        r = audit_pdf(pdf, ocr)
        miss = sum(r["missing"].values())
        total_raw += r["raw_words"]; total_missing += miss; total_extra += sum(r["extra"].values())
        nums = {w: n for w, n in r["missing"].items() if any(c.isdigit() for c in w)}
        pct = 100 * (1 - miss / r["raw_words"]) if r["raw_words"] else 100.0
        print(f"{pdf.name[:58]:58} pages {r['pages']:>2} (native {r['native_pages']}, ocr {r['ocr_pages']})"
              f"  words kept {pct:5.1f}%  missing {miss:>3}  numbers missing {sum(nums.values())}")
        if r["missing"]:
            print("    missing:", dict(r["missing"].most_common(12)))
        if r["extra"]:
            print("    extra (duplicated or invented) words:", dict(r["extra"].most_common(12)))
        if r["ocr_pages"] or r["ocr_dropped"]:
            print(f"    OCR: dropped lines {r['ocr_dropped']}, low-confidence lines {r['ocr_low']}, review pages {r['needs_review']}")
    print(f"\nTOTAL native words {total_raw}, missing {total_missing} ({100*(1-total_missing/max(total_raw,1)):.2f}% kept), extra {total_extra}")


if __name__ == "__main__":
    main()
