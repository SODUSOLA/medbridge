import pytest
from sqlalchemy import select

from app.core.errors import Conflict, Forbidden, Invalid
from app.models import Batch, Handler, User
from app.modules.disposition import service as ds
from app.modules.exchange import service as ex


def u(db, key):
    return db.execute(select(User).where(User.email == f"{key}@medbridge.example")).scalar_one()


F = dict(expired=False, recalled=False, contamination="no", packaging_condition="sealed",
         hazardous="no", unused=True, expiry_known_future=True)


@pytest.mark.parametrize("cat,over,code,sug", [
    ("medicine", dict(contamination="yes"), "D1", "regulated_disposal"),
    ("medicine", dict(recalled=True), "D2", "quarantine"),
    ("medicine", dict(expired=True), "D3", "regulated_disposal"),
    ("medicine", dict(contamination="unknown"), "D4", "quarantine"),
    ("medicine", dict(packaging_condition="damaged"), "D4", "quarantine"),
    ("gloves", dict(packaging_condition="opened"), "D5", "regulated_disposal"),
    ("medicine", dict(), "D6", "reuse"),
    ("packaging", dict(), "D7", "recycle"),
    ("lab_plastic", dict(packaging_condition="opened"), "D7", "recycle"),
    ("medicine", dict(unused=False), "D8", "quarantine"),
    ("packaging", dict(hazardous="unknown"), "D8", "quarantine"),
])
def test_rules_D1_to_D8(cat, over, code, sug):
    c = ds.classify(cat, {**F, **over})
    assert c["rule_code"] == code and c["suggested_route"] == sug


def test_first_match_wins():
    c = ds.classify("medicine", {**F, "contamination": "yes", "expired": True, "recalled": True})
    assert c["rule_code"] == "D1"


def test_expired_batch_to_disposal_with_handover(db, world):
    R = world["fac"]["R"]
    b = db.execute(select(Batch).where(Batch.batch_number == "PCM-0412-R")).scalar_one()
    officer = u(db, "waste.r")
    r = ds.flag(db, officer, batch_id=b.id, contamination="no")
    assert r.rule_code == "D3" and b.status == "quarantined"
    with pytest.raises(Invalid):
        ds.confirm(db, officer, r.id, "reuse")             # disallowed route rejected
    with pytest.raises(Invalid):
        ds.confirm(db, officer, r.id, "recycle")
    with pytest.raises(Forbidden):
        ds.confirm(db, u(db, "admin.r"), r.id, "regulated_disposal")  # admins cannot; officer or pharmacist only
    ds.confirm(db, officer, r.id, "regulated_disposal")
    recycler = db.execute(select(Handler).where(Handler.type == "recycler")).scalar_one()
    disposal = db.execute(select(Handler).where(Handler.type == "disposal")).scalar_one()
    with pytest.raises(Invalid):
        ds.handover(db, officer, r.id, recycler.id)        # handler type must match
    ds.handover(db, officer, r.id, disposal.id)
    db.refresh(b)
    assert b.quantity_on_hand == 0 and b.status == "disposed"
    with pytest.raises(Invalid):
        ds.close(db, officer, r.id, " ")
    assert ds.close(db, officer, r.id, "SIM-CERT-001").status == "closed"
    assert "not a real company" in disposal.name


def test_changing_suggestion_needs_reason_and_reserved_rejected(db, world):
    b = db.execute(select(Batch).where(Batch.batch_number == "PCM-0587-R")).scalar_one()
    officer = u(db, "waste.r")
    r = ds.flag(db, officer, batch_id=b.id)
    assert r.rule_code == "D2"
    with pytest.raises(Invalid):
        ds.confirm(db, officer, r.id, "regulated_disposal")  # differs from suggested, no reason
    ds.confirm(db, officer, r.id, "regulated_disposal", "recall notice says destroy")
    # reserved stock cannot be flagged
    t, _ = ex.create_transfer(db, u(db, "pharmacist.r"), kind="shortage", item_id=world["al"].id,
                              counterparty_id=world["fac"]["B"].id, quantity=80, idempotency_key="z")
    ex.donor_approve(db, u(db, "pharmacist.b"), t.id, True)
    bb = db.execute(select(Batch).where(Batch.batch_number == "AL-B-001")).scalar_one()
    from app.core.errors import NotFound
    with pytest.raises(NotFound):
        ds.flag(db, u(db, "pharmacist.r"), batch_id=bb.id)    # another facility's batch: 404
    with pytest.raises(Conflict):
        ds.flag(db, u(db, "pharmacist.b"), batch_id=bb.id)


def test_quarantine_reassess_and_reuse_restores(db, world):
    from datetime import timedelta
    from app.core import clock
    b = db.execute(select(Batch).where(Batch.batch_number == "AL-R-001")).scalar_one()
    officer = u(db, "waste.r")
    r = ds.flag(db, officer, batch_id=b.id, contamination="unknown")
    assert r.rule_code == "D4"
    ds.confirm(db, officer, r.id, "quarantine")
    assert b.status == "quarantined"
    # reassess after inspection: facts recorded on the record are unchanged, so reuse is not
    # allowed by D4; only quarantine/disposal. Reuse is possible only from a D6 record.
    with pytest.raises(Invalid):
        ds.confirm(db, officer, r.id, "reuse")
    r2 = ds.flag(db, officer, description="Clean cardboard", category="packaging", quantity=3,
                 contamination="no", hazardous="no", packaging_condition="opened")
    assert r2.rule_code == "D7" and r2.batch_id is None
    assert ds.confirm(db, officer, r2.id, "recycle").status == "confirmed"
    # a D6 batch confirmed for reuse becomes available again (R's own batch, waste officer R)
    b.status = "available"
    db.commit()
    b2 = db.execute(select(Batch).where(Batch.batch_number == "AL-R-001")).scalar_one()
    r1 = db.get(type(r), r.id)
    r1.status = "closed"
    db.commit()
    r3 = ds.flag(db, officer, batch_id=b2.id, contamination="no", unused=True)
    assert r3.rule_code == "D6" and b2.status == "quarantined"
    ds.confirm(db, officer, r3.id, "reuse")
    assert b2.status == "available"
