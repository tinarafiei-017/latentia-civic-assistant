"""Chat agent: cookie sessions, grounded Q&A, case lookup, and safe writes.

Write safety (hard rules, not left to the model):
  * a write is only ever *proposed*; the exact payload is shown and stored server-side;
  * only the plain message "confirm" executes it, "cancel" discards it;
  * the pending proposal is removed BEFORE the call, and the call is made once, never retried;
  * 503 / timeout means "cannot verify", never "not found" and never "saved"."""
from __future__ import annotations

import json
import re
import threading
import uuid
from dataclasses import dataclass, field

from agent import cases
from core import llm
from rag import qa
from rag.store import Index

MAX_TITLE, MAX_REPORT, MAX_NOTE = 120, 2000, 1000
REF = re.compile(r"\b([A-Za-z]{2,4}-\d{1,8})\b")


@dataclass
class Session:
    pending: dict | None = None
    current_ref: str | None = None
    lock: threading.Lock = field(default_factory=threading.Lock)


class Sessions:
    def __init__(self):
        self._s: dict[str, Session] = {}
        self._lock = threading.Lock()

    def get(self, sid: str | None) -> tuple[str, Session]:
        with self._lock:
            if sid and sid in self._s:
                return sid, self._s[sid]
            sid = uuid.uuid4().hex
            self._s[sid] = Session()
            return sid, self._s[sid]


# ------------------------------------------------------------------ helpers
def _word(msg: str) -> str:
    return re.sub(r"[^a-z]", "", msg.lower())


def _unavailable_reply(what: str) -> str:
    return (f"The case service is unavailable, so I cannot verify {what} right now. "
            "That does not mean the case is missing. Please try again shortly.")


def _case_facts(c: dict) -> str:
    lines = [f"reference: {c['case_reference']}", f"title: {c['title']}", f"status: {c['status']}",
             f"report: {c.get('report', '')}"]
    lines += [f"observation: {o}" for o in c.get("observations", [])]
    lines.append(f"appointment_date: {c.get('appointment_date')}")
    lines += [f"saved follow-up note: {f['note']}" for f in c.get("follow_ups", [])]
    return "\n".join(lines)


def _status_sentence(c: dict) -> str:
    s = c["status"]
    if s == "completed":
        return "It is marked completed."
    if s == "repair_pending":
        return ("It is NOT finished: the repair is still pending. "
                "An inspection is not a completed repair.")
    return "It is NOT finished: it has only been reported so far."


# ---------------------------------------------------------------- intents
def _classify(msg: str, known_refs: list[str]) -> dict:
    """Intent: ask | lookup | new_case | follow_up. LLM when configured, else rules."""
    if llm.llm_configured():
        try:
            out = llm.chat([
                {"role": "system", "content":
                 "Classify the staff message. Reply JSON only: "
                 '{"intent":"ask|lookup|new_case|follow_up","ref":null|string,"title":null|string,'
                 '"report":null|string,"note":null|string}. '
                 "new_case = they want a NEW case recorded (title/report copied from the message, not invented). "
                 "follow_up = they want a note/follow-up saved on an existing case (note = what the note should say). "
                 "lookup = asks about the status of a specific case. ask = anything else. "
                 f"Known case references: {known_refs}."},
                {"role": "user", "content": msg}], json_mode=True)
            data = json.loads(out)
            if data.get("intent") in {"ask", "lookup", "new_case", "follow_up"}:
                return data
        except (llm.ModelError, ValueError):
            pass
    return _rules(msg)


def _rules(msg: str) -> dict:
    low = msg.lower()
    ref = (REF.search(msg) or [None, None])[1]
    m = re.search(r"title\s*:\s*(.+?)\s*[.;\n]\s*report\s*:\s*(.+)", msg, re.I | re.S)
    if m or re.search(r"\b(open|create|log|record|raise)\b.*\b(new )?(case|repair report)\b", low) \
            or "new repair" in low:
        return {"intent": "new_case", "title": m.group(1).strip() if m else None,
                "report": m.group(2).strip() if m else None}
    if re.search(r"\b(leave|add|record|log|save|write)\b.*\b(note|follow[- ]?up)\b", low) \
            or re.search(r"\b(note|follow[- ]?up)\b.*\b(for|to) the (repairs? )?team\b", low):
        note = None
        n = re.search(r"(?:asking|ask|telling|tell|saying|say|that)\s+(?:them|the team|the repairs team)?\s*(?:to\s+)?(.+)$",
                      msg.strip().rstrip("."), re.I)
        if n:
            note = n.group(1).strip()
            note = note[0].upper() + note[1:]
        n2 = re.search(r"note\s*:\s*(.+)$", msg, re.I | re.S)
        if n2:
            note = n2.group(1).strip()
        return {"intent": "follow_up", "ref": ref, "note": note}
    if ref or re.search(r"\b(my|their|the) (repair|case)\b", low) or "status of" in low or "is it finished" in low:
        return {"intent": "lookup", "ref": ref}
    return {"intent": "ask"}


# ------------------------------------------------------------------- agent
class Agent:
    def __init__(self, index: Index):
        self.index = index
        self.sessions = Sessions()

    def handle(self, sid: str | None, message: str) -> tuple[str, dict]:
        sid, sess = self.sessions.get(sid)
        with sess.lock:
            reply, cites = self._turn(sess, message.strip())
        return sid, {"reply": reply, "citations": cites}

    # ---------------------------------------------------------------- turn
    def _turn(self, s: Session, msg: str):
        word = _word(msg)
        if word == "confirm":
            return self._confirm(s)
        if word == "cancel":
            if s.pending:
                s.pending = None
                return "Cancelled. Nothing was recorded.", []
            return "There is nothing pending to cancel. Nothing was recorded.", []
        if s.pending:
            return ("There is a proposal waiting and nothing has been saved yet:\n\n"
                    f"{s.pending['text']}\n\nReply 'confirm' to save it or 'cancel' to discard it."), []

        try:
            listing, list_err = cases.list_cases(), None
        except cases.CaseError as exc:
            listing, list_err = None, exc
        known = [c["case_reference"] for c in listing or []]
        intent = _classify(msg, known)
        kind = intent.get("intent")
        if kind == "new_case":
            return self._propose_case(s, intent)
        if kind == "follow_up":
            return self._propose_note(s, intent, listing, list_err, msg)
        ref = self._find_ref(msg, intent, listing, s)
        if ref or kind == "lookup":
            return self._lookup(s, msg, ref, list_err)
        return qa.answer(self.index, msg)

    def _find_ref(self, msg, intent, listing, s) -> str | None:
        ref = intent.get("ref") or (REF.search(msg) or [None, None])[1]
        if ref:
            return ref.upper()
        if listing:
            low = msg.lower()
            for c in listing:
                if c["title"].lower() in low:
                    return c["case_reference"]
        return None

    # --------------------------------------------------------------- lookup
    def _lookup(self, s: Session, msg: str, ref: str | None, list_err):
        if not ref:
            if list_err:
                return _unavailable_reply("the case"), []
            ref = s.current_ref
            if not ref:
                return "Which case do you mean? Give me the case reference or its title.", []
        try:
            c = cases.get_case(ref)
        except cases.CaseError as exc:
            if exc.kind == "not_found":
                return f"The case service has no case with reference {ref}. Please check the reference.", []
            if exc.kind == "unauthorized":
                return "I cannot verify the case: the case service rejected my credentials.", []
            return _unavailable_reply(f"case {ref}"), []
        s.current_ref = c["case_reference"]
        facts = _case_facts(c)
        head = f"Case {c['case_reference']} \"{c['title']}\": status {c['status']}. {_status_sentence(c)}"
        if c.get("observations"):
            head += " Latest observation: " + c["observations"][-1]
        if c.get("follow_ups"):
            head += f" {len(c['follow_ups'])} follow-up note(s) are saved (a note does not book a visit)."
        ask = (msg + "\n\nAlso state which guidance from the SOURCES applies to this repair "
               "(who is responsible and what the process is), citing the source numbers.")
        guidance, cites = qa.answer(self.index, ask if llm.llm_configured() else msg, case_facts=facts,
                                    min_cover=0.15, query=c["title"] + " repairs responsibilities")
        if llm.llm_configured():
            # the model saw the case facts; keep the hard status sentence in front
            return f"{head}\n\n{guidance}" if cites else head, cites
        if cites:
            return f"{head}\n\nGuidance that applies: {guidance}", cites
        return head, []

    # --------------------------------------------------------------- proposals
    def _propose_case(self, s: Session, i: dict):
        title, report = (i.get("title") or "").strip(), (i.get("report") or "").strip()
        if not title or not report:
            return ("To open a new case I need a title and a report, e.g. "
                    "'Title: ... Report: ...'. Nothing has been saved."), []
        if len(title) > MAX_TITLE or len(report) > MAX_REPORT:
            return (f"The title must be at most {MAX_TITLE} characters and the report at most "
                    f"{MAX_REPORT}. Nothing has been saved."), []
        text = f"I will create this case:\nTitle: {title}\nReport: {report}"
        s.pending = {"type": "create", "payload": {"title": title, "report": report}, "text": text}
        return text + "\n\nNothing has been saved yet. Reply 'confirm' to save it or 'cancel' to discard it.", []

    def _propose_note(self, s: Session, i: dict, listing, list_err, msg: str):
        ref = (i.get("ref") or "").upper() or self._find_ref(msg, i, listing, s) or s.current_ref
        note = (i.get("note") or "").strip()
        if not ref:
            return ("Which case should the note go on? Give me the case reference or title. "
                    "Nothing has been saved."), []
        if not note:
            return f"What should the note on {ref} say? Nothing has been saved.", []
        if len(note) > MAX_NOTE:
            return f"The note must be at most {MAX_NOTE} characters. Nothing has been saved.", []
        if listing is not None and ref not in {c["case_reference"] for c in listing}:
            return f"The case service has no case with reference {ref}. Nothing has been saved.", []
        text = (f"I will add this follow-up note to case {ref}:\n\"{note}\"\n"
                "A note only records text: it does not book a visit, contact the resident or change the status.")
        s.pending = {"type": "note", "ref": ref, "payload": {"note": note}, "text": text}
        return text + "\n\nNothing has been saved yet. Reply 'confirm' to save it or 'cancel' to discard it.", []

    # --------------------------------------------------------------- confirm
    def _snapshot(self, p: dict) -> set | None:
        """Read-only look taken just before a write, so an unknown outcome can be judged afterwards.
        None = could not read (then a failed write stays 'cannot verify')."""
        try:
            if p["type"] == "create":
                return {c["case_reference"] for c in cases.list_cases()}
            return {f["follow_up_id"] for f in cases.get_case(p["ref"]).get("follow_ups", [])}
        except cases.CaseError:
            return None

    def _read_back(self, p: dict, before: set | None) -> str:
        """After a write whose outcome is unknown (timeout / 503): look at the service (GET only,
        the write is NEVER retried). Returns saved | absent | unknown."""
        if before is None:
            return "unknown"
        try:
            if p["type"] == "create":
                for c in cases.list_cases():
                    if c["case_reference"] not in before:
                        full = cases.get_case(c["case_reference"])
                        if full.get("title") == p["payload"]["title"].strip() and \
                                full.get("report") == p["payload"]["report"].strip():
                            return f"saved:{full['case_reference']}"
                return "absent"
            for f in cases.get_case(p["ref"]).get("follow_ups", []):
                if f["follow_up_id"] not in before and f["note"] == p["payload"]["note"].strip():
                    return f"saved:{f['follow_up_id']}"
            return "absent"
        except cases.CaseError:
            return "unknown"

    def _confirm(self, s: Session):
        p, s.pending = s.pending, None            # removed first: a confirm can never run twice
        if not p:
            return "There is nothing to confirm. Nothing was recorded.", []
        before = self._snapshot(p)
        try:
            if p["type"] == "create":
                c = cases.create_case(**p["payload"])
                s.current_ref = c["case_reference"]
                return (f"Saved. Case {c['case_reference']} was created: \"{c['title']}\" "
                        f"(status {c['status']}). This only records the case: no visit is booked and the "
                        "resident has not been contacted."), []
            f = cases.add_follow_up(p["ref"], **p["payload"])
            return (f"Saved. Follow-up note {f['follow_up_id']} was added to case {p['ref']}. "
                    "This only records the note: no visit is booked, the resident has not been contacted "
                    "and the case status is unchanged."), []
        except cases.CaseError as exc:
            if exc.kind == "unavailable":
                found = self._read_back(p, before)
                if found.startswith("saved:"):
                    what = "case" if p["type"] == "create" else "follow-up note"
                    return (f"The service did not answer my request, but I read the records back and the "
                            f"{what} was saved ({found[6:]}). I did not retry."), []
                if found == "absent":
                    return ("The service did not answer my request. I read the records back: it was NOT "
                            "saved. I did not retry. Tell me if you want to propose it again."), []
                return ("The case service is unavailable, so the note/case could not be saved as far as I can "
                        "tell, but I cannot verify whether it was recorded. I did not retry. "
                        "Check the case list before trying again."), []
            if exc.kind == "not_found":
                return f"Not saved: the case service has no case {p.get('ref')}.", []
            if exc.kind == "invalid":
                return f"Not saved: the case service rejected the request ({exc.detail}).", []
            return "Not saved: the case service rejected my credentials.", []
