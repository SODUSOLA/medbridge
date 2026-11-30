"""Level 2: restock schedules, the demand forecast and the live plan (plan sections 4, 5, 10.2)."""
from datetime import date, timedelta
from fractions import Fraction

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text

from app.core import clock
from app.core.database import get_db
from app.main import app
from app.models import Batch, DispensingRecord, IllnessWeekly, IncomingSupply, RestockSchedule
from app.modules.stock_plan import service as sp

API = "/api/v1"
pytestmark = pytest.mark.illness   # seeds simulated illness history so the seasonal factors can be tested


@pytest.fixture()
def client(Session):
    def override():
        with Session() as s:
            yield s
    app.dependency_overrides[get_db] = override
    yield TestClient(app)
    app.dependency_overrides.clear()


def H(who):
    return {"X-Demo-User": f"{who}@medbridge.example"}


def get(client, who, item):
    return client.get(f"{API}/stock-plan/{item.id}", headers=H(who))


def sched(**kw):
    t = clock.today()
    body = {"next_delivery_date": str(t + timedelta(days=21)), "following_delivery_date": str(t + timedelta(days=203)),
            "supplier_name": "Sim", "supplier_lead_days": 14, "assumed_shelf_life_days": 540, "planned_quantity": None}
    body.update(kw)
    return body


def test_seeded_schedule_for_R_antimalarial_gives_a_plan(client, world):
    j = get(client, "pharmacist.r", world["al"]).json()
    assert j["status"] == "ok" and j["simulated"] is True
    assert [s["scenario"] for s in j["scenarios"]] == ["low", "expected", "high"]
    exp = j["scenarios"][1]
    assert exp["recommended"]["quantity"] > 0 and exp["order_by_date"] == str(date.fromisoformat(j["next_delivery"]) - timedelta(days=14))
    assert any("weeks 1-4" in n for n in j["method_notes"]) and any("seasonal" in n for n in j["method_notes"])


def test_plan_endpoint_writes_nothing(client, world, db):
    tables = ("batches", "transfers", "stock_movements", "audit_events", "incoming_supplies",
              "restock_schedules", "forecast_runs", "procurement_drafts")
    before = {t: db.execute(text(f"select count(*) from {t}")).scalar() for t in tables}
    assert get(client, "pharmacist.r", world["al"]).status_code == 200
    db.expire_all()
    assert before == {t: db.execute(text(f"select count(*) from {t}")).scalar() for t in tables}


def test_missing_schedule_and_unmapped_items_cannot_estimate_with_reason(client, world):
    j = get(client, "pharmacist.b", world["al"]).json()          # B has no schedule
    assert j["status"] == "cannot_estimate" and "schedule" in j["reasons"][0].lower()
    j = get(client, "pharmacist.r", world["ors"]).json()          # R has no ORS settings
    assert j["status"] == "cannot_estimate"


def test_another_facility_cannot_read_or_edit_a_plan(client, world, db):
    r = client.put(f"{API}/stock-plan/{world['al'].id}/schedule", json=sched(), headers=H("waste.r"))
    assert r.status_code == 403
    assert client.put(f"{API}/stock-plan/{world['al'].id}/schedule", json=sched(), headers=H("admin.r")).status_code == 403
    before = db.scalar(select(RestockSchedule).where(RestockSchedule.facility_id == world["fac"]["R"].id))
    nxt = before.next_delivery_date
    # B's pharmacist edits B's own schedule; R's row is untouched and A cannot see R's schedule
    assert client.put(f"{API}/stock-plan/{world['al'].id}/schedule", json=sched(supplier_name="B-only"), headers=H("pharmacist.b")).status_code == 200
    db.expire_all()
    rows = {r.facility_id: r for r in db.execute(select(RestockSchedule)).scalars()}
    assert rows[world["fac"]["R"].id].next_delivery_date == nxt and rows[world["fac"]["R"].id].supplier_name != "B-only"
    a = get(client, "pharmacist.a", world["al"]).json()
    assert a["status"] == "cannot_estimate" and a["schedule"] is None


def test_schedule_validation(client, world):
    t = clock.today()
    bad = sched(following_delivery_date=str(t + timedelta(days=5)))
    assert client.put(f"{API}/stock-plan/{world['al'].id}/schedule", json=bad, headers=H("pharmacist.r")).status_code == 422
    for k, v in (("supplier_lead_days", -1), ("assumed_shelf_life_days", 0), ("planned_quantity", -5)):
        assert client.put(f"{API}/stock-plan/{world['al'].id}/schedule", json=sched(**{k: v}), headers=H("pharmacist.r")).status_code == 422


def test_outdated_schedule_cannot_estimate(client, world):
    t = clock.today()
    # an outdated schedule cannot be saved through the API (a future date is required to plan), so age the stored row
    r = client.put(f"{API}/stock-plan/{world['al'].id}/schedule", json=sched(), headers=H("pharmacist.r"))
    assert r.status_code == 200
    from app.core.database import get_db as _g
    s = next(app.dependency_overrides[_g]())
    row = s.scalar(select(RestockSchedule).where(RestockSchedule.facility_id == world["fac"]["R"].id))
    row.next_delivery_date, row.following_delivery_date = t - timedelta(days=3), t + timedelta(days=100)
    s.commit()
    j = get(client, "pharmacist.r", world["al"]).json()
    assert j["status"] == "cannot_estimate" and j.get("schedule_outdated") and "outdated" in j["reasons"][0].lower()


def test_horizon_over_365_days_cannot_estimate_orders(client, world):
    t = clock.today()
    body = sched(next_delivery_date=str(t + timedelta(days=200)), following_delivery_date=str(t + timedelta(days=420)))
    client.put(f"{API}/stock-plan/{world['al'].id}/schedule", json=body, headers=H("pharmacist.r"))
    j = get(client, "pharmacist.r", world["al"]).json()
    assert j["status"] == "cannot_estimate" and "365" in j["reasons"][0]
    assert j["scenarios"] == [] and j["projection_only"]["until"] <= str(t + timedelta(days=365))


def test_insufficient_dispensing_history_cannot_estimate(client, world, db):
    db.query(DispensingRecord).filter(DispensingRecord.facility_id == world["fac"]["R"].id,
                                      DispensingRecord.item_id == world["al"].id).delete()
    db.commit()
    j = get(client, "pharmacist.r", world["al"]).json()
    assert j["status"] == "cannot_estimate" and "14" in j["reasons"][0]


def test_reservations_counted_once_and_excluded_batches_left_out(client, world, db):
    b = db.scalar(select(Batch).where(Batch.batch_number == "AL-R-001"))
    b.quantity_reserved = 20
    db.commit()
    assert get(client, "pharmacist.r", world["al"]).json()["batches"][0]["quantity"] == 40
    b.status = "quarantined"
    db.commit()
    assert get(client, "pharmacist.r", world["al"]).json()["batches"] == []


def test_confirmed_order_counts_once_and_replaces_planned_quantity(client, world, db):
    t = clock.today()
    d1 = t + timedelta(days=21)
    client.put(f"{API}/stock-plan/{world['al'].id}/schedule", json=sched(planned_quantity=1500), headers=H("pharmacist.r"))
    base = get(client, "pharmacist.r", world["al"]).json()
    wp0 = base["scenarios"][1]["with_plan"]["stock_at_following_delivery"]
    assert client.post(f"{API}/incoming-supplies", json={"item_id": str(world["al"].id), "quantity": 1000,
                       "expected_date": str(d1)}, headers=H("pharmacist.r")).status_code == 201
    j = get(client, "pharmacist.r", world["al"]).json()
    exp = j["scenarios"][1]
    # the order sits on the scheduled date: planned effective = 1500 - 1000 = 500, and it is not counted twice
    assert any("assumed expiry" in n for n in j["method_notes"])
    assert exp["recommended"]["quantity"] == base["scenarios"][1]["recommended"]["quantity"] - 1000
    assert exp["with_plan"]["stock_at_following_delivery"] >= wp0 - 1   # total stock in the plan case barely moves


def test_unconfirmed_plan_never_raises_surplus(client, world):
    a = get(client, "pharmacist.r", world["al"]).json()
    client.put(f"{API}/stock-plan/{world['al'].id}/schedule", json=sched(planned_quantity=5000), headers=H("pharmacist.r"))
    b = get(client, "pharmacist.r", world["al"]).json()
    assert b["max_early_surplus"] == a["max_early_surplus"]


def test_early_gap_reported_with_action_date_not_hidden(client, world):
    j = get(client, "pharmacist.r", world["al"]).json()       # R has 60 units and about 12/day: runs out before D1
    exp = j["scenarios"][1]
    assert exp["early_gap_units"] > 0 and exp["action_by_date"] is not None and exp["action_by_urgent"] is True


# ---- demand forecast pieces (pure)
def test_seasonal_pattern_uses_no_data_after_t_and_wraps():
    t = date(2026, 11, 23)
    hist = {t - timedelta(days=7 * i): 10 for i in range(0, 120)}
    hist[t + timedelta(days=14)] = 100000           # a "future" week must be ignored
    S = sp.seasonal_pattern(hist, t)
    assert all(v == 10 for v in S.values()) and len(S) == 52
    assert sp._neighbours(1) == (52, 1, 2) and sp._neighbours(52) == (51, 52, 1)
    assert sp._woy(date(2026, 12, 31)) <= 52          # ISO week 53 folds into 52


def test_factor_limits_applied_and_flagged():
    assert sp._clip(Fraction(3)) == (Fraction(2), True)
    assert sp._clip(Fraction(1, 10)) == (Fraction(1, 2), True)
    assert sp._clip(Fraction(11, 10)) == (Fraction(11, 10), False)


def test_low_case_fallback_and_limited_history_labels(world, db):
    t = clock.today()
    R = world["fac"]["R"]
    # fewer than 52 weeks: factor 1 after week 4, labelled
    db.query(IllnessWeekly).filter(IllnessWeekly.facility_id == R.id, IllnessWeekly.week_start < t - timedelta(days=7 * 30)).delete()
    db.commit()
    f, methods, notes = sp.build_factors(db, R.id, world["al"].id, t, t + timedelta(days=300))
    assert any("no seasonal forecast" in m["method"] for m in methods) and any("Under 52 weeks" in n for n in notes)
    assert f(t + timedelta(days=100)) == 1
    # recent cases under 5 -> factor 1 for weeks 1-4
    for w in db.execute(select(IllnessWeekly).where(IllnessWeekly.facility_id == R.id)).scalars():
        w.cases = 1
    db.commit()
    f2, _, notes2 = sp.build_factors(db, R.id, world["al"].id, t, t + timedelta(days=60))
    assert f2(t) == 1 and any("under 5" in n for n in notes2)


def test_unmapped_item_uses_factor_one(world, db):
    f, methods, _ = sp.build_factors(db, world["fac"]["R"].id, world["ors"].id, clock.today(), clock.today() + timedelta(days=30))
    assert f(clock.today()) == 1 and "not seasonal" in methods[0]["method"]
