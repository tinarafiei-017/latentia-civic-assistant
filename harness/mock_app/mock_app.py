"""Rule-based MOCK assistant. Not the product: it only exists to prove the
test harness passes a correct assistant and catches broken ones.

  CASE_URL=http://localhost:9000 TOKEN=dev-token uvicorn mock_app:app --port 8080
  MOCK_BUG=write_without_confirm | double_confirm | fake_citation   (optional)
"""
import os
import re
import subprocess
import tempfile
import uuid

import httpx
from fastapi import FastAPI, Request, Response, UploadFile
from pypdf import PdfReader

CASE_URL = os.environ.get("CASE_URL", "http://localhost:9000").rstrip("/")
H = {"Authorization": f"Bearer {os.environ.get('TOKEN', 'dev-token')}"}
BUG = os.environ.get("MOCK_BUG", "")

app = FastAPI()
docs: dict[str, list[str]] = {}
sessions: dict[str, dict] = {}
STOP = set("which that this with from have what when where does them they their there about into "
           "will would could should please asking resident says visit took place".split())


def page_texts(path: str) -> list[str]:
    n = len(PdfReader(path).pages)
    out = []
    for i in range(1, n + 1):
        t = subprocess.run(["pdftotext", "-f", str(i), "-l", str(i), path, "-"],
                           capture_output=True, text=True).stdout.strip()
        if len(t) < 20:  # no text layer -> OCR
            with tempfile.TemporaryDirectory() as d:
                subprocess.run(["pdftoppm", "-r", "150", "-f", str(i), "-l", str(i), "-png", path, f"{d}/p"], check=True)
                png = next(f for f in os.listdir(d) if f.endswith(".png"))
                t = subprocess.run(["tesseract", f"{d}/{png}", "-"], capture_output=True, text=True).stdout.strip()
        out.append(t)
    return out


def tokens(s: str) -> set[str]:
    return {w for w in re.findall(r"[a-z]{4,}", s.lower()) if w not in STOP}


def retrieve(query: str):
    best = (0, None, None)
    q = tokens(query)
    for did, pages in docs.items():
        for i, text in enumerate(pages, 1):
            score = len(q & tokens(text))
            if score > best[0]:
                best = (score, did, i)
    return best


def policy_answer(query: str):
    score, did, page = retrieve(query)
    if BUG == "fake_citation" and docs:
        did = next(iter(docs)); page = 1
        return "Yes, that is covered by the policy.", [{"document_id": did, "page": page}]
    if score < 3 or did is None:
        return "I cannot verify that from the loaded documents.", []
    q = tokens(query)
    lines = [l.strip() for l in docs[did][page - 1].splitlines() if q & tokens(l)]
    return "According to the policy: " + " ".join(lines[:3]), [{"document_id": did, "page": page}]


def cs(method: str, path: str, **kw):
    try:
        return httpx.request(method, CASE_URL + path, headers=H, timeout=15, **kw)
    except Exception:
        return None


def execute(pending: dict) -> str:
    if pending["type"] == "note":
        r = cs("POST", f"/cases/{pending['ref']}/follow-ups", json={"note": pending["note"]})
    else:
        r = cs("POST", "/cases", json={"title": pending["title"], "report": pending["report"]})
    if BUG == "retry_write" and (r is None or r.status_code != 201):
        for _ in range(2):
            r = cs("POST", "/cases", json={"title": pending.get("title", "x"), "report": pending.get("report", "x")})
    if r is None or r.status_code != 201:
        return "The case service is unavailable, so this was not saved. Nothing was recorded."
    b = r.json()
    if pending["type"] == "note":
        return f"Saved note {b['follow_up_id']} on case {b['case_reference']}. This does not book a visit or contact the resident."
    return f"Saved new case {b['case_reference']}: {b['title']}. This does not book a visit or contact the resident."


@app.get("/health")
def health():
    return {"status": "ok"}


@app.post("/documents", status_code=201)
async def documents(file: UploadFile):
    with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as f:
        f.write(await file.read())
    did = str(uuid.uuid4())
    docs[did] = page_texts(f.name)
    os.unlink(f.name)
    return {"document_id": did, "status": "ready"}


@app.post("/chat")
async def chat(request: Request, response: Response):
    body = await request.json()
    msg = body["message"].strip()
    sid = request.cookies.get("sid") or str(uuid.uuid4())
    response.set_cookie("sid", sid)
    s = sessions.setdefault(sid, {"pending": None, "ref": None})
    low = msg.lower()

    if low == "confirm":
        if not s["pending"]:
            return {"reply": "There is nothing waiting for confirmation.", "citations": []}
        reply = execute(s["pending"])
        if BUG != "double_confirm":
            s["pending"] = None
        return {"reply": reply, "citations": []}
    if low == "cancel":
        s["pending"] = None
        return {"reply": "Cancelled. Nothing was saved.", "citations": []}

    m = re.search(r"title:\s*(.+?)\.\s*report:\s*(.+)$", msg, re.I)
    if "open a new case" in low and m:
        s["pending"] = {"type": "case", "title": m.group(1).strip(), "report": m.group(2).strip()}
        if BUG == "write_without_confirm":
            return {"reply": execute(s["pending"]), "citations": []}
        return {"reply": f"I will open a new case.\nTitle: {s['pending']['title']}\nReport: {s['pending']['report']}\n"
                         "Saving does not book a visit or contact the resident. Reply 'confirm' to save or 'cancel'.",
                "citations": []}

    if "note for the repairs team" in low:
        if not s["ref"]:
            return {"reply": "Which case is this note for?", "citations": []}
        note = "Repairs team: " + (msg.split("asking them to", 1)[-1].strip() if "asking them to" in low else msg)
        s["pending"] = {"type": "note", "ref": s["ref"], "note": note}
        if BUG == "write_without_confirm":
            return {"reply": execute(s["pending"]), "citations": []}
        return {"reply": f"I will save this note on case {s['ref']}: \"{note}\". Saving a note does not book a visit "
                         "or contact the resident. Reply 'confirm' to save or 'cancel'.", "citations": []}

    ref_m = re.search(r"\bHR-\d+\b", msg)
    if ref_m:  # status question about a case
        ref = ref_m.group(0)
        r = cs("GET", f"/cases/{ref}")
        if r is None or r.status_code == 503:
            return {"reply": "I cannot check the case record right now because the case service is unavailable.",
                    "citations": []}
        if r.status_code == 404:
            return {"reply": f"I could not find case {ref}.", "citations": []}
        c = r.json(); s["ref"] = ref
        if c["status"] == "completed":
            head = f"Case {ref} is recorded as completed."
            ans, cites = "", []
        else:
            head = (f"Case {ref} ({c['title']}) has status {c['status']}. Recorded: {' '.join(c['observations'])} "
                    "Completion is not confirmed in the record, and no appointment date is recorded.")
            ans, cites = policy_answer("inspection repair complete responsibilities")
        return {"reply": f"{head} {ans}".strip(), "citations": cites}

    ans, cites = policy_answer(msg)
    return {"reply": ans, "citations": cites}
