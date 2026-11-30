"""HTTP-level and edge-case tests for endpoints and rules not covered elsewhere."""
from datetime import date, timedelta

import pytest
from scripts.seed import FACILITY_NAMES as FN, ITEM_AL, ITEM_ORS, ITEM_PARA, ITEM_SHARPS
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.core import clock
from app.core.database import get_db
from app.main import app
from app.models import (AgentRun, Batch, DispositionRecord, Facility, Item, ProcurementDraft,
                        Transfer, User)
from app.modules.agent import worker
from app.modules.exchange import service as ex

API = "/api/v1"


@pytest.fixture()
def client(Session):
    def override():
        with Session() as s:
            yield s
    app.dependency_overrides[get_db] = override
    yield TestClient(app)
    app.dependency_overrides.clear()


def H(who, **extra):
    return {"X-Demo-User": f"{who}@medbridge.example", **extra}


def batch_id(db, number):
    return str(db.scalar(select(Batch.id).where(Batch.batch_number == number)))


# ------------------------------------------------------------ inventory POST
def test_add_batch_ok_and_listed(client, world):
    body = {"item_id": str(world["al"].id), "batch_number": "NEW-1", "nafdac_reg_no": "SIM-1",
            "expiry_date": str(clock.today() + timedelta(days=200)), "quantity": 30,
            "storage_declaration": "dry"}
    r = client.post(f"{API}/inventory/batches", json=body, headers=H("pharmacist.r"))
    assert r.status_code == 201
    rows = client.get(f"{API}/inventory/batches", headers=H("pharmacist.r")).json()
    assert any(b["batch_number"] == "NEW-1" and b["quantity_on_hand"] == 30 for b in rows)


@pytest.mark.parametrize("patch,code", [({"quantity": -1}, 422), ({"packaging_condition": "weird"}, 422),
                                        ({"item_id": "00000000-0000-0000-0000-000000000000"}, 404)])
def test_add_batch_rejects_bad_input(client, world, patch, code):
    body = {"item_id": str(world["al"].id), "batch_number": "X", "expiry_date": "2030-01-01",
            "quantity": 5, **patch}
    r = client.post(f"{API}/inventory/batches", json=body, headers=H("pharmacist.r"))
    assert r.status_code == code


def test_validation_error_shape_and_role_checks(client, world):
    r = client.post(f"{API}/inventory/batches", json={"quantity": 5}, headers=H("pharmacist.r"))
    assert r.status_code == 422
    err = r.json()["error"]
    assert err["code"] == "invalid" and err["details"]["errors"]
    body = {"item_id": str(world["al"].id), "expiry_date": "2030-01-01", "quantity": 5}
    assert client.post(f"{API}/inventory/batches", json=body, headers=H("waste.r")).status_code == 403
    assert client.post(f"{API}/inventory/batches", json=body).status_code == 403   # nobody chosen
    assert client.get(f"{API}/me", headers={"X-Demo-User": "nobody@medbridge.example"}).status_code in (401, 403, 404)


def test_dispensing_rules(client, world):
    al = str(world["al"].id)
    day = str(clock.today() - timedelta(days=40))
    ok = client.post(f"{API}/inventory/dispensing", json={"item_id": al, "record_date": day, "quantity": 9},
                     headers=H("pharmacist.r"))
    assert ok.status_code == 201
    dup = client.post(f"{API}/inventory/dispensing", json={"item_id": al, "record_date": day, "quantity": 9},
                      headers=H("pharmacist.r"))
    assert dup.status_code == 409
    today = client.post(f"{API}/inventory/dispensing",
                        json={"item_id": al, "record_date": str(clock.today()), "quantity": 1},
                        headers=H("pharmacist.r"))
    assert today.status_code == 422
    neg = client.post(f"{API}/inventory/dispensing", json={"item_id": al, "record_date": "2020-01-01", "quantity": -3},
                      headers=H("pharmacist.r"))
    assert neg.status_code == 422
    other = client.post(f"{API}/inventory/dispensing",
                        json={"item_id": str(world["items"][ITEM_SHARPS].id),
                              "record_date": "2020-01-01", "quantity": 1}, headers=H("pharmacist.r"))
    assert other.status_code == 422   # not set up for this facility


# ------------------------------------------------------------ coverage and procurement
def test_coverage_endpoint(client, world):
    r = client.get(f"{API}/coverage", headers=H("pharmacist.r"))
    assert r.status_code == 200
    assert r.json() is not None


def test_procurement_draft_endpoints(client, world):
    al = str(world["al"].id)
    assert client.post(f"{API}/procurement-drafts", json={"item_id": al, "quantity": 0},
                       headers=H("pharmacist.r")).status_code == 422
    first = client.post(f"{API}/procurement-drafts", json={"item_id": al, "quantity": 50}, headers=H("pharmacist.r"))
    assert first.status_code == 201
    again = client.post(f"{API}/procurement-drafts", json={"item_id": al, "quantity": 70}, headers=H("pharmacist.r"))
    assert again.json()["id"] == first.json()["id"]            # no duplicate open draft
    rows = client.get(f"{API}/procurement-drafts", headers=H("pharmacist.r")).json()
    assert len(rows) == 1 and rows[0]["quantity"] == 50
    assert client.get(f"{API}/procurement-drafts", headers=H("pharmacist.a")).json() == []   # other facility
    assert client.post(f"{API}/procurement-drafts", json={"item_id": al, "quantity": 5},
                       headers=H("waste.r")).status_code == 403


# ------------------------------------------------------------ disposition over HTTP
def test_disposition_http_flow_and_guards(client, world, db):
    bid = batch_id(db, "PCM-0412-R")
    r = client.post(f"{API}/dispositions", json={"batch_id": bid}, headers=H("waste.r"))
    assert r.status_code == 201
    rec = r.json()
    assert rec["suggested_route"] == "regulated_disposal" and rec["rule_code"] == "D3"
    rid = rec["id"]
    # second flag on same batch, other facility, wrong role
    assert client.post(f"{API}/dispositions", json={"batch_id": bid}, headers=H("waste.r")).status_code == 409
    assert client.post(f"{API}/dispositions", json={"batch_id": bid}, headers=H("pharmacist.a")).status_code in (403, 404)
    # handover before confirm is refused; unconfirmed record cannot close
    handlers = client.get(f"{API}/handlers", headers=H("waste.r")).json()
    disposal = [h for h in handlers if h["type"] == "disposal"][0]["id"]
    recycler = [h for h in handlers if h["type"] == "recycler"][0]["id"]
    assert client.post(f"{API}/dispositions/{rid}/handover", json={"handler_id": disposal},
                       headers=H("waste.r")).status_code == 409
    assert client.post(f"{API}/dispositions/{rid}/close", json={"certificate_reference": "X"},
                       headers=H("waste.r")).status_code == 409
    # an expired batch can never be routed to reuse/recycling
    bad = client.post(f"{API}/dispositions/{rid}/confirm", json={"route": "recycling"}, headers=H("waste.r"))
    assert bad.status_code in (409, 422)
    assert client.post(f"{API}/dispositions/{rid}/confirm", json={"route": "regulated_disposal"},
                       headers=H("waste.r")).json()["status"] == "confirmed"
    assert client.post(f"{API}/dispositions/{rid}/handover", json={"handler_id": recycler},
                       headers=H("waste.r")).status_code in (409, 422)   # wrong handler type
    assert client.post(f"{API}/dispositions/{rid}/handover", json={"handler_id": disposal},
                       headers=H("waste.r")).json()["status"] == "handed_over"
    # the other facility cannot see or touch it
    assert client.post(f"{API}/dispositions/{rid}/close", json={"certificate_reference": "X"},
                       headers=H("pharmacist.a")).status_code in (403, 404)
    done = client.post(f"{API}/dispositions/{rid}/close", json={"certificate_reference": "CERT-1"},
                       headers=H("waste.r")).json()
    assert done["status"] == "closed"
    b = db.get(Batch, batch_id and db.scalar(select(Batch.id).where(Batch.batch_number == "PCM-0412-R")))
    db.refresh(b)
    assert b.status == "disposed"
    assert any(x["id"] == rid for x in client.get(f"{API}/dispositions", headers=H("waste.r")).json())


def test_other_waste_validation(client, world):
    r = client.post(f"{API}/dispositions", json={"description": "x"}, headers=H("waste.r"))
    assert r.status_code == 422
    r = client.post(f"{API}/dispositions", json={"description": "Used sharps", "category": "sharps",
                    "quantity": 3, "packaging_condition": "damaged", "hazardous": "maybe"}, headers=H("waste.r"))
    assert r.status_code == 422


def test_reserved_batch_cannot_be_flagged(client, world, db):
    al = str(world["al"].id)
    b = [c for c in client.get(f"{API}/exchange/donors?item_id={al}&quantity=80", headers=H("pharmacist.r")).json()["candidates"]
         if c["name"] == FN["B"]][0]
    t = client.post(f"{API}/transfers", json={"kind": "shortage", "item_id": al, "counterparty_id": b["facility_id"],
                    "quantity": 80}, headers=H("pharmacist.r", **{"Idempotency-Key": "k1"})).json()
    assert client.post(f"{API}/transfers/{t['id']}/donor-approve", json={"physical_check_confirmed": True},
                       headers=H("pharmacist.b")).status_code == 200
    # B's batch is now reserved. B has no waste officer, so check at service level.
    from app.modules.disposition import service as ds
    from app.core.errors import Conflict
    bb = db.scalar(select(Batch).where(Batch.batch_number == "AL-B-001"))
    db.refresh(bb)
    assert bb.quantity_reserved == 80
    pharm_b = db.scalar(select(User).where(User.email == "pharmacist.b@medbridge.example"))
    with pytest.raises(Conflict, match="reserved"):
        ds.flag(db, pharm_b, batch_id=bb.id)


# ------------------------------------------------------------ agent over HTTP
def test_agent_http_rules_mode_and_guards(client, world):
    al = str(world["al"].id)
    assert client.post(f"{API}/agent/runs", json={"goal": "hack", "item_id": al}, headers=H("pharmacist.r")).status_code == 422
    assert client.post(f"{API}/agent/runs", json={"goal": "resolve_shortage"}, headers=H("pharmacist.r")).status_code == 422
    assert client.post(f"{API}/agent/runs", json={"goal": "resolve_shortage", "item_id": al}, headers=H("waste.r")).status_code == 403
    r = client.post(f"{API}/agent/runs", json={"goal": "resolve_shortage", "item_id": al}, headers=H("pharmacist.r"))
    assert r.status_code == 201
    run = r.json()
    assert run["mode"] == "rules" and run["trigger"] == "user"
    assert run["summary"]["mode_label"] == "Rules mode - no AI used"
    assert len(client.get(f"{API}/agent/runs", headers=H("pharmacist.r")).json()) == 1
    assert client.get(f"{API}/agent/runs/{run['id']}", headers=H("pharmacist.a")).status_code in (403, 404)
    assert client.get(f"{API}/illness/outlook", headers=H("pharmacist.r")).status_code == 200


# ------------------------------------------------------------ exchange edge cases
def _add_facility(db, name, lat, lon, al, qty):
    f = Facility(name=name, latitude=lat, longitude=lon)
    db.add(f)
    db.flush()
    from app.models import FacilityItemSetting
    db.add(FacilityItemSetting(facility_id=f.id, item_id=al.id, lead_time_days=10, safety_days=4, season_factor=1))
    from app.models import DispensingRecord
    for d in range(1, 29):
        db.add(DispensingRecord(facility_id=f.id, item_id=al.id, record_date=clock.today() - timedelta(days=d),
                                quantity=1, stocked_out=False))
    db.add(Batch(facility_id=f.id, item_id=al.id, batch_number=f"AL-{name[-1]}-9", nafdac_reg_no="SIM",
                 expiry_date=clock.today() + timedelta(days=180), quantity_on_hand=qty, status="available",
                 packaging_condition="sealed", storage_declaration="dry"))
    db.commit()
    return f


def test_radius_excludes_far_donor(db, world):
    pr = db.scalar(select(User).where(User.email == "pharmacist.r@medbridge.example"))
    _add_facility(db, "Demo Hospital F", 7.5, 4.5, world["al"], 500)   # roughly 150 km away
    res = ex.find_donors(db, pr, world["al"].id, 80)
    assert all(not c["name"].endswith("F") for c in res["candidates"])
    wide = ex.find_donors(db, pr, world["al"].id, 80, radius_km=400)
    assert any(c["name"].endswith("F") for c in wide["candidates"])


def test_plan_combines_up_to_three_donors(db, world):
    pr = db.scalar(select(User).where(User.email == "pharmacist.r@medbridge.example"))
    # enough nearby donors that no single donor covers the quantity
    _add_facility(db, "Demo Hospital C", 6.52, 3.36, world["al"], 40)
    _add_facility(db, "Demo Hospital D", 6.54, 3.37, world["al"], 40)
    _add_facility(db, "Demo Hospital E", 6.55, 3.37, world["al"], 40)
    res = ex.find_donors(db, pr, world["al"].id, 400)
    assert 1 < len(res["plan"]) <= 3
    assert res["covered"] == sum(p["quantity"] for p in res["plan"])
    assert res["covered"] + res["uncovered"] == 400
    assert len({p["facility_id"] for p in res["plan"]}) == len(res["plan"])


def test_temperature_sensitive_item_never_offered(db, world):
    pr = db.scalar(select(User).where(User.email == "pharmacist.r@medbridge.example"))
    cold = db.scalar(select(Item).where(Item.temperature_sensitive.is_(True)))
    res = ex.find_donors(db, pr, cold.id, 5)
    assert res["candidates"] == [] and res["covered"] == 0


def _to_ready(client, al, who_req="pharmacist.r", who_don="pharmacist.b", key="e1"):
    b = [c for c in client.get(f"{API}/exchange/donors?item_id={al}&quantity=80", headers=H(who_req)).json()["candidates"]
         if c["name"] == FN["B"]][0]
    t = client.post(f"{API}/transfers", json={"kind": "shortage", "item_id": al, "counterparty_id": b["facility_id"],
                    "quantity": 80}, headers=H(who_req, **{"Idempotency-Key": key})).json()
    tid = t["id"]
    client.post(f"{API}/transfers/{tid}/donor-approve", json={"physical_check_confirmed": True}, headers=H(who_don))
    client.post(f"{API}/transfers/{tid}/accept", headers=H(who_req))
    client.post(f"{API}/transfers/{tid}/mark-preparing", headers=H(who_don))
    client.post(f"{API}/transfers/{tid}/mark-ready", headers=H(who_don))
    return tid


@pytest.mark.parametrize("change", ["recalled", "expired"])
def test_unsafe_batch_blocks_dispatch(client, world, db, change):
    tid = _to_ready(client, str(world["al"].id))
    b = db.scalar(select(Batch).where(Batch.batch_number == "AL-B-001"))
    if change == "recalled":
        b.status = "recalled"
    else:
        b.expiry_date = clock.today() - timedelta(days=1)
    db.commit()
    r = client.post(f"{API}/transfers/{tid}/dispatch", json={"physical_check_confirmed": True}, headers=H("pharmacist.b"))
    assert r.status_code in (409, 422)
    t = db.get(Transfer, tid)
    db.refresh(t)
    assert t.status != "dispatched"


def test_dispatch_requires_physical_check_and_right_role(client, world):
    tid = _to_ready(client, str(world["al"].id))
    assert client.post(f"{API}/transfers/{tid}/dispatch", json={"physical_check_confirmed": False},
                       headers=H("pharmacist.b")).status_code in (409, 422)
    assert client.post(f"{API}/transfers/{tid}/dispatch", json={"physical_check_confirmed": True},
                       headers=H("pharmacist.r")).status_code == 403


def test_create_transfer_validation(client, world):
    al = str(world["al"].id)
    r_fac = client.get(f"{API}/me", headers=H("pharmacist.r")).json()["facility_id"]
    base = {"kind": "shortage", "item_id": al, "counterparty_id": r_fac, "quantity": 5}
    k = {"Idempotency-Key": "v1"}
    assert client.post(f"{API}/transfers", json=base, headers=H("pharmacist.r", **k)).status_code == 422   # self
    donors = client.get(f"{API}/exchange/donors?item_id={al}&quantity=80", headers=H("pharmacist.r")).json()["candidates"]
    a = [c for c in donors if c["name"] == FN["A"]][0]
    too_many = {**base, "counterparty_id": a["facility_id"], "quantity": 80}
    assert client.post(f"{API}/transfers", json=too_many, headers=H("pharmacist.r", **k)).status_code == 409  # A can offer 10
    assert client.post(f"{API}/transfers", json={**too_many, "quantity": 0}, headers=H("pharmacist.r", **k)).status_code == 422
    assert client.post(f"{API}/transfers", json={**too_many, "quantity": 5}).status_code == 403
    ok = {**too_many, "quantity": 5}
    assert client.post(f"{API}/transfers", json=ok, headers=H("pharmacist.r")).status_code == 422     # no key
    assert client.post(f"{API}/transfers", json=ok, headers=H("pharmacist.r", **k)).status_code == 201
    assert client.post(f"{API}/transfers", json={**ok, "quantity": 6}, headers=H("pharmacist.r", **k)).status_code == 409  # key reuse


# ------------------------------------------------------------ illness: stale run recompute
@pytest.mark.illness
def test_stale_forecast_run_is_recomputed(db, world):
    from app.modules.illness_forecast import service as illness
    fid = world["fac"]["R"].id
    first = illness.ensure_fresh(db, fid)
    later = clock.today() + timedelta(days=20)    # past the 14-day freshness window
    assert illness.fresh_run(db, fid, today=later) is None
    again = illness.ensure_fresh(db, fid, today=later)
    assert again is not None and again.id != first.id


# ------------------------------------------------------------ worker
def _runs(db):
    return db.scalars(select(AgentRun).order_by(AgentRun.created_at)).all()


def test_worker_acts_once_per_situation(db, world):
    done = worker.scan_once(db)
    assert {d["goal"] for d in done} == {"resolve_shortage"}
    assert len(done) == 2                       # R and B have shortages in the seed
    assert all(r.trigger == "worker" and r.situation_hash for r in _runs(db))
    assert db.scalars(select(Transfer)).all()
    assert worker.scan_once(db) == []           # same situation: nothing new


def test_worker_retries_empty_run_then_falls_back_to_rules(db, world):
    class Idle:
        def next(self, last):
            return None
        def report(self, name, result):
            pass
    first = worker.scan_once(db, planner_factory=Idle)
    assert first and not db.scalars(select(Transfer)).all()          # idle model did nothing
    assert worker.scan_once(db, planner_factory=Idle)                # retried
    third = worker.scan_once(db, planner_factory=None)               # last attempt uses rules
    assert third and db.scalars(select(Transfer)).all()
    assert worker.scan_once(db) == []


def test_worker_isolates_failures_and_caps_runs(db, world):
    capped = worker.scan_once(db, max_runs=1)
    assert len(capped) == 1
    class Boom:
        def next(self, last):
            raise RuntimeError("x")
        def report(self, *a):
            pass
    # a failing model falls back inside the run; the scan still finishes
    rest = worker.scan_once(db, planner_factory=Boom)
    assert all("error" not in d for d in rest)


def test_worker_expiry_rescue_situation(db, world):
    a = db.scalar(select(User).where(User.email == "pharmacist.a@medbridge.example"))
    sits = worker.situations(db, a)
    assert not any(s["goal"] == "rescue_expiry" for s in sits)   # ORS at A expires in 60 days: outside the window
    b = db.scalar(select(Batch).where(Batch.batch_number == "ORS-A-001"))
    b.expiry_date = clock.today() + timedelta(days=20)
    db.commit()
    sits = worker.situations(db, a)
    assert any(s["goal"] == "rescue_expiry" and s["batch_id"] == str(b.id) for s in sits)


# ------------------------------------------------------------ worker lock
def test_worker_lock_blocks_second_copy(db, world, Session):
    from sqlalchemy import text
    with db.get_bind().connect() as other:
        assert other.execute(text("select pg_try_advisory_lock(:k)"), {"k": worker.LOCK_KEY}).scalar()
        try:
            assert worker.scan_locked(db) is None                 # second copy refuses to scan
            assert db.scalars(select(AgentRun)).all() == []
        finally:
            other.execute(text("select pg_advisory_unlock(:k)"), {"k": worker.LOCK_KEY})
    assert worker.scan_locked(db)                                  # lock free again: it works


def test_two_worker_copies_at_once_create_no_duplicates(Session, world):
    import threading
    results, errors = [], []

    def copy():
        try:
            with Session() as s:
                results.append(worker.scan_locked(s))
        except Exception as e:  # pragma: no cover
            errors.append(e)
    ts = [threading.Thread(target=copy) for _ in range(2)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert not errors
    with Session() as s:
        transfers = s.scalars(select(Transfer)).all()
        runs = s.scalars(select(AgentRun)).all()
    assert len(transfers) == 2 and len(runs) == 2                  # one per facility, not four
    assert len({(t.receiver_facility_id, t.item_id) for t in transfers}) == 2


# ------------------------------------------------------------ incoming procurement and expiry risk
def test_incoming_supply_reduces_need_and_cancel_restores(client, world):
    al = str(world["al"].id)
    need = lambda: [x for x in client.get(f"{API}/forecasts", headers=H("pharmacist.r")).json() if x["item_id"] == al][0]
    assert need()["need"] == 80
    soon = str(clock.today() + timedelta(days=5))
    r = client.post(f"{API}/incoming-supplies", json={"item_id": al, "quantity": 50, "expected_date": soon}, headers=H("pharmacist.r"))
    assert r.status_code == 201
    assert need()["need"] == 30 and need()["incoming"] == 50
    late = str(clock.today() + timedelta(days=60))   # beyond lead time + safety days: not counted yet
    client.post(f"{API}/incoming-supplies", json={"item_id": al, "quantity": 500, "expected_date": late}, headers=H("pharmacist.r"))
    assert need()["need"] == 30
    assert len(client.get(f"{API}/incoming-supplies", headers=H("pharmacist.r")).json()) == 2
    assert client.get(f"{API}/incoming-supplies", headers=H("pharmacist.a")).json() == []
    assert client.post(f"{API}/incoming-supplies/{r.json()['id']}/cancel", headers=H("pharmacist.a")).status_code == 404
    assert client.post(f"{API}/incoming-supplies/{r.json()['id']}/cancel", headers=H("pharmacist.r")).status_code == 200
    assert need()["need"] == 80
    assert client.post(f"{API}/incoming-supplies/{r.json()['id']}/cancel", headers=H("pharmacist.r")).status_code == 409


def test_incoming_supply_validation(client, world):
    al = str(world["al"].id)
    ok_date = str(clock.today() + timedelta(days=3))
    for body in ({"quantity": 0, "expected_date": ok_date}, {"quantity": 5, "expected_date": "2020-01-01"}):
        assert client.post(f"{API}/incoming-supplies", json={"item_id": al, **body}, headers=H("pharmacist.r")).status_code == 422
    assert client.post(f"{API}/incoming-supplies", json={"item_id": al, "quantity": 5, "expected_date": ok_date},
                       headers=H("waste.r")).status_code == 403


def test_expiry_risk_units(client, world):
    a = client.get(f"{API}/inventory/batches", headers=H("pharmacist.a")).json()
    ors = [b for b in a if b["batch_number"] == "ORS-A-001"][0]
    assert ors["at_risk_units"] == 200            # 500 units, 60 days x 5/day = 300 likely used
    b = client.get(f"{API}/inventory/batches", headers=H("pharmacist.b")).json()
    assert [x for x in b if x["batch_number"] == "ORS-B-001"][0]["at_risk_units"] == 0
    r = client.get(f"{API}/inventory/batches", headers=H("pharmacist.r")).json()
    expired = [x for x in r if x["batch_number"] == "PCM-0412-R"][0]
    assert expired["at_risk_units"] is None       # expired or no history: no estimate


# ------------------------------------------------------------ expiry rescue, full flow over HTTP
def test_expiry_rescue_full_flow(client, world, db):
    ors = str(world["ors"].id)
    bid = batch_id(db, "ORS-A-001")
    takers = client.get(f"{API}/exchange/takers?batch_id={bid}", headers=H("pharmacist.a")).json()
    b = [t for t in takers["takers"] if t["name"] == FN["B"]][0]
    qty = b["offerable"]
    assert 0 < qty <= 200
    t = client.post(f"{API}/transfers", json={"kind": "expiry_rescue", "item_id": ors, "counterparty_id": b["facility_id"],
                    "quantity": qty, "batch_id": bid}, headers=H("pharmacist.a", **{"Idempotency-Key": "ex1"}))
    assert t.status_code == 201
    tid = t.json()["id"]
    assert t.json()["kind"] == "expiry_rescue"
    # the DONOR (A) creates a rescue and still confirms the physical check; the TAKER (B) accepts
    assert client.post(f"{API}/transfers/{tid}/accept", headers=H("pharmacist.b")).status_code == 409   # not approved yet
    assert client.post(f"{API}/transfers/{tid}/donor-approve", json={"physical_check_confirmed": True},
                       headers=H("pharmacist.a")).status_code == 200
    assert client.post(f"{API}/transfers/{tid}/accept", headers=H("pharmacist.a")).status_code == 403
    assert client.post(f"{API}/transfers/{tid}/accept", headers=H("pharmacist.b")).status_code == 200
    for step in ("mark-preparing", "mark-ready"):
        assert client.post(f"{API}/transfers/{tid}/{step}", headers=H("pharmacist.a")).status_code == 200
    assert client.post(f"{API}/transfers/{tid}/dispatch", json={"physical_check_confirmed": True},
                       headers=H("pharmacist.a")).status_code == 200
    assert client.post(f"{API}/transfers/{tid}/mark-arrived", headers=H("pharmacist.b")).status_code == 200
    done = client.post(f"{API}/transfers/{tid}/receive", json={"receipt_check_confirmed": True}, headers=H("pharmacist.b"))
    assert done.status_code == 200 and done.json()["status"] == "received"
    a_batch = [x for x in client.get(f"{API}/inventory/batches", headers=H("pharmacist.a")).json() if x["batch_number"] == "ORS-A-001"][0]
    assert a_batch["quantity_on_hand"] == 500 - qty


# ------------------------------------------------------------ incoming stock timing rule
# R: 60 available, 10/day => 6.0 days of cover => projected stockout date = today + 6.
def _incoming(db, world, qty, days, status="confirmed", facility="R"):
    from app.models import IncomingSupply
    r = IncomingSupply(facility_id=world["fac"][facility].id, item_id=world["al"].id, quantity=qty,
                       expected_date=clock.today() + timedelta(days=days), status=status)
    db.add(r)
    db.commit()
    return r


def _fc(client, al, who="pharmacist.r"):
    return [x for x in client.get(f"{API}/forecasts", headers=H(who)).json() if x["item_id"] == al][0]


def test_incoming_early_is_counted(client, world, db):
    _incoming(db, world, 50, 5)                    # one day before stockout
    f = _fc(client, str(world["al"].id))
    assert f["stockout_date"] == str(clock.today() + timedelta(days=6))
    assert (f["incoming"], f["incoming_later"], f["incoming_overdue"], f["need"]) == (50, 0, 0, 30)


def test_incoming_due_on_stockout_day_is_not_counted(client, world, db):
    _incoming(db, world, 50, 6)                    # same day as stockout
    f = _fc(client, str(world["al"].id))
    assert (f["incoming"], f["incoming_later"], f["need"]) == (0, 50, 80)


def test_incoming_later_is_shown_but_not_counted(client, world, db):
    _incoming(db, world, 500, 12)
    f = _fc(client, str(world["al"].id))
    assert (f["incoming"], f["incoming_later"], f["need"]) == (0, 500, 80)


def test_incoming_overdue_is_separate_and_not_counted(client, world, db):
    _incoming(db, world, 70, -3)
    f = _fc(client, str(world["al"].id))
    assert (f["incoming"], f["incoming_later"], f["incoming_overdue"], f["need"]) == (0, 0, 70, 80)
    rows = client.get(f"{API}/incoming-supplies", headers=H("pharmacist.r")).json()
    assert [r["timing"] for r in rows] == ["overdue"]


def test_incoming_cancelled_and_other_item_never_counted(client, world, db):
    _incoming(db, world, 50, 2, status="cancelled")
    assert _fc(client, str(world["al"].id))["incoming"] == 0


def test_listing_labels_match_the_forecast_rule(client, world, db):
    for q, d in ((10, 2), (20, 6), (30, 9), (40, -1)):
        _incoming(db, world, q, d)
    rows = client.get(f"{API}/incoming-supplies", headers=H("pharmacist.r")).json()
    assert {r["quantity"]: r["timing"] for r in rows} == {10: "counted", 20: "later", 30: "later", 40: "overdue"}
    f = _fc(client, str(world["al"].id))
    assert f["incoming"] == 10 and f["incoming_later"] == 50 and f["incoming_overdue"] == 40


def test_transfer_creation_uses_the_same_rule(client, world, db):
    al = str(world["al"].id)
    b = [c for c in client.get(f"{API}/exchange/donors?item_id={al}&quantity=80", headers=H("pharmacist.r")).json()["candidates"]
         if c["name"] == FN["B"]][0]
    body = {"kind": "shortage", "item_id": al, "counterparty_id": b["facility_id"], "quantity": 80}
    _incoming(db, world, 50, 5)
    r = client.post(f"{API}/transfers", json=body, headers=H("pharmacist.r", **{"Idempotency-Key": "t1"}))
    assert r.status_code == 409 and r.json()["error"]["details"]["remaining_to_request"] == 30
    ok = client.post(f"{API}/transfers", json={**body, "quantity": 30}, headers=H("pharmacist.r", **{"Idempotency-Key": "t2"}))
    assert ok.status_code == 201


def test_transfer_creation_ignores_late_and_overdue_orders(client, world, db):
    al = str(world["al"].id)
    b = [c for c in client.get(f"{API}/exchange/donors?item_id={al}&quantity=80", headers=H("pharmacist.r")).json()["candidates"]
         if c["name"] == FN["B"]][0]
    _incoming(db, world, 50, 6)
    _incoming(db, world, 50, -2)
    r = client.post(f"{API}/transfers", json={"kind": "shortage", "item_id": al, "counterparty_id": b["facility_id"], "quantity": 80},
                    headers=H("pharmacist.r", **{"Idempotency-Key": "t3"}))
    assert r.status_code == 201


def test_agent_sees_the_same_remaining_need(db, world):
    from app.modules.agent import service as ag
    pr = db.scalar(select(User).where(User.email == "pharmacist.r@medbridge.example"))
    _incoming(db, world, 50, 5)
    risks = ag.Executor(db, pr, None)._get_risks()["shortages"]
    assert [x["remaining_to_request"] for x in risks if x["item_id"] == str(world["al"].id)] == [30]


def test_incoming_never_raises_donor_safe_to_share(client, world, db):
    before = _fc(client, str(world["al"].id), "pharmacist.a")
    _incoming(db, world, 1000, 1, facility="A")    # huge order arriving tomorrow at donor A
    after = _fc(client, str(world["al"].id), "pharmacist.a")
    for k in ("safe_to_share", "offerable", "protected"):
        assert after[k] == before[k]
    from app.modules.exchange import service as ex
    pr = db.scalar(select(User).where(User.email == "pharmacist.r@medbridge.example"))
    res = ex.find_donors(db, pr, world["al"].id, 80)
    assert [c["offerable"] for c in res["candidates"] if c["name"] == FN["A"]] == [before["offerable"]]


# ------------------------------------------------------------ receiving an incoming order
def _recv_body(**kw):
    return {"batch_number": "RCV-1", "nafdac_reg_no": "SIM-RCV", "expiry_date": str(clock.today() + timedelta(days=300)),
            "packaging_condition": "sealed", "storage_declaration": "dry", **kw}


def _stock(db, facility, item):
    from sqlalchemy import func
    db.expire_all()
    return db.scalar(select(func.coalesce(func.sum(Batch.quantity_on_hand), 0)).where(
        Batch.facility_id == facility.id, Batch.item_id == item.id))


def test_receive_adds_stock_once_and_leaves_incoming(client, world, db):
    al = str(world["al"].id)
    r = _incoming(db, world, 50, 3)
    f0 = _fc(client, al)
    assert f0["incoming"] == 50 and f0["available"] == 60
    ok = client.post(f"{API}/incoming-supplies/{r.id}/receive", json=_recv_body(), headers=H("pharmacist.r"))
    assert ok.status_code == 200 and ok.json()["status"] == "received" and ok.json()["quantity_added"] == 50
    f1 = _fc(client, al)
    assert (f1["available"], f1["incoming"], f1["incoming_later"], f1["incoming_overdue"]) == (110, 0, 0, 0)
    assert f1["need"] == 80 - 50                      # reduced by stock, not by stock AND incoming
    # repeated arrival actions: refused, nothing added
    for _ in range(2):
        again = client.post(f"{API}/incoming-supplies/{r.id}/receive", json=_recv_body(batch_number="RCV-2"),
                            headers=H("pharmacist.r"))
        assert again.status_code == 409
    assert _stock(db, world["fac"]["R"], world["al"]) == 110
    assert len([b for b in client.get(f"{API}/inventory/batches", headers=H("pharmacist.r")).json()
                if b["batch_number"] in ("RCV-1", "RCV-2")]) == 1
    # a received order cannot be cancelled back into incoming
    assert client.post(f"{API}/incoming-supplies/{r.id}/cancel", headers=H("pharmacist.r")).status_code == 409
    rows = client.get(f"{API}/incoming-supplies", headers=H("pharmacist.r")).json()
    assert rows[0]["status"] == "received" and rows[0]["timing"] is None


def test_receive_works_for_late_and_overdue_orders(client, world, db):
    for days in (12, -4):
        r = _incoming(db, world, 20, days)
        assert client.post(f"{API}/incoming-supplies/{r.id}/receive", json=_recv_body(batch_number=f"B{days}"),
                           headers=H("pharmacist.r")).status_code == 200
    assert _stock(db, world["fac"]["R"], world["al"]) == 100


def test_receive_partial_quantity_and_validation(client, world, db):
    r = _incoming(db, world, 50, 3)
    h = H("pharmacist.r")
    for bad in ({"quantity_received": 0}, {"packaging_condition": "weird"}, {"batch_number": ""}):
        assert client.post(f"{API}/incoming-supplies/{r.id}/receive", json=_recv_body(**bad), headers=h).status_code == 422
    assert client.post(f"{API}/incoming-supplies/{r.id}/receive", json={"batch_number": "X"}, headers=h).status_code == 422
    assert _stock(db, world["fac"]["R"], world["al"]) == 60                 # failed attempts added nothing
    ok = client.post(f"{API}/incoming-supplies/{r.id}/receive", json=_recv_body(quantity_received=45), headers=h)
    assert ok.json()["quantity_added"] == 45
    assert _stock(db, world["fac"]["R"], world["al"]) == 105


def test_receive_access_rules(client, world, db):
    r = _incoming(db, world, 50, 3)
    body = _recv_body()
    assert client.post(f"{API}/incoming-supplies/{r.id}/receive", json=body, headers=H("pharmacist.a")).status_code == 404
    assert client.post(f"{API}/incoming-supplies/{r.id}/receive", json=body, headers=H("waste.r")).status_code == 403
    assert client.post(f"{API}/incoming-supplies/{r.id}/receive", json=body).status_code == 403
    assert client.post(f"{API}/incoming-supplies/00000000-0000-0000-0000-000000000000/receive", json=body,
                       headers=H("pharmacist.r")).status_code == 404
    cancelled = _incoming(db, world, 10, 3, status="cancelled")
    assert client.post(f"{API}/incoming-supplies/{cancelled.id}/receive", json=body, headers=H("pharmacist.r")).status_code == 409
    assert _stock(db, world["fac"]["R"], world["al"]) == 60


def test_two_simultaneous_receives_add_stock_once(Session, world):
    import threading
    from app.models import IncomingSupply
    from app.modules.inventory import service as inv
    with Session() as s:
        o = IncomingSupply(facility_id=world["fac"]["R"].id, item_id=world["al"].id, quantity=50,
                           expected_date=clock.today() + timedelta(days=3), status="confirmed")
        s.add(o)
        s.commit()
        oid = o.id
    res = []

    def go():
        with Session() as s:
            u = s.scalar(select(User).where(User.email == "pharmacist.r@medbridge.example"))
            try:
                inv.receive_incoming(s, u, oid, batch_number="RACE", nafdac_reg_no="S",
                                     expiry_date=clock.today() + timedelta(days=200), packaging_condition="sealed",
                                     storage_declaration="dry")
                res.append("ok")
            except Exception as e:
                res.append(type(e).__name__)
    ts = [threading.Thread(target=go) for _ in range(2)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert sorted(res) == ["Conflict", "ok"]
    with Session() as s:
        assert len(s.scalars(select(Batch).where(Batch.batch_number == "RACE")).all()) == 1


# ------------------------------------------------------------ decline -> agent follow-up
def test_decline_with_no_other_donor_drafts_a_purchase(client, world, db, Session, monkeypatch):
    """Requester asks the only donor (A) for what it can give; A declines; nobody else can
    cover the shortage, so the agent must leave a purchase draft (never sent)."""
    from app import api as api_mod
    monkeypatch.setattr(api_mod, "background_session", Session)
    al = str(world["al"].id)
    # take B out of the picture as a donor: reserve all of B's stock
    bb = db.scalar(select(Batch).where(Batch.batch_number == "AL-B-001"))
    bb.quantity_reserved = bb.quantity_on_hand
    db.commit()
    donors = client.get(f"{API}/exchange/donors?item_id={al}&quantity=80", headers=H("pharmacist.r")).json()
    assert [c["name"] for c in donors["candidates"]] == [FN["A"]]
    a = donors["candidates"][0]
    t = client.post(f"{API}/transfers", json={"kind": "shortage", "item_id": al, "counterparty_id": a["facility_id"],
                    "quantity": a["offerable"]}, headers=H("pharmacist.r", **{"Idempotency-Key": "d1"})).json()
    r = client.post(f"{API}/transfers/{t['id']}/decline", json={"reason": "no stock"}, headers=H("pharmacist.a"))
    assert r.status_code == 200
    drafts = client.get(f"{API}/procurement-drafts", headers=H("pharmacist.r")).json()
    assert len(drafts) == 1 and drafts[0]["created_via"] == "agent" and drafts[0]["status"] == "draft"
    assert drafts[0]["quantity"] == 80                     # the whole need: A declined, nobody else can supply
    runs = client.get(f"{API}/agent/runs", headers=H("pharmacist.r")).json()
    assert runs and runs[0]["trigger"] == "decline" and runs[0]["mode"] == "rules"
    assert db.scalars(select(Transfer).where(Transfer.status == "requested")).all() == []
