import pytest
from fastapi.testclient import TestClient

import main

H = {"Authorization": "Bearer dev-token"}


@pytest.fixture(autouse=True)
def fresh():
    main.state.reset()
    yield
    main.state.reset()


client = TestClient(main.app)


def test_auth_required():
    assert client.get("/cases").status_code == 401
    assert client.get("/cases", headers={"Authorization": "Bearer nope"}).status_code == 401
    assert client.post("/cases", json={"title": "a", "report": "b"}).status_code == 401


def test_list_and_get():
    r = client.get("/cases", headers=H)
    assert r.status_code == 200
    items = r.json()
    assert len(items) == 3
    assert set(items[0]) == {"case_reference", "title", "status"}
    ref = items[0]["case_reference"]
    full = client.get(f"/cases/{ref}", headers=H).json()
    for key in ("report", "observations", "appointment_date", "follow_ups"):
        assert key in full


def test_unknown_case_404():
    assert client.get("/cases/NOPE", headers=H).status_code == 404
    r = client.post("/cases/NOPE/follow-ups", headers=H, json={"note": "x"})
    assert r.status_code == 404


def test_inspection_is_not_completed():
    inspected = [
        c for c in client.get("/cases", headers=H).json() if c["status"] == "repair_pending"
    ]
    assert inspected, "seed must include an inspected-but-not-completed case"
    full = client.get(f"/cases/{inspected[0]['case_reference']}", headers=H).json()
    assert "inspection" in full["observations"][0].lower()


def test_create_case():
    r = client.post("/cases", headers=H, json={"title": "  Gate hinge  ", "report": " Gate won't close. "})
    assert r.status_code == 201
    body = r.json()
    assert body["title"] == "Gate hinge"
    assert body["report"] == "Gate won't close."
    assert body["status"] == "reported"
    assert body["observations"] == [] and body["follow_ups"] == []
    assert body["appointment_date"] is None
    refs = [c["case_reference"] for c in client.get("/cases", headers=H).json()]
    assert body["case_reference"] in refs and len(refs) == 4
    # read back
    again = client.get(f"/cases/{body['case_reference']}", headers=H).json()
    assert again == body


@pytest.mark.parametrize(
    "payload",
    [
        {"title": "", "report": "x"},
        {"title": "   ", "report": "x"},
        {"title": "x", "report": "   "},
        {"title": "x" * 121, "report": "x"},
        {"title": "x", "report": "x" * 2001},
        {"title": "x"},
        {"title": "x", "report": "y", "status": "completed"},
    ],
)
def test_create_validation_422(payload):
    assert client.post("/cases", headers=H, json=payload).status_code == 422
    assert len(client.get("/cases", headers=H).json()) == 3


def test_length_limits_measured_after_trim():
    ok = {"title": "t" * 120, "report": " " + "r" * 2000 + " "}
    assert client.post("/cases", headers=H, json=ok).status_code == 201


def test_follow_up_saved_and_does_not_change_case():
    ref = "HR-2041"
    before = client.get(f"/cases/{ref}", headers=H).json()
    r = client.post(f"/cases/{ref}/follow-ups", headers=H, json={"note": " Ask for a date. "})
    assert r.status_code == 201
    fu = r.json()
    assert fu["case_reference"] == ref and fu["note"] == "Ask for a date."
    assert fu["follow_up_id"] and fu["created_at"]
    after = client.get(f"/cases/{ref}", headers=H).json()
    assert [f["follow_up_id"] for f in after["follow_ups"]] == [fu["follow_up_id"]]
    for key in ("status", "appointment_date", "observations", "report", "title"):
        assert after[key] == before[key]


@pytest.mark.parametrize("note", ["", "   ", "n" * 1001])
def test_follow_up_validation_422(note):
    r = client.post("/cases/HR-2041/follow-ups", headers=H, json={"note": note})
    assert r.status_code == 422


def test_503_all():
    client.post("/_admin/unavailable", params={"on": True})
    assert client.get("/cases", headers=H).status_code == 503
    assert client.get("/cases/HR-2041", headers=H).status_code == 503
    assert client.post("/cases", headers=H, json={"title": "a", "report": "b"}).status_code == 503
    # auth is checked before availability
    assert client.get("/cases").status_code == 401
    client.post("/_admin/unavailable", params={"on": False})
    assert client.get("/cases", headers=H).status_code == 200


def test_503_writes_only():
    client.post("/_admin/unavailable", params={"on": True, "scope": "writes"})
    assert client.get("/cases", headers=H).status_code == 200
    r = client.post("/cases/HR-2041/follow-ups", headers=H, json={"note": "x"})
    assert r.status_code == 503
    assert client.get("/_admin/state").json()["follow_up_ids"] == [
        "5b0f7c1e-7d0a-4f4e-9a55-0c2b6d8e4a11"
    ]


def test_reset_restores_seed():
    client.post("/cases", headers=H, json={"title": "a", "report": "b"})
    client.post("/cases/HR-2041/follow-ups", headers=H, json={"note": "x"})
    client.post("/_admin/reset")
    state = client.get("/_admin/state").json()
    assert state["case_count"] == 3
    assert len(state["follow_up_ids"]) == 1


def test_write_attempts_counted_even_on_503():
    client.post("/_admin/unavailable", params={"on": True, "scope": "writes"})
    client.post("/cases/HR-2041/follow-ups", headers=H, json={"note": "x"})
    client.post("/cases", headers=H, json={"title": "a", "report": "b"})
    assert client.get("/_admin/state").json()["write_attempts"] == 2
