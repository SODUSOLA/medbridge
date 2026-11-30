import threading
from datetime import timedelta

import pytest
from scripts.seed import FACILITY_NAMES as FN, ITEM_AL, ITEM_ORS, ITEM_PARA, ITEM_SHARPS
from sqlalchemy import select, func

from app.core import clock
from app.core.errors import Conflict, Forbidden, NotFound
from app.models import Batch, StockMovement, Transfer, User
from app.modules.exchange import service as ex
from app.modules.forecasting import service as fc


def u(db, key):
    return db.execute(select(User).where(User.email == f"{key}@medbridge.example")).scalar_one()


def batch_of(db, fac, item):
    return db.execute(select(Batch).where(Batch.facility_id == fac.id, Batch.item_id == item.id)
                      .order_by(Batch.expiry_date)).scalars().all()


def shortage(db, w, donor="B", qty=80, key="k1"):
    t, _ = ex.create_transfer(db, u(db, "pharmacist.r"), kind="shortage", item_id=w["al"].id,
                              counterparty_id=w["fac"][donor].id, quantity=qty, idempotency_key=key)
    return t


def movements(db, typ):
    return db.scalar(select(func.count()).select_from(StockMovement).where(StockMovement.type == typ))


def prepare(db, d, t):
    ex.mark_preparing(db, d, t.id)
    ex.mark_ready(db, d, t.id)


def full_flow(db, w, donor="B", qty=80):
    t = shortage(db, w, donor, qty)
    d = u(db, f"pharmacist.{donor.lower()}")
    r = u(db, "pharmacist.r")
    ex.donor_approve(db, d, t.id, True)
    ex.accept(db, r, t.id)
    prepare(db, d, t)
    ex.dispatch(db, d, t.id, True)
    ex.mark_arrived(db, r, t.id)
    ex.receive(db, r, t.id, True)
    return t


def test_search_plan(db, world):
    res = ex.find_donors(db, u(db, "pharmacist.r"), world["al"].id, 80)
    by = {c["name"]: c["offerable"] for c in res["candidates"]}
    assert by == {FN["A"]: 10, FN["B"]: 80}
    assert res["plan"][0]["name"] == FN["B"] and res["uncovered"] == 0
    assert "not road distance" in res["distance_note"]
    assert set(res["candidates"][0]) == {"facility_id", "name", "distance_km", "offerable"}


def test_full_rescue_R_gets_140_cover_14(db, world):
    full_flow(db, world)
    r = fc.compute(db, world["fac"]["R"].id, world["al"].id)
    assert r["available"] == 140 and r["days_of_cover"] == 14 and r["warning"] is False
    b = fc.compute(db, world["fac"]["B"].id, world["al"].id)
    assert b["available"] == 220


def test_both_approvals_required_before_dispatch(db, world):
    t = shortage(db, world)
    d = u(db, "pharmacist.b")
    with pytest.raises(Conflict):
        ex.dispatch(db, d, t.id, True)  # requested
    ex.donor_approve(db, d, t.id, True)
    with pytest.raises(Conflict):
        ex.dispatch(db, d, t.id, True)  # donor_approved, receiver has not accepted


def test_physical_check_required(db, world):
    t = shortage(db, world)
    from app.core.errors import Invalid
    with pytest.raises(Invalid):
        ex.donor_approve(db, u(db, "pharmacist.b"), t.id, False)


def test_wrong_facility_and_role_rejected(db, world):
    t = shortage(db, world)
    with pytest.raises(NotFound):
        ex.donor_approve(db, u(db, "pharmacist.a"), t.id, True)       # not a participant
    with pytest.raises(Forbidden):
        ex.donor_approve(db, u(db, "pharmacist.r"), t.id, True)       # receiver cannot approve
    with pytest.raises(Forbidden):
        ex.donor_approve(db, u(db, "admin.r"), t.id, True)            # wrong role
    with pytest.raises(Forbidden):
        ex.create_transfer(db, u(db, "waste.r"), kind="shortage", item_id=world["al"].id,
                           counterparty_id=world["fac"]["B"].id, quantity=1, idempotency_key="x")


def test_cancel_releases_once(db, world):
    t = shortage(db, world)
    d, r = u(db, "pharmacist.b"), u(db, "pharmacist.r")
    ex.donor_approve(db, d, t.id, True)
    assert batch_of(db, world["fac"]["B"], world["al"])[0].quantity_reserved == 80
    ex.cancel(db, r, t.id, "no longer needed")
    ex.cancel(db, r, t.id, "again")  # repeat: no new movement
    assert batch_of(db, world["fac"]["B"], world["al"])[0].quantity_reserved == 0
    assert movements(db, "release") == 1


def test_decline_releases_and_expiry_releases(db, world):
    t = shortage(db, world)
    d = u(db, "pharmacist.b")
    ex.donor_approve(db, d, t.id, True)
    ex.decline(db, d, t.id, "short on stock")
    assert batch_of(db, world["fac"]["B"], world["al"])[0].quantity_reserved == 0
    t2 = shortage(db, world, "A", 10, key="k2")
    ex.donor_approve(db, u(db, "pharmacist.a"), t2.id, True)
    t2.expires_at = clock.now() - timedelta(minutes=1)
    db.commit()
    t2 = ex.load(db, u(db, "pharmacist.r"), t2.id)
    assert t2.status == "expired"
    assert batch_of(db, world["fac"]["A"], world["al"])[0].quantity_reserved == 0
    assert movements(db, "release") == 2
    ex.load(db, u(db, "pharmacist.r"), t2.id)  # reading again releases nothing more
    assert movements(db, "release") == 2


def test_repeated_actions_move_stock_once(db, world):
    t = shortage(db, world)
    d, r = u(db, "pharmacist.b"), u(db, "pharmacist.r")
    for _ in range(2):
        ex.donor_approve(db, d, t.id, True)
    assert movements(db, "reserve") == 1
    for _ in range(2):
        ex.accept(db, r, t.id)
    prepare(db, d, t)
    for _ in range(2):
        ex.dispatch(db, d, t.id, True)
    assert movements(db, "dispatch") == 1
    for _ in range(2):
        ex.mark_arrived(db, r, t.id)
    for _ in range(2):
        ex.receive(db, r, t.id, True)
    assert movements(db, "receive") == 1
    assert len(batch_of(db, world["fac"]["R"], world["al"])) == 2  # original + one received
    assert batch_of(db, world["fac"]["B"], world["al"])[0].quantity_on_hand == 220


def test_idempotency_key(db, world):
    r = u(db, "pharmacist.r")
    kw = dict(kind="shortage", item_id=world["al"].id,
              counterparty_id=world["fac"]["B"].id, idempotency_key="same")
    t1, c1 = ex.create_transfer(db, r, quantity=80, **kw)
    t2, c2 = ex.create_transfer(db, r, quantity=80, **kw)
    assert t1.id == t2.id and c1 and not c2
    with pytest.raises(Conflict):
        ex.create_transfer(db, r, quantity=70, **kw)


def test_rejected_receipt_is_quarantined(db, world):
    t = shortage(db, world)
    d, r = u(db, "pharmacist.b"), u(db, "pharmacist.r")
    ex.donor_approve(db, d, t.id, True)
    ex.accept(db, r, t.id)
    prepare(db, d, t)
    ex.dispatch(db, d, t.id, True)
    ex.mark_arrived(db, r, t.id)
    ex.reject_receipt(db, r, t.id, "packaging damaged")
    rb = batch_of(db, world["fac"]["R"], world["al"])
    assert sorted(b.status for b in rb) == ["available", "quarantined"]
    assert fc.compute(db, world["fac"]["R"].id, world["al"].id)["available"] == 60  # not usable


def test_decline_then_next_run_excludes_B_offers_A_10_uncovered_70(db, world):
    t = shortage(db, world)
    ex.decline(db, u(db, "pharmacist.b"), t.id, "no")
    res = ex.find_donors(db, u(db, "pharmacist.r"), world["al"].id, 80)
    assert [c["name"] for c in res["candidates"]] == [FN["A"]]
    assert res["plan"][0]["quantity"] == 10 and res["uncovered"] == 70


def test_ineligible_batches_never_offered(db, world):
    for fac in ("A", "B"):
        b = batch_of(db, world["fac"][fac], world["al"])[0]
        b.nafdac_reg_no = None  # incomplete
    db.commit()
    res = ex.find_donors(db, u(db, "pharmacist.r"), world["al"].id, 80)
    assert res["candidates"] == [] and res["uncovered"] == 80


def test_privacy_before_approval(db, world):
    t = shortage(db, world)
    v_recv = ex.view(db, u(db, "pharmacist.r"), t)
    assert v_recv["lines"] == [] and "donor_calc" not in v_recv and v_recv["safe_note"]
    v_don = ex.view(db, u(db, "pharmacist.b"), t)
    assert "donor_calc" in v_don
    ex.donor_approve(db, u(db, "pharmacist.b"), t.id, True)
    assert ex.view(db, u(db, "pharmacist.r"), t)["lines"][0]["quantity"] == 80


def test_floor_holds_with_two_concurrent_approvals(Session, world):
    # Two requests of 10 each to A, whose safe quantity is 10. Only one may be approved.
    with Session() as s:
        ids = []
        for k in ("c1", "c2"):
            t, _ = ex.create_transfer(s, u(s, "pharmacist.r"), kind="shortage",
                                      item_id=world["al"].id,
                                      counterparty_id=world["fac"]["A"].id, quantity=10,
                                      idempotency_key=k)
            ids.append(t.id)
    results, barrier = [], threading.Barrier(2)

    def run(tid):
        with Session() as s:
            a = u(s, "pharmacist.a")
            barrier.wait()
            try:
                ex.donor_approve(s, a, tid, True)
                results.append("ok")
            except Conflict:
                results.append("conflict")

    th = [threading.Thread(target=run, args=(i,)) for i in ids]
    [x.start() for x in th]
    [x.join() for x in th]
    assert sorted(results) == ["conflict", "ok"]
    with Session() as s:
        b = batch_of(s, world["fac"]["A"], world["al"])[0]
        assert b.quantity_reserved == 10


def test_expiry_rescue_offers_200_end_to_end(db, world):
    a = u(db, "pharmacist.a")
    ors_batch = batch_of(db, world["fac"]["A"], world["ors"])[0]
    res = ex.find_takers(db, a, ors_batch.id)
    assert res["takers"][0]["name"] == FN["B"] and res["takers"][0]["offerable"] == 200
    o = ex.expiry_offer(db, world["fac"]["A"].id, ors_batch, world["fac"]["B"].id)
    assert (o["excess"], o["donor_safe"], o["taker_capacity"], o["offer"]) == (200, 430, 600, 200)
    t, _ = ex.create_transfer(db, a, kind="expiry_rescue", item_id=world["ors"].id,
                              counterparty_id=world["fac"]["B"].id, quantity=200,
                              batch_id=ors_batch.id, idempotency_key="e1")
    ex.donor_approve(db, a, t.id, True)
    assert batch_of(db, world["fac"]["A"], world["ors"])[0].quantity_reserved == 200
    from app.core.errors import Conflict as C
    with pytest.raises(C):
        ex.create_transfer(db, a, kind="expiry_rescue", item_id=world["ors"].id,
                           counterparty_id=world["fac"]["B"].id, quantity=250,
                           batch_id=ors_batch.id, idempotency_key="e2")
