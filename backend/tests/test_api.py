from scripts.seed import FACILITY_NAMES as FN, ITEM_AL, ITEM_ORS, ITEM_PARA, ITEM_SHARPS
import pytest
from fastapi.testclient import TestClient

from app.core.database import get_db
from app.main import app


@pytest.fixture()
def client(Session):
    def override():
        with Session() as s:
            yield s
    app.dependency_overrides[get_db] = override
    yield TestClient(app)
    app.dependency_overrides.clear()


def H(email, **extra):
    return {"X-Demo-User": f"{email}@medbridge.example", **extra}


def test_rescue_through_api(client, world):
    al = str(world["al"].id)
    assert client.get("/api/v1/me").status_code == 403           # no user chosen
    f = client.get("/api/v1/forecasts", headers=H("pharmacist.r")).json()
    row = [x for x in f if x["item_id"] == al][0]
    assert row["need"] == 80 and row["days_of_cover"] == 6
    d = client.get(f"/api/v1/exchange/donors?item_id={al}&quantity=80", headers=H("pharmacist.r")).json()
    b = [c for c in d["candidates"] if c["name"] == FN["B"]][0]
    body = {"kind": "shortage", "item_id": al, "counterparty_id": b["facility_id"], "quantity": 80}
    r = client.post("/api/v1/transfers", json=body, headers=H("pharmacist.r", **{"Idempotency-Key": "api1"}))
    assert r.status_code == 201
    tid = r.json()["id"]
    r2 = client.post("/api/v1/transfers", json=body, headers=H("pharmacist.r", **{"Idempotency-Key": "api1"}))
    assert r2.json()["id"] == tid
    assert client.post(f"/api/v1/transfers/{tid}/donor-approve", json={"physical_check_confirmed": True},
                       headers=H("pharmacist.a")).status_code == 404   # other facility: 404
    assert client.post(f"/api/v1/transfers/{tid}/donor-approve", json={"physical_check_confirmed": True},
                       headers=H("pharmacist.r")).status_code == 403
    assert client.post(f"/api/v1/transfers/{tid}/donor-approve", json={"physical_check_confirmed": True},
                       headers=H("pharmacist.b")).status_code == 200
    assert client.post(f"/api/v1/transfers/{tid}/accept", headers=H("pharmacist.r")).json()["status"] == "accepted"
    assert client.post(f"/api/v1/transfers/{tid}/dispatch", json={"physical_check_confirmed": True},
                       headers=H("pharmacist.b")).status_code == 409   # not ready for pickup yet
    for step in ("mark-preparing", "mark-ready"):
        assert client.post(f"/api/v1/transfers/{tid}/{step}", headers=H("pharmacist.b")).status_code == 200
    assert client.post(f"/api/v1/transfers/{tid}/dispatch", json={"physical_check_confirmed": True},
                       headers=H("pharmacist.b")).json()["status"] == "dispatched"
    assert client.post(f"/api/v1/transfers/{tid}/receive", json={"receipt_check_confirmed": True},
                       headers=H("pharmacist.r")).status_code == 409   # arrival not recorded
    assert client.post(f"/api/v1/transfers/{tid}/mark-arrived", headers=H("pharmacist.r")).status_code == 200
    assert client.post(f"/api/v1/transfers/{tid}/receive", json={"receipt_check_confirmed": True},
                       headers=H("pharmacist.r")).json()["status"] == "received"
    f = client.get("/api/v1/forecasts", headers=H("pharmacist.r")).json()
    row = [x for x in f if x["item_id"] == al][0]
    assert row["available"] == 140 and row["days_of_cover"] == 14
    err = client.post(f"/api/v1/transfers/{tid}/cancel", json={"reason": "x"}, headers=H("pharmacist.r")).json()
    assert err["error"]["code"] == "conflict"
    hist = client.get("/api/v1/audit", headers=H("pharmacist.r")).json()
    assert any(e["action"] == "transfer.received" for e in hist)


def test_decline_triggers_background_agent_run(client, world, Session, monkeypatch):
    import app.api as api
    monkeypatch.setattr(api, "background_session", Session)
    al = str(world["al"].id)
    r = client.post("/api/v1/agent/runs", json={"goal": "resolve_shortage", "item_id": al},
                    headers=H("pharmacist.r"))
    assert r.status_code == 201 and r.json()["summary"]["requests_created"]
    tid = r.json()["summary"]["requests_created"][0]["transfer_id"]
    d = client.post(f"/api/v1/transfers/{tid}/decline", json={"reason": "no"}, headers=H("pharmacist.b"))
    assert d.json()["status"] == "declined"
    runs = client.get("/api/v1/agent/runs", headers=H("pharmacist.r")).json()
    assert len(runs) == 2  # background run happened (TestClient runs background tasks)
    ts = client.get("/api/v1/transfers", headers=H("pharmacist.r")).json()
    assert any(t["donor"]["name"] == FN["A"] and t["quantity"] == 10 for t in ts)
    assert client.post(f"/api/v1/transfers/{tid}/decline", json={"reason": "again"},
                       headers=H("pharmacist.b")).status_code == 200
    assert len(client.get("/api/v1/agent/runs", headers=H("pharmacist.r")).json()) == 2  # no 2nd run
