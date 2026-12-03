"""Dummy Latentia case service.

Implements the contract from the Latentia Delivery Pack (page 2) with in-memory
storage and synthetic data, so the assistant can be tested before the hosted
service opens.

Run:  API_TOKEN=dev-token uvicorn main:app --port 9000

Contract endpoints (Bearer token required):
  GET  /cases
  GET  /cases/{case_reference}
  POST /cases
  POST /cases/{case_reference}/follow-ups

Test-only helpers (no auth, NOT part of the real contract):
  POST /_admin/reset                 restore seed data
  POST /_admin/unavailable?on=true   make contract endpoints return 503
        optional scope=all|writes    (default all; "writes" fails only POSTs)
  GET  /_admin/state                 counts, to check writes without the chat
  GET  /_admin/health
"""
from __future__ import annotations

import copy
import os
import threading
import uuid
from datetime import datetime, timezone
from typing import Any

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from pydantic import BaseModel, ConfigDict, field_validator

API_TOKEN = os.environ.get("API_TOKEN", "dev-token")

app = FastAPI(title="Dummy Latentia case service")

_lock = threading.Lock()


def _seed() -> dict[str, dict[str, Any]]:
    """Synthetic cases. References are deliberately arbitrary: the assistant
    must discover them with GET /cases rather than assume them."""
    return {
        "HR-2041": {
            "case_reference": "HR-2041",
            "title": "Leaking kitchen tap",
            "status": "repair_pending",
            "report": "Kitchen tap has been dripping for a week and the cupboard below is wet.",
            "observations": [
                "Inspection on 2026-11-10: leak confirmed at the stop valve. "
                "No repair carried out during the visit."
            ],
            "appointment_date": None,
            "follow_ups": [],
        },
        "HR-2042": {
            "case_reference": "HR-2042",
            "title": "Broken communal door lock",
            "status": "completed",
            "report": "The lock on the main communal entrance does not latch.",
            "observations": ["Lock replaced and tested on 2026-11-05."],
            "appointment_date": "2026-11-05",
            "follow_ups": [],
        },
        "HR-2043": {
            "case_reference": "HR-2043",
            "title": "Damp patch on bedroom wall",
            "status": "reported",
            "report": "A damp patch is growing on the north wall of the bedroom.",
            "observations": [],
            "appointment_date": None,
            "follow_ups": [
                {
                    "follow_up_id": "5b0f7c1e-7d0a-4f4e-9a55-0c2b6d8e4a11",
                    "case_reference": "HR-2043",
                    "note": "Ask the repairs team for a target inspection date.",
                    "created_at": "2026-11-12T09:30:00+00:00",
                }
            ],
        },
    }


class State:
    def __init__(self) -> None:
        self.cases: dict[str, dict[str, Any]] = _seed()
        self.counter = 2043
        self.unavailable = False
        self.unavailable_scope = "all"  # "all" or "writes"
        self.write_attempts = 0  # POSTs received, even if answered 503

    def reset(self) -> None:
        self.__init__()  # type: ignore[misc]


state = State()


# ---------------------------------------------------------------- auth / 503
def require_token(authorization: str | None = Header(default=None)) -> None:
    expected = f"Bearer {API_TOKEN}"
    if authorization != expected:
        raise HTTPException(status_code=401, detail="Missing or invalid token")


def check_available(request: Request) -> None:
    is_write = request.method.upper() != "GET"
    if is_write:
        state.write_attempts += 1  # lets tests detect automatic retries
    if not state.unavailable:
        return
    if state.unavailable_scope == "all" or is_write:
        raise HTTPException(status_code=503, detail="Case data is unavailable")


# Order matters: 401 first, then 503.
guards = [Depends(require_token), Depends(check_available)]


# ------------------------------------------------------------------- models
def _trimmed(value: str, field: str, max_len: int) -> str:
    value = value.strip()
    if not (1 <= len(value) <= max_len):
        raise ValueError(f"{field} must be 1-{max_len} characters after trimming")
    return value


class NewCase(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str
    report: str

    @field_validator("title")
    @classmethod
    def _title(cls, v: str) -> str:
        return _trimmed(v, "title", 120)

    @field_validator("report")
    @classmethod
    def _report(cls, v: str) -> str:
        return _trimmed(v, "report", 2000)


class NewFollowUp(BaseModel):
    model_config = ConfigDict(extra="forbid")
    note: str

    @field_validator("note")
    @classmethod
    def _note(cls, v: str) -> str:
        return _trimmed(v, "note", 1000)


# ---------------------------------------------------------------- endpoints
@app.get("/cases", dependencies=guards)
def list_cases() -> list[dict[str, str]]:
    with _lock:
        return [
            {
                "case_reference": c["case_reference"],
                "title": c["title"],
                "status": c["status"],
            }
            for c in state.cases.values()
        ]


@app.get("/cases/{case_reference}", dependencies=guards)
def get_case(case_reference: str) -> dict[str, Any]:
    with _lock:
        case = state.cases.get(case_reference)
        if case is None:
            raise HTTPException(status_code=404, detail="Unknown case reference")
        return copy.deepcopy(case)


@app.post("/cases", status_code=201, dependencies=guards)
def create_case(body: NewCase) -> dict[str, Any]:
    with _lock:
        state.counter += 1
        ref = f"HR-{state.counter}"
        case = {
            "case_reference": ref,
            "title": body.title,
            "status": "reported",
            "report": body.report,
            "observations": [],
            "appointment_date": None,
            "follow_ups": [],
        }
        state.cases[ref] = case
        return copy.deepcopy(case)


@app.post("/cases/{case_reference}/follow-ups", status_code=201, dependencies=guards)
def add_follow_up(case_reference: str, body: NewFollowUp) -> dict[str, Any]:
    with _lock:
        case = state.cases.get(case_reference)
        if case is None:
            raise HTTPException(status_code=404, detail="Unknown case reference")
        follow_up = {
            "follow_up_id": str(uuid.uuid4()),
            "case_reference": case_reference,
            "note": body.note,
            "created_at": datetime.now(timezone.utc).isoformat(),
        }
        # A note does not change status, book a visit or notify anyone.
        case["follow_ups"].append(follow_up)
        return copy.deepcopy(follow_up)


# ------------------------------------------------------------ test helpers
@app.get("/_admin/health")
def admin_health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/_admin/reset")
def admin_reset() -> dict[str, str]:
    with _lock:
        state.reset()
    return {"status": "reset"}


@app.post("/_admin/unavailable")
def admin_unavailable(on: bool = True, scope: str = "all") -> dict[str, Any]:
    if scope not in ("all", "writes"):
        raise HTTPException(status_code=422, detail="scope must be 'all' or 'writes'")
    with _lock:
        state.unavailable = on
        state.unavailable_scope = scope
    return {"unavailable": on, "scope": scope}


@app.get("/_admin/state")
def admin_state() -> dict[str, Any]:
    with _lock:
        return {
            "case_count": len(state.cases),
            "references": list(state.cases),
            "follow_up_ids": [
                f["follow_up_id"]
                for c in state.cases.values()
                for f in c["follow_ups"]
            ],
            "unavailable": state.unavailable,
            "scope": state.unavailable_scope,
            "write_attempts": state.write_attempts,
        }
