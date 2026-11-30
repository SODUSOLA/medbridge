from scripts.seed import FACILITY_NAMES as FN, ITEM_AL, ITEM_ORS, ITEM_PARA, ITEM_SHARPS
from datetime import timedelta

from app.core import clock
from app.models import Batch, DispensingRecord
from app.modules.forecasting import service as fc


def test_R_needs_80(db, world):
    r = fc.compute(db, world["fac"]["R"].id, world["al"].id)
    assert r["available"] == 60 and r["daily_forecast"] == 10
    assert r["days_of_cover"] == 6 and r["warning"] is True
    assert r["need"] == 80 and r["remaining_to_request"] == 80


def test_A_safe_10(db, world):
    r = fc.compute(db, world["fac"]["A"].id, world["al"].id)
    assert r["safe_to_share"] == 10 and r["offerable"] == 10 and r["warning"] is False


def test_B_safe_188(db, world):
    r = fc.compute(db, world["fac"]["B"].id, world["al"].id)
    assert r["safe_to_share"] == 188 and r["offerable"] == 188


def test_ors_A_safe_430(db, world):
    r = fc.compute(db, world["fac"]["A"].id, world["ors"].id)
    assert r["safe_to_share"] == 430


def test_stockout_days_excluded(db, world):
    R, al = world["fac"]["R"], world["al"]
    recs = db.query(DispensingRecord).filter_by(facility_id=R.id, item_id=al.id).all()
    for rec in recs[:10]:  # 10 stockout days with zero dispensed
        rec.stocked_out, rec.quantity = True, 0
    db.commit()
    f, n, status = fc.daily_forecast(db, R.id, al.id)
    assert f == 10 and n == 18 and status == "ok"  # zeros were not averaged in


def test_under_14_records_insufficient(db, world):
    R, al = world["fac"]["R"], world["al"]
    for rec in db.query(DispensingRecord).filter_by(facility_id=R.id, item_id=al.id).all()[:15]:
        db.delete(rec)
    db.commit()
    r = fc.compute(db, R.id, al.id)
    assert r["status"] == "insufficient_data" and r["daily_forecast"] is None
    assert r["is_donor"] is False and r["offerable"] == 0


def test_expired_recalled_not_counted_or_offered(db, world):
    R = world["fac"]["R"]
    para = world["items"][ITEM_PARA]
    from app.models import FacilityItemSetting, DispensingRecord as D
    db.add(FacilityItemSetting(facility_id=R.id, item_id=para.id, lead_time_days=1, safety_days=1))
    for d in range(1, 29):
        db.add(D(facility_id=R.id, item_id=para.id, record_date=clock.today() - timedelta(days=d), quantity=1))
    db.commit()
    r = fc.compute(db, R.id, para.id)
    assert r["usable"] == 0 and r["offerable"] == 0  # expired + recalled batches excluded
