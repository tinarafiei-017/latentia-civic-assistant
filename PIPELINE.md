# Pipeline: what runs, with what, and what is still missing

## Status of the 13 steps

| # | Step | Status |
|---|---|---|
| 1 | Extraction (native + OCR + tables) | done, OCR with the real workshop models |
| 2 | Clean-up / normalization (characters, quotes, header/footer) | done |
| 3 | Chunking (page-local, table headers repeated) | done |
| 4 | Embedding | done; run with `baai/bge-m3` via OpenRouter (2026-12-03, only the 2 harness PDFs were ingested with it); `qwen3-embedding-8b` not compared yet |
| 5 | Index (persisted, starts empty) | done |
| 6 | Retrieval (keyword + vector, fused) | done |
| 7 | Rerank | done; LLM scoring ran in the real-model harness run; offline = light heuristic |
| 8 | Grounded answer + citations | done; harness 7/7 with `ministral-8b-2512` (1 run). TC04 first failed (the model answered without `[n]`), fixed by a stricter question and one repeat |
| 9 | Read cases | done |
| 10 | Write cases with confirm/cancel | done, tested |
| 11 | Test harness + evidence | done (offline dev mode and one real-model run) |
| 12 | Real OCR models, real LLM/embedding, speed numbers | OCR models done (section 2); real LLM + embedding via OpenRouter done (1 run); vLLM on the Spark and speed numbers there: not yet |
| 13 | Docker arm64, 2 slides, release day | Dockerfile + compose written (clone+build path and docker-save path), built and run with docker compose on Linux (WSL2, amd64); arm64 build and the Spark run: not yet |

Single source of truth for the extraction side. Updated with the code.

## 1. Extraction (`app/ingestion/extract.py`, `app/ingestion/ocr.py`)

| Step | Tool | Notes |
|---|---|---|
| Native text | PyMuPDF 1.27 `get_text("blocks", sort=True)` | reading order, top to bottom |
| Native tables | PyMuPDF `find_tables()` | one line per row, `cell \| cell \| cell`; table area removed from plain text |
| Decide OCR | rule in `extract.py` | page with < 40 native characters: whole page. Image with side >= 80 pt and >= 3% of the page: that region. Smaller images (logos, icons) are skipped |
| OCR tables | `app/ingestion/tables.py`, geometry only | OCR line boxes -> visual rows -> cells -> columns; wrapped lines/bullets glued to their cell; first row = header; a table continued on the next page reuses the previous header. A run needs a header + 4 data rows, else stays plain text |
| Reading order | `app/ingestion/layout.py` | OCR lines and rebuilt tables are ordered with a recursive XY-cut: first cut at empty vertical gutters (columns, read left to right), then at empty horizontal gaps (blocks, top to bottom). Lines made only of symbols (icons) are dropped |
| Header/footer | `strip_boilerplate` in `extract.py` | top/bottom 8% of the page AND (same text on another page, digits ignored, OR print pattern: timestamp, `n/m`, URL alone). Removed lines are kept per page as metadata (`removed`), shown in the page header of `extracted/*.txt` |
| OCR | RapidOCR 3.9.2, ONNX Runtime CPU, 300 DPI render | lines with score >= 0.50 kept; < 0.90 flags the page `NEEDS REVIEW` |

**OCR models.** The Workshop 5/6 models, verified by SHA-256 in `ocr.py` (profile `workshop-models`):
`en_PP-OCRv3_det_mobile.onnx`, `en_PP-OCRv5_rec_mobile.onnx`, `ch_ppocr_mobile_v2.0_cls_mobile.onnx`
(settings: `text_score=0.0`, `max_side_len=4096`, CPU, threads 2/1). They are in `models/`
(mounted at `/models`, `OCR_MODEL_DIR=/models`). The `extracted/` files were produced with them.
If a file is missing or has a different hash the engine falls back to the models packaged with RapidOCR
and says `DEV-FALLBACK-packaged-rapidocr-models`. Compared with the fallback, the real models removed the
OCR typos seen before ("Ćentral", "Accèssibility", stray "口") and are about 3x faster on scanned pages.
Pages that use OCR: both scanned PDFs and page 12 of the Written Statement.

## 1b. Did extraction lose anything? (`app/eval/audit_extraction.py`)

`python -m eval.audit_extraction <folder-with-pdfs>` compares, for every page that has a text layer, the raw words
from PyMuPDF with our output (same character clean-up on both sides; lines removed on purpose as
header/footer count as kept). It reports missing words, missing numbers (phone numbers, dates, codes: the worst
case) and extra words (duplicates).

Extraction audit on the 12 PDFs (`app/eval/audit_extraction.py`, extraction only, not through `POST /documents`): **8388 native words, 0 missing, 0 numbers missing (100.00% kept)**.
The first run found a real loss (page 5 of the Written Statement: a note under a table was dropped together with
a text block that overlapped the table); fixed by dropping only the lines that are inside a table. The 71
"extra" words all come from OCR of the infographic on page 12 (it has no text layer, so OCR adds words).
OCR-only pages (the two scanned PDFs) have no text layer to compare with: the audit reports dropped and
low-confidence OCR lines instead (0 and 1 low-confidence lines on the scanned PDFs, review page 12 of the Written Statement).

## 2. Character clean-up (`clean_text` in `extract.py`)

Characters only; words and numbers are never altered.
No-break / special spaces become a normal space. Soft hyphen (U+00AD) becomes `-`
(in these PDFs it stands for a real hyphen or dash). Zero-width characters removed.
Ligatures `ﬁ ﬂ ﬀ ﬃ ﬄ` expanded. Greek question mark becomes `;`, non-breaking hyphen becomes `-`.
Private-use icon glyphs removed with the empty lines they leave. Trailing spaces trimmed.

## 2b. Metadata enrichment (`extract.py` headings, `chunking.py`)

Every chunk carries, besides `document_id`, `filename`, `page`:

| Field | Where it comes from |
|---|---|
| `title` | PDF metadata title; else the first heading; else the file name |
| `section` | open heading path where the chunk starts, e.g. `Public housing repairs - responsibilities > Electrical > Directorate's responsibility`; carried from page to page |
| `method` | `native` / `ocr` / `native+ocr` (from the page) |
| `has_table` | the chunk contains table rows |
| `needs_review` | the page had low-confidence OCR lines |

Heading detection is generic (no per-document rules): native pages use font size (>= 1.12 x the body size)
or all-bold lines; scanned pages use line height (>= 1.3 x the page median). A heading is a short label:
sentences, URLs, e-mails, phone numbers and table rows are rejected. Levels come from the distinct sizes
in the document (biggest = level 1); a lower-case second line of a heading is joined to it.

How the metadata is used:
- **Embeddings** get `title - section` + text (`Chunk.embed_text`); the stored and cited text stays exactly as extracted.
- **LLM prompt**: each source is labelled `title, section, page n`.
- **Keyword search (BM25) does NOT use the section**: tested, it pulled the kitchen page above the plumbing page
  for a leaking kitchen tap (TC04 became PARTIAL), so BM25 sees the chunk text only.
- `needs_review` and `method` are for people: `extracted/_chunks_metadata.json` lists them for all chunks.
- Old `index.json` files still load (new fields have defaults).

Limits: the heading in effect at the START of a chunk is stored; a chunk that spans two topics shows both
in its text but only the first heading as `section`. Scanned pages have one flat heading level, so their
paths are shallow. Headings are for context only: they never change the text that is cited.

## 3. Chunking (`app/ingestion/chunking.py`)

Page-local: a chunk never crosses a page, so a citation always has exactly one page.
Target ~1600 characters (~400 tokens), maximum 2048, overlap 200 characters.
Chunk id: `<document>:p<page>:c<index>`. Result on the 12 PDFs: 46 pages, 59 chunks.
(The workshop's structure-based pipeline produced 211 smaller chunks; size will be tuned with retrieval tests.)

## 4. Index, retrieval, answers (`rag/store.py`, `rag/qa.py`, `core/llm.py`)

- `POST /documents` is synchronous: extract -> chunk -> embed -> save to `DATA_DIR` (starts empty), then 201 `{document_id, status:"ready"}`. `document_id` = `doc_` + first 16 hex of the SHA-256 of the file (same file again = replaced, not duplicated).
- Search = BM25 keyword search (always) + vector search (only when `EMBEDDING_MODEL` is set), merged with reciprocal-rank fusion. Top 5 chunks.
- Answer: with `LLM_MODEL` set, the model answers only from the numbered chunks and cites `[n]`; `[n]` becomes `{document_id, page}`. No valid citation or "cannot verify" -> the app returns the hedge with no citations.
- **OFFLINE DEV MODE** (no `LLM_MODEL`): keyword search + extractive answers (quotes the best sentences of the best page) + rule-based intents. It exists so everything runs without a key. It is NOT release quality: answers are clumsy, wording matters.
- Rerank (`qa.rerank`): 8 candidates -> top 5. With an LLM it scores each passage 0-10; offline it keeps the retrieval order and pushes very weak matches down.
- Chunks: a table that continues into the next chunk starts it with its header row; the overlap between chunks is made of whole lines, never half a table row.

### Vector database: Qdrant (`app/rag/vectordb.py`)

- `docker compose` starts a `qdrant` service (image `qdrant/qdrant:v1.12.4`, multi-arch, volume `qdrant-data`); the app talks to it through `QDRANT_URL=http://qdrant:6333`.
- With `QDRANT_URL` empty the app uses Qdrant's local-file mode under `DATA_DIR/qdrant` (same API, no server): used for development and tests.
- One collection `chunks`, cosine distance, one point per chunk. Payload: `chunk_id, document_id, page, title, section, method, has_table, needs_review` (so searches can be filtered by document later). The chunk text stays in `index.json`; BM25 runs on it in memory.
- Search = BM25 + Qdrant vector search merged with reciprocal-rank fusion. If Qdrant or the embedding service fails during a search, keyword search still answers.
- Re-uploading a PDF replaces its points. A different embedding size (another model) recreates the collection: re-upload the PDFs (or delete the `app-data` and `qdrant-data` volumes).
- Tested with a fake embedding server: a query with no shared keyword finds the right chunk through Qdrant only; re-upload replaces points; data survives a restart; dimension change works. NOT tested: a real Qdrant server container and real embedding models (no Docker or OpenRouter access in the build sandbox).

### Prompts (`app/prompts/`)

The language model is used in three places only: intent classification, rerank and the grounded answer. Their texts are plain files, not Python strings:
`prompts/answer.md`, `answer_reminder.md`, `rerank.md`, `intent.md` (list and purpose in `prompts/README.md`).
`core/prompts.py` loads them once at start-up; a missing file stops the app immediately with a clear message.
Prompts change what the model says, never whether something is saved: confirm-before-write, one write, no retry and "cannot verify" are enforced in `agent/agent.py`.
After editing a prompt: `docker compose up --build -d`, then run the harness again.

## 5. Agent (`app/agent/agent.py`, `app/agent/cases.py`)

- Cookie `latentia_sid` -> server-side session (pending proposal, last case). In memory: lost on restart.
- Read: `GET /cases`, `GET /cases/{ref}`. Status sentence is built from the `status` field: "inspection is not a completed repair".
- Write: only *proposed* (exact payload shown); plain `confirm` executes once, plain `cancel` discards. The pending proposal is removed BEFORE the call; no retry. 503/timeout = "cannot verify", never "not found", never "saved".
- Intent (new case / note / lookup / question): the LLM when configured, otherwise simple rules (`Title: ... Report: ...`, "leave a note ...", a case reference or title).

### Write whose answer is lost (timeout)

The brief: "Do not retry a timed-out write automatically; read back the case list or case details first."
After a write that ends in timeout / 503 the agent now does ONE read (GET only): for a note it looks for a new
`follow_up_id` with the same note on that case; for a case it looks for a new reference with the same title and
report (the references / IDs are snapshotted just before the write). It then says `saved (ID)`, `NOT saved`, or
`cannot verify` (when the read fails too). The write is never repeated. Test: `cd app && python -m tests.test_lost_response`
(4 cases: saved-but-answer-lost and never-reached, for a note and for a case; each must show exactly 1 write call).

## 6. Test evidence

`harness/suite_real_pdfs.json` with the real PDFs, empty index, workshop OCR models, dummy case service:
**7/7 PASS, gates G1-G3 PASS** in offline dev mode (run before the real models); and again **7/7 PASS, G1-G3 PASS** with `mistralai/ministral-8b-2512` + `baai/bge-m3` (2026-12-03, one run, report in `harness/results/20261203-114512` on the dev laptop, not in this folder). TC02 (scanned
recycling PDF) passes now: the vehicle table is rebuilt with its columns, so the page-3 table is found.
Command in `harness/README.md`. Through the real `/documents` path only 2 PDFs (native + scanned) have been ingested so far; all 12 through it with real models: still to do.

## 7. Not done yet

- Real models: tested once through OpenRouter. Not yet: vLLM on the Spark, several repeats, all 12 PDFs through `/documents`, `qwen3-embedding-8b` vs `bge-m3`, chunk-size comparison
- Known limits: boilerplate on a 1-page PDF only caught by print patterns; a heading repeated in the page zone (e.g. "Make a complaint" p.1/p.5) is removed as header
- Sessions are in memory; one PDF is ingested at a time (scanned PDFs take about 5 s per page with the workshop OCR models on this machine's CPU, 4 s for the 2-page phone scan, 20 s for the 4-page recycling scan; a large scan makes `POST /documents` slow)
- Docker image for linux/arm64: the stack runs on amd64 Linux; the arm64 build was never made or tested
- 2-slide presentation (an English overview deck exists); release-day runbook is in README.md

## 8. Check by eye

`extracted/<pdf>.txt`: one file per PDF, page by page, each page header shows its method
(`native`, `ocr`, `native+ocr`) and whether it needs review. Regenerate with:

```
cd app
OCR_MODEL_DIR=<folder with the 3 models> python -m eval.dev_extract <folder with the 12 PDFs> --out ../extracted
```

Source of the 12 PDFs used so far: the Workshop 6 solution zip, `data/latentia/documents/`.
