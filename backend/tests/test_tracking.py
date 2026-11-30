from datetime import timedelta

import pytest
from sqlalchemy import func, select

from app.core import clock
from app.core.errors import Conflict, Forbidden, Invalid, NotFound
from app.models import Batch, StockMovement, Transfer, TransferEvent, User
from app.modules.exchange import service as ex


def u(db, key):
    return db.execute(select(User).where(User.email == f"{key}@medbridge.example")).scalar_one()


def accepted(db, w):
    t, _ = ex.create_transfer(db, u(db, "pharmacist.r"), kind="shortage", item_id=w["al"].id,
                              counterparty_id=w["fac"]["B"].id, quantity=80, idempotency_key="t1")
    ex.donor_approve(db, u(db, "pharmacist.b"), t.id, True)
    ex.accept(db, u(db, "pharmacist.r"), t.id)
    return t


def events(db, t, typ=None):
    q = select(func.count()).select_from(TransferEvent).where(TransferEvent.transfer_id == t.id)
    if typ:
        q = q.where(TransferEvent.event_type == typ)
    return db.scalar(q)


def moves(db):
    return db.scalar(select(func.count()).select_from(StockMovement))


def test_step_order_enforced(db, world):
    t = accepted(db, world)
    b, r = u(db, "pharmacist.b"), u(db, "pharmacist.r")
    with pytest.raises(Conflict):
        ex.mark_ready(db, b, t.id)                     # must prepare first
    with pytest.raises(Conflict):
        ex.dispatch(db, b, t.id, True)                 # must be ready for pickup
    ex.mark_preparing(db, b, t.id)
    with pytest.raises(Conflict):
        ex.dispatch(db, b, t.id, True)                 # still only preparing
    ex.mark_ready(db, b, t.id)
    ex.dispatch(db, b, t.id, True)
    with pytest.raises(Conflict):
        ex.receive(db, r, t.id, True)                  # arrival not recorded
    with pytest.raises(Conflict):
        ex.reject_receipt(db, r, t.id, "x")
    ex.mark_arrived(db, r, t.id)
    assert ex.receive(db, r, t.id, True).status == "received"


def test_wrong_role_and_facility(db, world):
    t = accepted(db, world)
    r, b = u(db, "pharmacist.r"), u(db, "pharmacist.b")
    with pytest.raises(Forbidden):
        ex.mark_preparing(db, r, t.id)                 # receiver cannot pack
    with pytest.raises(Forbidden):
        ex.mark_preparing(db, u(db, "admin.r"), t.id)  # wrong role
    ex.mark_preparing(db, b, t.id)
    ex.mark_ready(db, b, t.id)
    ex.dispatch(db, b, t.id, True)
    with pytest.raises(Forbidden):
        ex.mark_arrived(db, b, t.id)                   # donor cannot mark arrival
    with pytest.raises(Forbidden):
        ex.update_delay(db, r, t.id, "late")           # receiver cannot post delays


def test_third_facility_cannot_see_or_act(db, world):
    t = accepted(db, world)
    a = u(db, "pharmacist.a")
    for fn in (lambda: ex.load(db, a, t.id), lambda: ex.mark_preparing(db, a, t.id),
               lambda: ex.report_problem(db, a, t.id, "x")):
        with pytest.raises(NotFound):
            fn()
    assert all(x["id"] != str(t.id) for x in ex.list_transfers(db, a))


def test_repeated_clicks_make_no_duplicate_events(db, world):
    t = accepted(db, world)
    b, r = u(db, "pharmacist.b"), u(db, "pharmacist.r")
    for _ in range(3):
        ex.mark_preparing(db, b, t.id)
    for _ in range(3):
        ex.mark_ready(db, b, t.id)
    for _ in range(3):
        ex.dispatch(db, b, t.id, True)
    for _ in range(3):
        ex.mark_arrived(db, r, t.id)
    for _ in range(3):
        ex.receive(db, r, t.id, True)
    for typ in ("preparing", "ready_for_pickup", "dispatched", "arrived", "received"):
        assert events(db, t, typ) == 1, typ


def test_stage_updates_never_move_stock(db, world):
    t = accepted(db, world)
    b, r = u(db, "pharmacist.b"), u(db, "pharmacist.r")
    before = moves(db)
    snap = lambda: [(x.quantity_on_hand, x.quantity_reserved) for x in db.execute(
        select(Batch).order_by(Batch.id)).scalars()]
    s0 = snap()
    ex.mark_preparing(db, b, t.id)
    ex.mark_ready(db, b, t.id)
    ex.report_problem(db, r, t.id, "Please confirm packaging")
    assert moves(db) == before and snap() == s0
    ex.dispatch(db, b, t.id, True)
    s1, m1 = snap(), moves(db)
    ex.update_delay(db, b, t.id, "Vehicle delayed", clock.now() + timedelta(hours=3))
    ex.mark_arrived(db, r, t.id)
    assert snap() == s1 and moves(db) == m1


def test_cancel_during_packing_releases_once(db, world):
    t = accepted(db, world)
    b, r = u(db, "pharmacist.b"), u(db, "pharmacist.r")
    ex.mark_preparing(db, b, t.id)
    ex.cancel(db, r, t.id, "no longer needed")
    ex.cancel(db, r, t.id, "again")
    bb = db.execute(select(Batch).where(Batch.batch_number == "AL-B-001")).scalar_one()
    assert bb.quantity_reserved == 0 and bb.quantity_on_hand == 300
    assert db.scalar(select(func.count()).select_from(StockMovement)
                     .where(StockMovement.type == "release")) == 1
    assert events(db, t, "cancelled") == 1
    with pytest.raises(Conflict):
        ex.mark_ready(db, b, t.id)
    v = ex.view(db, b, t)
    assert v["terminal"]["key"] == "cancelled"
    assert [s["state"] for s in v["steps"] if s["key"] in ("ready_for_pickup", "dispatched", "received")] \
        == ["not_reached"] * 3                         # later steps never shown as completed


def test_overdue_display_without_claiming_loss(db, world):
    t = accepted(db, world)
    b, r = u(db, "pharmacist.b"), u(db, "pharmacist.r")
    prepare = (ex.mark_preparing, ex.mark_ready)
    for f in prepare:
        f(db, b, t.id)
    with pytest.raises(Invalid):
        ex.dispatch(db, b, t.id, True, clock.now() - timedelta(hours=1))   # past ETA rejected
    ex.dispatch(db, b, t.id, True, clock.now() + timedelta(hours=2))
    assert ex.view(db, r, t)["overdue"] is False
    t.expected_arrival = clock.now() - timedelta(minutes=5)
    db.commit()
    v = ex.view(db, r, t)
    assert v["overdue"] is True and "lost" not in v["overdue_note"].lower()
    ex.mark_arrived(db, r, t.id)
    assert ex.view(db, r, t)["overdue"] is False


def test_problem_reports_and_next_actions(db, world):
    t = accepted(db, world)
    b, r = u(db, "pharmacist.b"), u(db, "pharmacist.r")
    ex.report_problem(db, r, t.id, "Wrong strength on label")
    ex.report_problem(db, b, t.id, "Checking")
    assert events(db, t, "problem_reported") == 2 and t.status == "accepted"
    assert ex.view(db, b, t)["next_actions"] == ["mark_preparing", "cancel", "report_problem"]
    assert ex.view(db, r, t)["next_actions"] == ["cancel", "report_problem"]
    assert ex.view(db, u(db, "admin.r"), t)["next_actions"] == []
    ex.cancel(db, r, t.id, "x")
    with pytest.raises(Conflict):
        ex.report_problem(db, r, t.id, "late")


def test_timeline_current_step_and_events_in_same_transaction(db, world):
    t = accepted(db, world)
    v = ex.view(db, u(db, "pharmacist.r"), t)
    states = {s["key"]: s["state"] for s in v["steps"]}
    assert states["accepted"] == "done" and states["preparing"] == "current"
    assert states["received"] == "upcoming"
    assert [e["event_type"] for e in v["events"]] == ["requested", "donor_approved", "accepted"]
    assert "not live GPS" in v["tracking_label"]
