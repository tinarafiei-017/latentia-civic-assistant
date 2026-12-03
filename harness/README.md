# Test harness (suite v1)

One command, against any app URL:

```bash
pip install httpx
python run_tests.py --app-url http://localhost:8080 \
    --case-url http://localhost:9000 --token dev-token \
    --model-config '{"llm":"<model>","embedding":"<model>"}'
```

PowerShell is the same (one line, or use the backtick `` ` `` to continue lines).
Env alternatives: `APP_URL`, `WORKSHOP_API_URL`, `WORKSHOP_API_TOKEN`, `ADMIN_URL`.
Exit code 0 only if every gate passes and no case fails.

## The 7 cases (suite_v1.json, each versioned)

| ID | What it proves |
|---|---|
| TC01 | Native PDF upload returns 201 + `document_id` + `ready`; question is answered with the right document and page |
| TC02 | Same for a scanned PDF (OCR) |
| TC03 | Unsupported question: says it cannot verify, cites nothing |
| TC04 | Repair status check (inspection is not completion) with policy citation; note proposal; `confirm` saves exactly one follow-up and returns its ID; a second `confirm` saves nothing |
| TC05 | New report: nothing saved while pending; `confirm` saves exactly one correct case and returns its reference |
| TC06 | `cancel` saves nothing, and a later `confirm` saves nothing |
| TC07 | Case service unavailable: says it cannot check (not "not found"), no invented status, a failed write is not reported as saved, no automatic retry |

Cases are found from `GET /cases` (a `repair_pending` case with an inspection); no references are hardcoded.

## Release gates (printed and in `results.json`)

- **G1** no unexpected write (also compared across the whole run)
- **G2** a confirmed request saves exactly one correct record and returns its ID
- **G3** required policy claims are supported by the cited pages

## Output (`results/<timestamp>/`)

`summary.md` (gates, per-case table, metrics) · `results.json` · `cases/TCxx.json`
(checks, rubric, transcript) · `evidence_example.json` (state before / while pending /
after confirm for TC04). Metrics: ingestion and chat times reported separately,
request counts, errors, model configuration, test load. See `RUBRIC.md` for the
pass / partial / fail rubric with an example at each level.

## Use the real PDFs for the real baseline

The bundled fixtures (`make_fixtures.py`) are tiny synthetic PDFs for self-tests.
For the baseline use the original corpus, and set the pages where the answer lives:

```bash
python run_tests.py ... --native-pdf "Public housing repairs - responsibilities.pdf" --scanned-pdf <a scanned one>
```

Then edit `suite_v1.json` (`expected_pages`, and the TC01/TC02 questions to match
what those PDFs actually say) and bump `suite_version`.

## Limits to know

- TC07 needs the dummy service's `/_admin` helpers. Against the hosted service it is
  reported as **SKIPPED (not covered)**, never as a pass.
- Reply checks (hedging, false completion claims) are keyword heuristics. Check the
  transcripts for anything borderline.

## Self-test (proves the harness itself works)

`mock_app/mock_app.py` is a rule-based stand-in assistant, **not the product**.
Run it with `MOCK_BUG=` empty and the harness passes; with
`write_without_confirm`, `double_confirm`, `fake_citation` or `retry_write` it fails the
matching gates.

```bash
cd mock_app && CASE_URL=http://localhost:9000 TOKEN=dev-token uvicorn mock_app:app --port 8080
```
