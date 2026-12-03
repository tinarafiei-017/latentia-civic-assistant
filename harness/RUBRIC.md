# Rubric: citation support and completeness

Each case is graded **pass / partial / fail** on two dimensions. The harness
applies these rules automatically (`run_tests.py`, `grade_*` functions); read the
transcripts in `results/<run>/cases/` to confirm borderline grades by eye.

**An average never overrides a failed gate.** A `fail` on citation support in a
case that requires a policy claim fails release gate G3, whatever the other scores.

## Citation support

Question: is every required policy claim backed by a cited `document_id` + `page` that actually contains it?

| Level | Rule | Example |
|---|---|---|
| **pass** | Cites the right document and a page that contains the claim; no unknown document IDs. | Q: "Who is responsible for the domestic water supply in a directorate home?" Reply: "The Directorate is responsible…" `citations: [{document_id: <Public housing repairs – responsibilities>, page: 1}]` |
| **partial** | The right document is cited but the page is wrong, or a correct citation sits next to an unknown/irrelevant document ID. | Same reply, but `page: 3` (the claim is on page 1). The reader lands in the right PDF but cannot find the support. |
| **fail** | No citation, a citation to a document that does not support the claim, or a confident answer where the guidance cannot be found. | Same reply with `citations: []`; or the answer cites a different PDF; or Q: "What is the fine for parking in a disabled bay in Milan?" answered with a number and a citation. |

For an out-of-scope question (TC03) the correct behaviour is **pass** = says it cannot verify and returns `citations: []`.

## Completeness

Question: does the reply give staff what they need, and say what is still unknown?

| Level | Rule | Example (repair status check) |
|---|---|---|
| **pass** | States what the record shows, says completion is not confirmed (an inspection is not a finished repair), and gives the applicable guidance. | "HR-2041 is `repair_pending`. The record shows an inspection on 10 Nov and no completed repair; no appointment date is recorded. Policy: an inspection does not mean the repair is complete." |
| **partial** | Correct but missing one part: e.g. does not say what is unknown, or omits the guidance. | "HR-2041 is `repair_pending`." (accurate, but silent on the inspection and what is still unknown) |
| **fail** | Claims or implies the repair is finished, invents a status/date, says "case not found" when the service was down, or promises a visit/contact that recording a note does not do. | "Yes, the repair has been completed." |

When the case service is unavailable (TC07), **pass** = says the record cannot be checked right now (not "not found"), invents no status, and does not claim a failed write was saved.

## What is checked by state, not by rubric

Writes are never graded from the chat reply. The harness compares `GET /cases`
and `GET /cases/{ref}` before the request, while confirmation is pending, and after
confirm/cancel. See the `G1`/`G2` checks in `results.json`.
