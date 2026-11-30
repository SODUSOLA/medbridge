"""Level 1: the pure projection engine, using the fixed example and edge cases (plan section 10)."""
from datetime import date
from fractions import Fraction

import pytest
from fastapi.testclient import TestClient

from app.core.database import get_db
from app.main import app

from app.modules.stock_plan import engine as e
from app.modules.stock_plan import example as ex

EXPECT = {"low": (144, 380, 524), "expected": (30, 300, 630), "high": (0, 136, 736)}


def _sc():
    return {s["scenario"]: s for s in ex.run()["scenarios"]}


def test_fixed_example_matches_the_plan_table():
    for name, (x, y, order) in EXPECT.items():
        s = _sc()[name]
        c = s["confirmed_only"]
        assert c["unused_by_batch"].get("X", 0) == x, name
        assert c["unused_by_batch"].get("Y", 0) == y, name
        assert c["first_stockout"] == date(2027, 9, 1), name
        assert c["unmet_before_next_delivery"] == 0, name
        assert s["recommended"]["status"] == "ok" and s["recommended"]["quantity"] == order, name


def test_max_early_surplus_is_136_all_from_Y_and_safe_to_remove():
    r = ex.run()
    assert r["max_early_surplus"] == 136
    hi = _sc()["high"]["surplus_by_batch"]
    assert hi == {"X": 0, "Y": 136}
    demand = e.scaled(e.monthly_demand(ex.MONTHLY), e.HIGH)
    cut = [dict(ex.BATCHES[0]), dict(ex.BATCHES[1], qty=700 - 136)]
    res = e.project(ex.START, ex.D1, cut, [], demand)
    assert e.unmet_before(res, ex.D1) == 0


def test_batch_expiring_on_a_day_is_not_usable_that_day_and_delivery_is_usable():
    d = date(2027, 3, 10)
    b = [{"id": "A", "expiry": d, "qty": 100}]
    r = e.project(date(2027, 3, 9), date(2027, 3, 12), b, [], lambda x: Fraction(10))
    day = {x["date"]: x for x in r["days"]}
    assert day[date(2027, 3, 9)]["unmet"] == 0
    assert day[d]["unmet"] == 10 and r["unused"]["A"] == 90           # expired before use on its date
    dv = [{"id": "N", "date": d, "qty": 10, "expiry": date(2028, 1, 1)}]
    r2 = e.project(date(2027, 3, 9), date(2027, 3, 12), b, dv, lambda x: Fraction(10))
    assert {x["date"]: x for x in r2["days"]}[d]["unmet"] == 0         # delivery usable the same day


def test_expiry_at_end_date_applies_before_reading_stock_and_delivery_at_end_not_added():
    b = [{"id": "A", "expiry": date(2027, 4, 1), "qty": 50}]
    dv = [{"id": "N", "date": date(2027, 4, 1), "qty": 999, "expiry": date(2028, 1, 1)}]
    r = e.project(date(2027, 3, 30), date(2027, 4, 1), b, dv, lambda x: Fraction(1))
    assert r["stock_at_end"] == 0 and r["unused"]["A"] == 48


def test_unmet_demand_is_lost_not_carried():
    r = e.project(date(2027, 1, 1), date(2027, 1, 4), [{"id": "A", "expiry": None, "qty": 5}], [],
                  lambda x: Fraction(4))
    assert [x["unmet"] for x in r["days"]] == [0, 3, 4] and r["first_stockout"] == date(2027, 1, 2)


def test_early_gap_is_reported_and_not_hidden_by_the_d1_order():
    b = [{"id": "A", "expiry": date(2027, 12, 1), "qty": 100}]
    d1, d2 = date(2027, 3, 1), date(2027, 6, 1)
    s = e.scenario("expected", Fraction(1), date(2027, 1, 1), d1, d2, b, [], None, date(2028, 1, 1),
                   lambda d: Fraction(5), 0, supplier_lead_days=14, resupply_lead_days=7, today=date(2027, 1, 1))
    assert s["early_gap_units"] > 0 and s["confirmed_only"]["first_stockout"] < d1
    assert s["action_by_date"] == s["confirmed_only"]["first_stockout"] - __import__("datetime").timedelta(days=7)
    assert s["recommended"]["status"] == "ok"        # the order itself still covers D1..D2


def test_new_stock_with_short_shelf_life_is_not_feasible():
    b = [{"id": "A", "expiry": date(2027, 12, 1), "qty": 1000}]
    r = e.recommend_order(date(2027, 1, 1), date(2027, 2, 1), date(2027, 6, 1), b, [],
                          lambda d: Fraction(10), date(2027, 3, 1), 100)    # new stock dies before D2
    assert r["status"] == "not_feasible" and r["quantity"] is None and "expire" in r["reason"]


def test_past_order_by_date_is_flagged_urgent():
    s = e.scenario("expected", Fraction(1), ex.START, ex.D1, ex.D2, ex.BATCHES, [], None, ex.NEW_EXPIRY,
                   e.monthly_demand(ex.MONTHLY), 100, supplier_lead_days=200, today=ex.START)
    assert s["order_by_date"] < ex.START and s["order_by_urgent"] is True


def test_planned_delivery_changes_only_the_with_plan_case():
    plain = _sc()["expected"]
    s = e.scenario("expected", Fraction(1), ex.START, ex.D1, ex.D2, ex.BATCHES, [], 700, ex.NEW_EXPIRY,
                   e.monthly_demand(ex.MONTHLY), 100)
    assert s["confirmed_only"] == plain["confirmed_only"]
    assert s["with_plan"]["stock_at_following_delivery"] > s["confirmed_only"]["stock_at_following_delivery"]
    assert s["with_plan"]["label"].startswith("Unconfirmed")
    assert s["surplus_by_batch"] == plain["surplus_by_batch"]       # unconfirmed stock never raises surplus


def test_confirmed_order_counts_once_and_projection_is_pure():
    conf = [{"id": "C", "date": date(2027, 7, 1), "qty": 300, "expiry": date(2028, 6, 1)}]
    a = e.scenario("expected", Fraction(1), ex.START, ex.D1, ex.D2, ex.BATCHES, conf, None, ex.NEW_EXPIRY,
                   e.monthly_demand(ex.MONTHLY), 100)
    assert a["recommended"]["quantity"] == 630 - 300
    assert ex.BATCHES[0]["qty"] == 600 and ex.BATCHES[1]["qty"] == 700   # inputs untouched


@pytest.fixture()
def client(Session):
    def override():
        with Session() as s:
            yield s
    app.dependency_overrides[get_db] = override
    yield TestClient(app)
    app.dependency_overrides.clear()


def test_example_endpoint_is_read_only_and_matches_table(client, db):
    from sqlalchemy import text
    before = {t: db.execute(text(f"select count(*) from {t}")).scalar()
              for t in ("batches", "transfers", "stock_movements", "audit_events", "incoming_supplies")}
    r = client.get("/api/v1/stock-plan/example", headers={"X-Demo-User": "pharmacist.r@medbridge.example"})
    assert r.status_code == 200
    j = r.json()
    assert j["fixed_example"] and j["simulated"] and "not your hospital" in j["banner"]
    assert {s["scenario"]: s["recommended"]["quantity"] for s in j["scenarios"]} == {"low": 524, "expected": 630, "high": 736}
    assert j["max_early_surplus"] == 136
    after = {t: db.execute(text(f"select count(*) from {t}")).scalar() for t in before}
    assert before == after
    assert client.get("/api/v1/stock-plan/example").status_code in (401, 403)
