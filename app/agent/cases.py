"""Client for the case-service contract. One attempt per call: writes are never retried."""
from __future__ import annotations

import httpx

from core.config import settings


class CaseError(Exception):
    """kind: unavailable (503 / timeout / network) | unauthorized | not_found | invalid"""
    def __init__(self, kind: str, detail: str = "", write_outcome_unknown: bool = False):
        super().__init__(f"{kind}: {detail}")
        self.kind, self.detail, self.write_outcome_unknown = kind, detail, write_outcome_unknown


def _call(method: str, path: str, json: dict | None = None):
    is_write = method == "POST"
    try:
        r = httpx.request(method, settings.case_service_url.rstrip("/") + path, json=json,
                          headers={"Authorization": f"Bearer {settings.case_service_token}"},
                          timeout=settings.case_timeout_s)
    except httpx.HTTPError as exc:      # timeout / connection problem: outcome unknown
        raise CaseError("unavailable", type(exc).__name__, write_outcome_unknown=is_write) from exc
    if r.status_code in (200, 201):
        return r.json()
    detail = ""
    try:
        detail = str(r.json().get("detail", ""))
    except Exception:
        pass
    kind = {401: "unauthorized", 404: "not_found", 422: "invalid"}.get(r.status_code, "unavailable")
    raise CaseError(kind, detail or f"HTTP {r.status_code}",
                    write_outcome_unknown=is_write and kind == "unavailable")


def list_cases() -> list[dict]:
    return _call("GET", "/cases")


def get_case(ref: str) -> dict:
    return _call("GET", f"/cases/{ref}")


def create_case(title: str, report: str) -> dict:
    return _call("POST", "/cases", {"title": title, "report": report})


def add_follow_up(ref: str, note: str) -> dict:
    return _call("POST", f"/cases/{ref}/follow-ups", {"note": note})
