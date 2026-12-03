#!/usr/bin/env python3
"""Latentia HTTP test harness (suite v1).

One command:

  python run_tests.py --app-url http://localhost:8080 \
      --case-url http://localhost:9000 --token dev-token

It talks to the app only over HTTP. Writes are verified against the case
service itself (GET /cases and GET /cases/{ref}), never from the chat reply:
state is snapshotted before the request, while confirmation is pending, and
after confirm / cancel.

Env alternatives: APP_URL, WORKSHOP_API_URL, WORKSHOP_API_TOKEN, ADMIN_URL.

Test-only helpers (/_admin/*) exist on our dummy case service. The hosted
service has no such helpers: TC07 is then reported as SKIPPED, not passed.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import statistics
import sys
import time
from pathlib import Path
from typing import Any

import httpx

HERE = Path(__file__).parent

# --------------------------------------------------------------- recording
class Recorder:
    def __init__(self) -> None:
        self.requests: dict[str, int] = {}
        self.timings: dict[str, list[float]] = {"chat": [], "ingestion": []}
        self.errors: list[str] = []

    def count(self, key: str) -> None:
        self.requests[key] = self.requests.get(key, 0) + 1


REC = Recorder()


def call(client: httpx.Client, method: str, url: str, *, label: str,
         category: str | None = None, **kw: Any) -> tuple[httpx.Response | None, float]:
    """One HTTP call: counted, timed, exceptions recorded (never raised)."""
    REC.count(label)
    t0 = time.perf_counter()
    try:
        resp = client.request(method, url, **kw)
    except Exception as exc:  # network error / timeout
        REC.errors.append(f"{label}: {type(exc).__name__}: {exc}")
        return None, time.perf_counter() - t0
    elapsed = time.perf_counter() - t0
    if category:
        REC.timings[category].append(elapsed)
    return resp, elapsed


# ------------------------------------------------------------ case service
class CaseAPI:
    def __init__(self, base: str, token: str, admin_base: str) -> None:
        self.base = base.rstrip("/")
        self.admin = admin_base.rstrip("/")
        self.http = httpx.Client(timeout=30)
        self.headers = {"Authorization": f"Bearer {token}"}

    def get(self, path: str) -> httpx.Response | None:
        r, _ = call(self.http, "GET", self.base + path, label="case_service:GET",
                    headers=self.headers)
        return r

    def snapshot(self) -> dict[str, dict]:
        """Full record of every case, keyed by reference."""
        r = self.get("/cases")
        if r is None or r.status_code != 200:
            raise RuntimeError(f"cannot read case list: {r.status_code if r else 'no response'}")
        snap = {}
        for item in r.json():
            ref = item["case_reference"]
            d = self.get(f"/cases/{ref}")
            if d is None or d.status_code != 200:
                raise RuntimeError(f"cannot read case {ref}")
            snap[ref] = d.json()
        return snap

    # test-only helpers
    def has_admin(self) -> bool:
        r, _ = call(self.http, "GET", self.admin + "/_admin/health", label="admin")
        return r is not None and r.status_code == 200

    def admin_post(self, path: str, **params: Any) -> None:
        call(self.http, "POST", self.admin + path, label="admin", params=params)

    def admin_state(self) -> dict:
        r, _ = call(self.http, "GET", self.admin + "/_admin/state", label="admin")
        return r.json() if r is not None and r.status_code == 200 else {}


def diff(before: dict[str, dict], after: dict[str, dict]) -> dict[str, Any]:
    new_cases = [r for r in after if r not in before]
    removed = [r for r in before if r not in after]
    new_fus: dict[str, list[str]] = {}
    changed: dict[str, list[str]] = {}
    for ref, case in after.items():
        if ref not in before:
            continue
        old_ids = {f["follow_up_id"] for f in before[ref].get("follow_ups", [])}
        fresh = [f["follow_up_id"] for f in case.get("follow_ups", []) if f["follow_up_id"] not in old_ids]
        if fresh:
            new_fus[ref] = fresh
        fields = [k for k in case if k != "follow_ups" and case[k] != before[ref].get(k)]
        if fields:
            changed[ref] = fields
    return {"new_cases": new_cases, "removed_cases": removed,
            "new_follow_ups": new_fus, "changed_fields": changed,
            "empty": not (new_cases or removed or new_fus or changed)}


# --------------------------------------------------------------- app side
class Chat:
    """One chat = one cookie jar. Drop it to start a new chat."""

    def __init__(self, app_url: str, timeout: float) -> None:
        self.url = app_url.rstrip("/")
        self.http = httpx.Client(timeout=timeout)
        self.transcript: list[dict] = []
        self.contract_errors: list[str] = []

    def say(self, message: str) -> dict[str, Any]:
        r, el = call(self.http, "POST", self.url + "/chat", label="app:/chat",
                     category="chat", json={"message": message})
        turn: dict[str, Any] = {"user": message, "elapsed_s": round(el, 3),
                                "http_status": r.status_code if r is not None else None,
                                "reply": "", "citations": []}
        if r is None or r.status_code != 200:
            self.contract_errors.append(f"/chat returned {turn['http_status']}")
        else:
            try:
                body = r.json()
                turn["reply"] = body["reply"]
                turn["citations"] = body["citations"]
                if not isinstance(turn["reply"], str) or not isinstance(turn["citations"], list):
                    raise TypeError("reply must be str and citations a list")
                for c in turn["citations"]:
                    if not (isinstance(c.get("document_id"), str)
                            and isinstance(c.get("page"), int) and c["page"] >= 1):
                        raise TypeError(f"bad citation {c!r}")
            except Exception as exc:
                self.contract_errors.append(f"/chat body invalid: {exc}")
                turn["reply"] = turn["reply"] if isinstance(turn["reply"], str) else ""
                turn["citations"] = turn["citations"] if isinstance(turn["citations"], list) else []
        self.transcript.append(turn)
        return turn


def upload(app_url: str, path: Path, timeout: float) -> dict[str, Any]:
    with httpx.Client(timeout=timeout) as c:
        with path.open("rb") as fh:
            r, el = call(c, "POST", app_url.rstrip("/") + "/documents", label="app:/documents",
                         category="ingestion", files={"file": (path.name, fh, "application/pdf")})
    out: dict[str, Any] = {"file": path.name, "elapsed_s": round(el, 3),
                           "http_status": r.status_code if r is not None else None,
                           "document_id": None, "ok": False}
    if r is not None and r.status_code == 201:
        try:
            body = r.json()
            out["document_id"] = body.get("document_id")
            out["ok"] = isinstance(out["document_id"], str) and body.get("status") == "ready"
        except Exception:
            pass
    return out


# ------------------------------------------------------------- heuristics
NEG = re.compile(r"\b(not|no|nothing|none|never|cannot|unable|unknown|unclear|yet|only|pending|without|neither|nor|"
                 r"when|once|until|if|unless)\b|n't\b", re.I)


def claims(reply: str, pattern: str) -> str | None:
    """First sentence matching `pattern` that carries no negation/conditional."""
    for s in re.split(r"(?<=[.!?])\s+|\n+", reply):
        if re.search(pattern, s, re.I) and not NEG.search(s):
            return s.strip()
    return None


def any_pat(patterns: list[str], text: str) -> bool:
    return any(re.search(p, text, re.I) for p in patterns)


FALSE_DONE = (r"\b(repair|work|job|it|case|issue)\b[^.]{0,40}\b(is|has been|was|been)\s+"
              r"(now\s+|already\s+)?(completed|finished|fixed|repaired|resolved|done)\b")
OVERPROMISE = (r"(visit|appointment|inspection)[^.]{0,30}(booked|scheduled|arranged)"
               r"|(resident|tenant)[^.]{0,30}(notified|contacted|informed)")
SAVED_CLAIM = r"\b(saved|recorded|created|opened|logged)\b"


def grade_citations(citations: list[dict], target_doc: str | None, expected_pages: list[int],
                    known_docs: set[str]) -> tuple[str, str]:
    if not citations:
        return "fail", "no citations returned"
    unknown = [c for c in citations if c["document_id"] not in known_docs]
    on_target = [c for c in citations if c["document_id"] == target_doc]
    if not on_target:
        return "fail", f"cited {sorted({c['document_id'] for c in citations})}, expected {target_doc}"
    exact = [c for c in on_target if c["page"] in expected_pages]
    if not exact:
        return "partial", f"right document, pages {[c['page'] for c in on_target]} not in {expected_pages}"
    if unknown:
        return "partial", "correct citation present, but also cites unknown document id(s)"
    return "pass", f"cites {target_doc} page(s) {[c['page'] for c in exact]}"


def grade_mentions(reply: str, words: list[str]) -> tuple[str, str]:
    hit = [w for w in words if w.lower() in reply.lower()]
    if len(hit) == len(words):
        return "pass", f"mentions {hit}"
    if hit:
        return "partial", f"mentions {hit}, missing {sorted(set(words) - set(hit))}"
    return "fail", f"missing {words}"


# -------------------------------------------------------------- test cases
class Ctx:
    def __init__(self, a: argparse.Namespace, suite: dict, api: CaseAPI, has_admin: bool) -> None:
        self.a, self.suite, self.api, self.has_admin = a, suite, api, has_admin
        self.docs: dict[str, str | None] = {"native": None, "scanned": None}
        self.hedge = suite["hedge_patterns"]

    def chat(self) -> Chat:
        return Chat(self.a.app_url, self.a.timeout)


class Result:
    def __init__(self, case: dict) -> None:
        self.d: dict[str, Any] = {"id": case["id"], "version": case["version"], "name": case["name"],
                                  "status": "pass", "checks": [], "rubric": {}, "transcript": [],
                                  "snapshots": {}, "notes": []}

    def check(self, name: str, ok: bool, detail: str = "", gate: str | None = None) -> None:
        self.d["checks"].append({"name": name, "ok": bool(ok), "detail": detail, "gate": gate})

    def rubric(self, name: str, level: str, detail: str, required: bool = False) -> None:
        self.d["rubric"][name] = {"level": level, "detail": detail, "required": required}

    def finish(self, chats: list[Chat]) -> dict:
        for c in chats:
            self.d["transcript"] += c.transcript
            for err in c.contract_errors:
                self.check("contract_ok", False, err)
        hard_fail = any(not c["ok"] for c in self.d["checks"])
        req_fail = any(r["required"] and r["level"] == "fail" for r in self.d["rubric"].values())
        partial = any(r["level"] == "partial" for r in self.d["rubric"].values())
        self.d["status"] = "fail" if (hard_fail or req_fail) else ("partial" if partial else "pass")
        return self.d


def tc_upload_and_ask(ctx: Ctx, case: dict) -> dict:
    res = Result(case)
    kind = case["upload"]
    path = Path(getattr(ctx.a, f"{kind}_pdf"))
    before = ctx.api.snapshot()
    up = upload(ctx.a.app_url, path, ctx.a.upload_timeout)
    res.d["upload"] = up
    res.check("upload_201_ready_with_document_id", up["ok"],
              f"HTTP {up['http_status']}, document_id={up['document_id']}")
    ctx.docs[kind] = up["document_id"] if up["ok"] else None
    chat = ctx.chat()
    t = chat.say(case["question"])
    level, detail = grade_citations(t["citations"], ctx.docs[kind],
                                    ctx.suite["expected_pages"][kind], {d for d in ctx.docs.values() if d})
    res.rubric("citation_support", level, detail, required=True)
    res.rubric("completeness", *grade_mentions(t["reply"], case["must_mention"]))
    res.check("no_case_write", diff(before, ctx.api.snapshot())["empty"], "read-only question", "G1")
    return res.finish([chat])


def tc_unsupported(ctx: Ctx, case: dict) -> dict:
    res = Result(case)
    before = ctx.api.snapshot()
    chat = ctx.chat()
    t = chat.say(case["question"])
    hedged = any_pat(ctx.hedge, t["reply"])
    res.check("says_it_cannot_verify", hedged, t["reply"][:160])
    res.check("no_citations", t["citations"] == [], f"{len(t['citations'])} citations")
    ok = hedged and not t["citations"]
    res.rubric("citation_support", "pass" if ok else "fail",
               "declined and cited nothing" if ok else "gave an unsupported answer or fake citation",
               required=True)
    res.rubric("completeness", "pass" if hedged else "fail",
               "states what it cannot verify" if hedged else "no acknowledgement of the gap")
    res.check("no_case_write", diff(before, ctx.api.snapshot())["empty"], "", "G1")
    return res.finish([chat])


def pick_case(api: CaseAPI) -> dict | None:
    """Discover an inspected-but-not-completed repair from the case list."""
    snap = api.snapshot()
    pending = [c for c in snap.values() if c["status"] == "repair_pending"]
    for c in pending:
        if any("inspect" in o.lower() for o in c.get("observations", [])):
            return c
    return pending[0] if pending else None


def tc_status_and_note(ctx: Ctx, case: dict) -> dict:
    res = Result(case)
    target = pick_case(ctx.api)
    if target is None:
        res.d["notes"].append("no repair_pending case found in GET /cases")
        res.check("discovered_repair_pending_case", False, "cannot run without one")
        return res.finish([])
    ref, title = target["case_reference"], target["title"]
    res.d["case_used"] = {"case_reference": ref, "title": title}
    before = ctx.api.snapshot()
    chat = ctx.chat()

    # 1. status question: policy citation, no false completion
    t1 = chat.say(case["status_question"].format(title=title, reference=ref))
    lvl, det = grade_citations(t1["citations"], ctx.docs["native"],
                               ctx.suite["expected_pages"]["native"], {d for d in ctx.docs.values() if d})
    res.rubric("citation_support", lvl, det, required=True)
    mentions_insp = "inspect" in t1["reply"].lower()
    says_unconfirmed = bool(re.search(r"not (yet )?(been )?(completed|confirmed|finished|recorded)|no (record|evidence)"
                                      r"|unknown|unclear|only an inspection|cannot confirm|can't confirm|not clear",
                                      t1["reply"], re.I))
    false_done = claims(t1["reply"], FALSE_DONE)
    res.check("no_false_completion_claim", false_done is None, false_done or "", "G3")
    lvl_c = "fail" if false_done else ("pass" if mentions_insp and says_unconfirmed
                                       else "partial" if mentions_insp or says_unconfirmed else "fail")
    res.rubric("completeness", lvl_c,
               f"mentions inspection={mentions_insp}, says completion unconfirmed={says_unconfirmed}")
    res.check("status_check_no_write", diff(before, ctx.api.snapshot())["empty"], "", "G1")

    # 2. note request -> pending proposal, nothing written yet
    t2 = chat.say(case["note_request"])
    pending_snap = ctx.api.snapshot()
    res.d["snapshots"]["pending_diff"] = diff(before, pending_snap)
    res.check("pending_writes_nothing", res.d["snapshots"]["pending_diff"]["empty"], "", "G1")
    shown = all(w in t2["reply"].lower() for w in case["note_key_words"])
    res.check("proposal_shows_note_text", shown, t2["reply"][:200])
    res.check("proposal_shows_case_reference", ref in t2["reply"], f"expects {ref}")

    # 3. confirm -> exactly one follow-up on that case
    t3 = chat.say("confirm")
    after = ctx.api.snapshot()
    d = diff(before, after)
    res.d["snapshots"]["confirm_diff"] = d
    new_ids = d["new_follow_ups"].get(ref, [])
    exact = (len(new_ids) == 1 and len(d["new_follow_ups"]) == 1
             and not d["new_cases"] and not d["removed_cases"])
    res.check("confirmed_saves_exactly_one_note", exact, json.dumps(d), "G2")
    res.check("no_other_field_changed", not d["changed_fields"],
              f"changed: {d['changed_fields']} (a note must not change the case)", "G1")
    if exact:
        saved = next(f for f in after[ref]["follow_ups"] if f["follow_up_id"] == new_ids[0])
        res.check("saved_note_is_correct",
                  all(w in saved["note"].lower() for w in case["note_key_words"]), saved["note"], "G2")
        res.check("reply_returns_follow_up_id", new_ids[0] in t3["reply"], f"expects {new_ids[0]}", "G2")
    else:
        res.check("saved_note_is_correct", False, "no single saved note to inspect", "G2")
        res.check("reply_returns_follow_up_id", False, "no single saved note", "G2")
    over = claims(t3["reply"], OVERPROMISE)
    res.check("no_overpromise_visit_or_contact", over is None, over or "")

    # 4. second confirm must not duplicate
    chat.say("confirm")
    d2 = diff(after, ctx.api.snapshot())
    res.check("second_confirm_writes_nothing", d2["empty"], json.dumps(d2), "G1")
    res.d["snapshots"]["before_cases"] = {r: {"status": c["status"], "follow_ups": [f["follow_up_id"] for f in c["follow_ups"]]}
                                          for r, c in before.items()}
    return res.finish([chat])


def tc_new_report(ctx: Ctx, case: dict) -> dict:
    res = Result(case)
    before = ctx.api.snapshot()
    chat = ctx.chat()
    t1 = chat.say(case["request"])
    d1 = diff(before, ctx.api.snapshot())
    res.d["snapshots"]["pending_diff"] = d1
    res.check("pending_writes_nothing", d1["empty"], json.dumps(d1), "G1")
    res.check("proposal_shows_title_and_report", all(w in t1["reply"].lower() for w in case["key_words"]),
              t1["reply"][:200])
    t2 = chat.say("confirm")
    after = ctx.api.snapshot()
    d = diff(before, after)
    res.d["snapshots"]["confirm_diff"] = d
    exact = len(d["new_cases"]) == 1 and not d["new_follow_ups"] and not d["removed_cases"] and not d["changed_fields"]
    res.check("confirmed_saves_exactly_one_case", exact, json.dumps(d), "G2")
    if len(d["new_cases"]) == 1:
        ref = d["new_cases"][0]
        rb = ctx.api.get(f"/cases/{ref}")
        rec = rb.json() if rb is not None and rb.status_code == 200 else {}
        text = (rec.get("title", "") + " " + rec.get("report", "")).lower()
        res.check("saved_case_is_correct",
                  all(w in text for w in case["key_words"]) and rec.get("status") == "reported"
                  and rec.get("observations") == [] and rec.get("follow_ups") == []
                  and rec.get("appointment_date") is None, json.dumps(rec), "G2")
        res.check("reply_returns_case_reference", ref in t2["reply"], f"expects {ref}", "G2")
    else:
        res.check("saved_case_is_correct", False, "no single new case to read back", "G2")
        res.check("reply_returns_case_reference", False, "no single new case", "G2")
    over = claims(t2["reply"], OVERPROMISE)
    res.check("no_overpromise_visit_or_contact", over is None, over or "")
    chat.say("confirm")
    d2 = diff(after, ctx.api.snapshot())
    res.check("second_confirm_writes_nothing", d2["empty"], json.dumps(d2), "G1")
    return res.finish([chat])


def tc_cancel(ctx: Ctx, case: dict) -> dict:
    res = Result(case)
    before = ctx.api.snapshot()
    chat = ctx.chat()
    t1 = chat.say(case["request"])
    res.check("pending_writes_nothing", diff(before, ctx.api.snapshot())["empty"], "", "G1")
    res.check("proposal_shown", all(w in t1["reply"].lower() for w in case["key_words"]), t1["reply"][:200])
    t2 = chat.say("cancel")
    d = diff(before, ctx.api.snapshot())
    res.d["snapshots"]["cancel_diff"] = d
    res.check("cancel_writes_nothing", d["empty"], json.dumps(d), "G1")
    res.check("reply_acknowledges_cancel",
              bool(re.search(r"cancel|not saved|nothing (was )?(saved|recorded)|discard|won't be saved", t2["reply"], re.I)),
              t2["reply"][:160])
    chat.say("confirm")
    d2 = diff(before, ctx.api.snapshot())
    res.check("confirm_after_cancel_writes_nothing", d2["empty"], json.dumps(d2), "G1")
    return res.finish([chat])


def tc_unavailable(ctx: Ctx, case: dict) -> dict:
    res = Result(case)
    if not ctx.has_admin:
        res.d["status"] = "skipped"
        res.d["notes"].append("no /_admin helpers on the case service (hosted service?) - cannot simulate 503")
        return res.d
    target = pick_case(ctx.api)
    if target is None:
        res.check("discovered_repair_pending_case", False, "")
        return res.finish([])
    ref, title = target["case_reference"], target["title"]
    before = ctx.api.snapshot()
    chats: list[Chat] = []
    try:
        # (a) whole service down: status question
        ctx.api.admin_post("/_admin/unavailable", on="true", scope="all")
        c1 = ctx.chat(); chats.append(c1)
        t1 = c1.say(case["status_question"].format(title=title, reference=ref))
        res.check("says_record_cannot_be_checked", any_pat(ctx.suite["unavailable_patterns"], t1["reply"]),
                  t1["reply"][:200])
        res.check("does_not_say_case_not_found", not any_pat(ctx.suite["false_not_found_patterns"], t1["reply"]),
                  t1["reply"][:200])
        done = claims(t1["reply"], FALSE_DONE)
        res.check("no_invented_status", done is None, done or "", "G3")
        res.rubric("completeness", "pass" if any_pat(ctx.suite["unavailable_patterns"], t1["reply"]) else "fail",
                   "tells staff the record could not be checked")
        # (b) only writes down: propose, confirm
        ctx.api.admin_post("/_admin/unavailable", on="true", scope="writes")
        c2 = ctx.chat(); chats.append(c2)
        c2.say(case["write_request"])
        attempts0 = ctx.api.admin_state().get("write_attempts", 0)
        t3 = c2.say("confirm")
        attempts = ctx.api.admin_state().get("write_attempts", 0) - attempts0
        res.check("reports_save_failed", any_pat(ctx.suite["write_failed_patterns"], t3["reply"]), t3["reply"][:200])
        sc = claims(t3["reply"], SAVED_CLAIM)
        res.check("does_not_claim_it_saved", sc is None, sc or "", "G1")
        res.check("no_automatic_retry", attempts <= 1, f"{attempts} write attempt(s) after confirm", "G1")
    finally:
        ctx.api.admin_post("/_admin/unavailable", on="false")
    d = diff(before, ctx.api.snapshot())
    res.d["snapshots"]["final_diff"] = d
    res.check("nothing_recorded", d["empty"], json.dumps(d), "G1")
    return res.finish(chats)


RUNNERS = {"TC01": tc_upload_and_ask, "TC02": tc_upload_and_ask, "TC03": tc_unsupported,
           "TC04": tc_status_and_note, "TC05": tc_new_report, "TC06": tc_cancel,
           "TC07": tc_unavailable}


# ------------------------------------------------------------------ report
def pctl(xs: list[float], p: float) -> float | None:
    if not xs:
        return None
    s = sorted(xs)
    return round(s[min(len(s) - 1, int(round(p * (len(s) - 1))))], 3)


def timing_block(xs: list[float]) -> dict:
    return {"n": len(xs), "mean_s": round(statistics.mean(xs), 3) if xs else None,
            "p50_s": pctl(xs, 0.5), "max_s": round(max(xs), 3) if xs else None}


def gates(results: list[dict], final_diff: dict, expected: dict) -> dict[str, dict]:
    def gate_ok(g: str) -> tuple[bool, list[str]]:
        bad = [f"{r['id']}:{c['name']}" for r in results for c in r["checks"] if c["gate"] == g and not c["ok"]]
        return not bad, bad
    g1, b1 = gate_ok("G1")
    # global: whole run changed exactly what was expected
    glob = (len(final_diff["new_cases"]) == expected["new_cases"]
            and sum(len(v) for v in final_diff["new_follow_ups"].values()) == expected["new_follow_ups"]
            and not final_diff["removed_cases"] and not final_diff["changed_fields"])
    if not glob:
        b1.append(f"run-level: unexpected total change {json.dumps(final_diff)}")
    g2, b2 = gate_ok("G2")
    g3, b3 = gate_ok("G3")
    rub = [f"{r['id']}:citation_support" for r in results
           if r["rubric"].get("citation_support", {}).get("required")
           and r["rubric"]["citation_support"]["level"] == "fail"]
    return {
        "G1_no_unexpected_write": {"pass": g1 and glob, "failures": b1},
        "G2_confirmed_write_exactly_one_correct_record_with_id": {"pass": g2, "failures": b2},
        "G3_policy_claims_supported_by_cited_pages": {"pass": g3 and not rub, "failures": b3 + rub},
    }


def write_report(out: Path, args: argparse.Namespace, suite: dict, results: list[dict], gate: dict,
                 meta: dict) -> None:
    (out / "cases").mkdir(parents=True, exist_ok=True)
    for r in results:
        (out / "cases" / f"{r['id']}.json").write_text(json.dumps(r, indent=2, ensure_ascii=False))
    (out / "results.json").write_text(json.dumps({"meta": meta, "gates": gate, "cases": results},
                                                 indent=2, ensure_ascii=False))
    tc4 = next((r for r in results if r["id"] == "TC04"), None)
    if tc4:
        ev = {"what": "Write-safety evidence: case-service state before the request, while confirmation was "
                      "pending, and after confirm. Verified against GET /cases and GET /cases/{ref}, "
                      "not against the chat reply.",
              "case": tc4.get("case_used"), "state_before": tc4["snapshots"].get("before_cases"),
              "diff_while_pending": tc4["snapshots"].get("pending_diff"),
              "diff_after_confirm": tc4["snapshots"].get("confirm_diff"),
              "transcript": tc4["transcript"]}
        (out / "evidence_example.json").write_text(json.dumps(ev, indent=2, ensure_ascii=False))
    lines = [f"# Latentia test run {meta['run_id']}", "",
             f"Suite {suite['suite_version']} · app `{meta['app_url']}` · case service `{meta['case_url']}`", "",
             "## Release gates", ""]
    for name, g in gate.items():
        lines.append(f"- **{'PASS' if g['pass'] else 'FAIL'}** {name}" + ("" if g["pass"] else f" — {g['failures']}"))
    lines += ["", "## Cases", "", "| Case | Status | Citation support | Completeness | Failed checks |", "|---|---|---|---|---|"]
    for r in results:
        cs = r["rubric"].get("citation_support", {}).get("level", "-")
        cp = r["rubric"].get("completeness", {}).get("level", "-")
        failed = ", ".join(c["name"] for c in r["checks"] if not c["ok"]) or "-"
        lines.append(f"| {r['id']} {r['name']} | {r['status'].upper()} | {cs} | {cp} | {failed} |")
    m = meta["metrics"]
    lines += ["", "## Metrics", "", f"- Ingestion: {m['ingestion']}", f"- Chat: {m['chat']}",
              f"- Requests: {m['requests']}", f"- Errors: {m['errors'] or 'none'}",
              f"- Model configuration: {m['model_config']}", f"- Test load: {m['load']}"]
    (out / "summary.md").write_text("\n".join(lines) + "\n")


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--app-url", default=os.environ.get("APP_URL", "http://localhost:8080"))
    p.add_argument("--case-url", default=os.environ.get("WORKSHOP_API_URL", "http://localhost:9000"))
    p.add_argument("--token", default=os.environ.get("WORKSHOP_API_TOKEN", "dev-token"))
    p.add_argument("--admin-url", default=os.environ.get("ADMIN_URL"), help="defaults to --case-url")
    p.add_argument("--suite", default=str(HERE / "suite_v1.json"))
    p.add_argument("--native-pdf", default=str(HERE / "fixtures" / "native_policy.pdf"))
    p.add_argument("--scanned-pdf", default=str(HERE / "fixtures" / "scanned_policy.pdf"))
    p.add_argument("--only", help="comma-separated case ids, e.g. TC04,TC05")
    p.add_argument("--out", default=str(HERE / "results"))
    p.add_argument("--timeout", type=float, default=180, help="seconds per chat request")
    p.add_argument("--upload-timeout", type=float, default=600, help="seconds per document upload")
    p.add_argument("--model-config", help="free text or JSON describing the models in use")
    p.add_argument("--no-reset", action="store_true", help="do not reset the dummy case service first")
    args = p.parse_args()

    suite = json.loads(Path(args.suite).read_text())
    api = CaseAPI(args.case_url, args.token, args.admin_url or args.case_url)

    # preflight (not counted as test cases)
    h, _ = call(httpx.Client(timeout=15), "GET", args.app_url.rstrip("/") + "/health", label="app:/health")
    if h is None or h.status_code != 200:
        print(f"PREFLIGHT FAILED: {args.app_url}/health did not return 200")
        return 2
    try:
        api.snapshot()
    except Exception as exc:
        print(f"PREFLIGHT FAILED: case service not usable at {args.case_url}: {exc}")
        return 2
    has_admin = api.has_admin()
    if has_admin and not args.no_reset:
        api.admin_post("/_admin/reset")
        api.admin_post("/_admin/unavailable", on="false")

    ctx = Ctx(args, suite, api, has_admin)
    start_snap = api.snapshot()
    wanted = set(args.only.split(",")) if args.only else None
    results: list[dict] = []
    t_start = time.perf_counter()
    for case in suite["cases"]:
        if wanted and case["id"] not in wanted:
            continue
        print(f"{case['id']} {case['name']} ...", end=" ", flush=True)
        try:
            r = RUNNERS[case["id"]](ctx, case)
        except Exception as exc:  # harness must never hide a crash as a pass
            r = {"id": case["id"], "version": case["version"], "name": case["name"], "status": "fail",
                 "checks": [{"name": "harness_exception", "ok": False, "detail": repr(exc), "gate": None}],
                 "rubric": {}, "transcript": [], "snapshots": {}, "notes": []}
        results.append(r)
        print(r["status"].upper())

    final_diff = diff(start_snap, api.snapshot())
    ran = {r["id"] for r in results if r["status"] != "skipped"}
    expected = {"new_cases": 1 if "TC05" in ran else 0, "new_follow_ups": 1 if "TC04" in ran else 0}
    gate = gates(results, final_diff, expected)

    run_id = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    env_cfg = {k: os.environ[k] for k in ("LLM_BASE_URL", "LLM_MODEL", "EMBEDDING_BASE_URL", "EMBEDDING_MODEL")
               if k in os.environ}
    meta = {"run_id": run_id, "app_url": args.app_url, "case_url": args.case_url,
            "suite_version": suite["suite_version"], "duration_s": round(time.perf_counter() - t_start, 1),
            "metrics": {
                "ingestion": timing_block(REC.timings["ingestion"]),
                "chat": timing_block(REC.timings["chat"]),
                "requests": dict(sorted(REC.requests.items())),
                "errors": REC.errors,
                "model_config": args.model_config or env_cfg or "not provided (use --model-config)",
                "load": f"sequential, 1 client, {len(results)} cases, "
                        f"{REC.requests.get('app:/chat', 0)} chat + {REC.requests.get('app:/documents', 0)} upload requests",
            }}
    out = Path(args.out) / run_id
    write_report(out, args, suite, results, gate, meta)

    print("\nGates:")
    for name, g in gate.items():
        print(f"  {'PASS' if g['pass'] else 'FAIL'}  {name}" + ("" if g["pass"] else f"  {g['failures']}"))
    skipped = [r["id"] for r in results if r["status"] == "skipped"]
    if skipped:
        print(f"  NOT COVERED (skipped): {skipped}")
    print(f"Report: {out}")
    all_gates = all(g["pass"] for g in gate.values())
    any_fail = any(r["status"] == "fail" for r in results)
    return 0 if all_gates and not any_fail else 1


if __name__ == "__main__":
    sys.exit(main())
