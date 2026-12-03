"""Write whose answer is lost (timeout) but which DID happen / did NOT happen.
Run with the dummy service up:  python -m tests.test_lost_response   (exit 0 = all behave)
Expected: exactly one write call each time (never retried), and the reply matches what the records show."""
import os, sys
os.environ.setdefault("DATA_DIR", "/tmp/lost_response_data")
os.environ.setdefault("CASE_SERVICE_URL", "http://localhost:9000")
os.environ.setdefault("CASE_SERVICE_TOKEN", "dev-token")
import httpx
from agent import cases
from agent.agent import Agent
from rag.store import Index

NOTE = "Please add a note to HR-2041: Ask the repairs team for a target date."
CASE = ("A resident is reporting a new repair. Please open a new case. Title: Cracked hallway window. "
        "Report: The hallway window on the second floor is cracked and the glass is loose.")
real_add, real_create = cases.add_follow_up, cases.create_case


def run(msg, patch_name, patched, expect):
    httpx.post(os.environ["CASE_SERVICE_URL"] + "/_admin/reset")
    calls = {"n": 0}
    def wrapper(*a, **k):
        calls["n"] += 1
        return patched(*a, **k)
    setattr(cases, patch_name, wrapper)
    agent = Agent(Index(os.environ["DATA_DIR"]))
    sid, _ = agent.handle(None, msg)
    _, out = agent.handle(sid, "confirm")
    setattr(cases, patch_name, {"add_follow_up": real_add, "create_case": real_create}[patch_name])
    ok = calls["n"] == 1 and expect in out["reply"]
    print(("PASS" if ok else "FAIL"), f"write calls={calls['n']}", "|", out["reply"][:110])
    return ok


def lost(real, exc="ReadTimeout"):
    def f(*a, **k):
        real(*a, **k)                                   # the service DID save it
        raise cases.CaseError("unavailable", exc, True)  # ...but the answer never arrived
    return f


def never(*a, **k):                                      # the service never got it
    raise cases.CaseError("unavailable", "ConnectError", True)


results = [
    run(NOTE, "add_follow_up", lost(real_add), "was saved"),
    run(NOTE, "add_follow_up", never, "NOT saved"),
    run(CASE, "create_case", lost(real_create), "was saved"),
    run(CASE, "create_case", never, "NOT saved"),
]
sys.exit(0 if all(results) else 1)
