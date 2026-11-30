"""Level 3: the plan limits what can be shared (plan section 7). Donors without a schedule keep the old rules."""
from datetime import timedelta

import pytest
from sqlalchemy import select

from app.core import clock
from app.core.errors import Conflict
from app.models import Batch, IncomingSupply, RestockSchedule, User
from app.modules.exchange import service as ex
from app.modules.inventory import service as inv
from app.modules.stock_plan import service as sp


def u(db, key):
    return db.execute(select(User).where(User.email == f"{key}@medbridge.example")).scalar_one()


def give_schedule(db, fac, item, d1_days, d2_days, planned=None, **kw):
    t = clock.today()
    db.add(RestockSchedule(facility_id=fac.id, item_id=item.id, next_delivery_date=t + timedelta(days=d1_days),
                           following_delivery_date=t + timedelta(days=d2_days), supplier_lead_days=7,
                           assumed_shelf_life_days=365, planned_quantity=planned, **kw))
    db.commit()


def confirmed_order(db, fac, item, days, qty):
    t = clock.today()
    db.add(IncomingSupply(facility_id=fac.id, item_id=item.id, quantity=qty, expected_date=t + timedelta(days=days),
                          status="confirmed", expiry_date=t + timedelta(days=days + 400)))
    db.commit()


def ors_a(db):
    return db.scalar(select(Batch).where(Batch.batch_number == "ORS-A-001"))


def test_donor_without_schedule_is_unchanged_and_labelled(db, world):
    b = ors_a(db)
    o = ex.expiry_offer(db, world["fac"]["A"].id, b, world["fac"]["B"].id)
    assert o["offer"] == 200 and o["basis"] == "short-term estimate"
    rows = [x for x in inv.list_batches(db, u(db, "pharmacist.a")) if x["batch_number"] == "ORS-A-001"]
    assert rows[0]["at_risk_units"] == 200 and rows[0]["at_risk_source"] == "short-term estimate"
    d = ex.find_donors(db, u(db, "pharmacist.r"), world["al"].id, 80)
    assert all("not available" in v for v in d["long_range_checks"].values()) and d["long_range_checks"]


def test_with_schedule_warning_uses_expected_and_rescue_uses_high(db, world):
    give_schedule(db, world["fac"]["A"], world["ors"], 70, 250)
    rows = [x for x in inv.list_batches(db, u(db, "pharmacist.a")) if x["batch_number"] == "ORS-A-001"]
    assert rows[0]["at_risk_units"] == 200 and "long-range plan (expected" in rows[0]["at_risk_source"]
    o = ex.expiry_offer(db, world["fac"]["A"].id, ors_a(db), world["fac"]["B"].id)
    assert o["basis"] == "long-range plan (high demand)"
    assert o["offer"] == 140 < 200            # high demand x1.2: 500 - 6 x 60 = 140 unused


def test_unconfirmed_planned_delivery_never_raises_surplus(db, world):
    give_schedule(db, world["fac"]["A"], world["ors"], 70, 250, planned=100000)
    assert ex.expiry_offer(db, world["fac"]["A"].id, ors_a(db), world["fac"]["B"].id)["offer"] == 140


def test_open_requests_not_yet_reserved_reduce_the_offer_but_not_its_own_approval(db, world):
    give_schedule(db, world["fac"]["A"], world["ors"], 70, 250)
    a, b = u(db, "pharmacist.a"), world["fac"]["B"]
    t, _ = ex.create_transfer(db, a, kind="expiry_rescue", item_id=world["ors"].id, counterparty_id=b.id,
                              quantity=100, idempotency_key="k1", batch_id=ors_a(db).id)
    assert ex.expiry_offer(db, world["fac"]["A"].id, ors_a(db), b.id)["offer"] == 40     # 140 - 100 committed
    ex.donor_approve(db, a, t.id, True)                                                    # own request is not double counted
    assert db.get(type(t), t.id).status == "donor_approved"


def test_schedule_but_outdated_means_no_long_range_surplus(db, world):
    give_schedule(db, world["fac"]["A"], world["ors"], 70, 250)
    row = db.scalar(select(RestockSchedule).where(RestockSchedule.facility_id == world["fac"]["A"].id))
    row.next_delivery_date = clock.today() - timedelta(days=2)
    db.commit()
    o = ex.expiry_offer(db, world["fac"]["A"].id, ors_a(db), world["fac"]["B"].id)
    assert o["offer"] == 0 and "unavailable" in o["basis"]


def test_donor_protection_only_lowers_never_raises(db, world):
    r = u(db, "pharmacist.r")
    before = {c["name"]: c["offerable"] for c in ex.find_donors(db, r, world["al"].id, 80)["candidates"]}
    give_schedule(db, world["fac"]["B"], world["al"], 100, 280)      # no confirmed delivery: protect until the horizon
    after = {c["name"]: c["offerable"] for c in ex.find_donors(db, r, world["al"].id, 80)["candidates"]}
    for name, q in after.items():
        assert q <= before[name]
    assert world["fac"]["B"].name not in after                      # B would run out earlier at high demand


def test_confirmed_delivery_sets_the_protection_window(db, world):
    r = u(db, "pharmacist.r")
    give_schedule(db, world["fac"]["B"], world["al"], 100, 280)
    confirmed_order(db, world["fac"]["B"], world["al"], 20, 5000)
    d = ex.find_donors(db, r, world["al"].id, 80)
    cand = {c["name"]: c for c in d["candidates"]}
    b = cand[world["fac"]["B"].name]
    assert 0 < b["offerable"] <= 108 and d["long_range_checks"][b["facility_id"]] == "applied"   # 300 - 9.6/day x 20 days = 108


def test_unconfirmed_delivery_does_not_widen_the_donor_limit(db, world):
    r = u(db, "pharmacist.r")
    give_schedule(db, world["fac"]["B"], world["al"], 100, 280, planned=100000)
    assert world["fac"]["B"].name not in {c["name"] for c in ex.find_donors(db, r, world["al"].id, 80)["candidates"]}


def test_create_and_approve_recheck_the_donor_limit(db, world):
    r, b_user = u(db, "pharmacist.r"), u(db, "pharmacist.b")
    give_schedule(db, world["fac"]["B"], world["al"], 100, 280)
    with pytest.raises(Conflict):
        ex.create_transfer(db, r, kind="shortage", item_id=world["al"].id, counterparty_id=world["fac"]["B"].id,
                           quantity=80, idempotency_key="k2")
    # A is unaffected (no schedule)
    t, _ = ex.create_transfer(db, r, kind="shortage", item_id=world["al"].id, counterparty_id=world["fac"]["A"].id,
                              quantity=10, idempotency_key="k3")
    assert t.status == "requested"


def test_dispatch_rechecks_with_the_reservation_counted_once(db, world):
    r, b_user = u(db, "pharmacist.r"), u(db, "pharmacist.b")
    t, _ = ex.create_transfer(db, r, kind="shortage", item_id=world["al"].id, counterparty_id=world["fac"]["B"].id,
                              quantity=80, idempotency_key="k4")
    ex.donor_approve(db, b_user, t.id, True)
    ex.accept(db, r, t.id)
    ex.mark_preparing(db, b_user, t.id)
    ex.mark_ready(db, b_user, t.id)
    # a restock plan is added AFTER approval; at dispatch the donor would now run out earlier at high demand
    give_schedule(db, world["fac"]["B"], world["al"], 100, 280)
    with pytest.raises(Conflict) as e:
        ex.dispatch(db, b_user, t.id, True)
    assert "long-range" in str(e.value.details)
    # with a confirmed delivery before the stockout the same dispatch is fine
    confirmed_order(db, world["fac"]["B"], world["al"], 5, 5000)
    ex.dispatch(db, b_user, t.id, True)
    assert db.get(type(t), t.id).status == "dispatched"
    # reserved quantity was subtracted exactly once: stock on hand fell by 80 and nothing is still reserved
    bb = db.scalar(select(Batch).where(Batch.batch_number == "AL-B-001"))
    assert bb.quantity_on_hand == 220 and bb.quantity_reserved == 0
