"""Developer tool: run extraction + chunking over a folder of PDFs and report.

  python dev_extract.py <folder-with-pdfs> [--show "Contact us by phone"] [--no-ocr]

Set OCR_MODEL_DIR to the folder with the three workshop ONNX models.
"""
import argparse
import json
import sys
import time
from pathlib import Path

from ingestion.chunking import build_chunks
from ingestion.extract import extract_pdf, pdf_title


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("folder")
    ap.add_argument("--show", help="print extracted text of PDFs whose name contains this")
    ap.add_argument("--no-ocr", action="store_true")
    ap.add_argument("--out", help="write one text file per PDF (page by page) into this folder")
    ap.add_argument("--json", help="write a per-page report to this file")
    a = ap.parse_args()

    ocr = None
    if not a.no_ocr:
        from ocr import OcrEngine
        ocr = OcrEngine()
        print("OCR:", ocr.describe())
    report, total_chunks, total_pages = [], 0, 0
    all_chunks: list[dict] = []
    for pdf in sorted(Path(a.folder).glob("*.pdf")):
        t0 = time.perf_counter()
        pages = extract_pdf(pdf.read_bytes(), ocr)
        elapsed = time.perf_counter() - t0
        chunks = build_chunks(pdf.stem, pdf.name, pages, pdf_title(pdf.read_bytes()))
        total_chunks += len(chunks)
        total_pages += len(pages)
        methods = {m: sum(p.method == m for p in pages) for m in
                   ("native", "native+ocr", "ocr", "empty")}
        flagged = [p.page for p in pages if p.needs_review]
        print(f"{pdf.name[:58]:58} {len(pages):2}p {len(chunks):3} chunks "
              f"{ {k: v for k, v in methods.items() if v} } {elapsed:5.1f}s"
              + (f"  review pages {flagged}" if flagged else ""))
        all_chunks.extend({"file": pdf.name, "page": c.page, "chunk": c.index, "title": c.title,
                           "section": c.section, "method": c.method, "has_table": c.has_table,
                           "needs_review": c.needs_review, "chars": len(c.text)} for c in chunks)
        report.append({"file": pdf.name, "pages": [p.__dict__ for p in pages],
                       "chunks": len(chunks), "seconds": round(elapsed, 2)})
        if a.out:
            Path(a.out).mkdir(parents=True, exist_ok=True)
            body = []
            for p in pages:
                flags = f"method={p.method}" + (f", native_tables={p.tables}" if p.tables else "") + (f", ocr_tables={p.ocr_tables}" if p.ocr_tables else "") + (f", removed_header_footer={p.removed}" if p.removed else "")
                if p.needs_review:
                    flags += f", NEEDS REVIEW ({p.ocr_low_confidence} low-confidence OCR lines)"
                body.append(f"===== PAGE {p.page} ({flags}) =====\n{p.text}\n")
            (Path(a.out) / (pdf.stem + ".txt")).write_text("\n".join(body), encoding="utf-8")
        if a.show and a.show.lower() in pdf.name.lower():
            for p in pages:
                print(f"\n--- {pdf.name} page {p.page} ({p.method}) ---\n{p.text}")
    print(f"\nTOTAL {total_pages} pages, {total_chunks} chunks")
    if a.out:
        (Path(a.out) / "_chunks_metadata.json").write_text(json.dumps(all_chunks, indent=1), encoding="utf-8")
    if a.json:
        Path(a.json).write_text(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
