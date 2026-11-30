import math
from datetime import date, timedelta

import numpy as np
from scripts.seed import FACILITY_NAMES as FN, ITEM_AL, ITEM_ORS, ITEM_PARA, ITEM_SHARPS
import pandas as pd
import pytest
from sqlalchemy import func, select

from app.core import clock
from app.core.config import settings
from app.models import ForecastRun, Transfer, User
from app.modules.agent import service as ag
from app.modules.exchange import service as ex
from app.modules.forecasting import service as fc
from app.modules.illness_forecast import data as sim
from app.modules.illness_forecast import engine as eng
from app.modules.illness_forecast import service as ill

AS_OF = date(2026, 11, 23)


def frame(key="R", weeks=156, **kw):
    rows = sim.simulate(key, AS_OF, weeks=weeks, **kw)
    return eng.make_frame(rows, AS_OF)


def periodic_frame(weeks=156):
    rng = np.random.default_rng(5)
    starts = [AS_OF - timedelta(days=7 * (weeks - 1 - i)) for i in range(weeks)]
    rows = [{"week_start": s, "cases": int(round(40 + 15 * math.sin(2 * math.pi * s.isocalendar()[1] / 52))),
             "rainfall_mm": float(rng.uniform(0, 120)), "mean_temp_c": float(rng.normal(27, 2)),
             "mean_humidity": float(rng.normal(75, 5))} for s in starts]
    return eng.make_frame(rows, AS_OF)


def u(db, key):
    return db.execute(select(User).where(User.email == f"{key}@medbridge.example")).scalar_one()


# ------------------------------------------------------------ engine (no database)
def test_features_use_no_data_after_origin_week():
    df = frame()
    o = 120
    for h in eng.HORIZONS:
        full = eng.horizon_frame(df, h).iloc[o][eng.FEATURES]
        cut = eng.horizon_frame(df.iloc[: o + 1], h).iloc[o][eng.FEATURES]
        assert np.allclose(full.values.astype(float), cut.values.astype(float))
        future = df.copy()
        future.iloc[o + 1:] = 9999.0                      # wreck everything after the origin
        wrecked = eng.horizon_frame(future, h).iloc[o][eng.FEATURES]
        assert np.allclose(full.values.astype(float), wrecked.values.astype(float))


def test_training_rows_only_use_known_targets_and_test_is_in_time_order(monkeypatch):
    df = frame()
    calls = []
    real = eng._train_rows

    def spy(hf, origin_pos, h):
        tr = real(hf, origin_pos, h)
        if len(tr):
            calls.append((origin_pos, h, tr.index.max() + pd.Timedelta(days=7 * h), df.index[origin_pos]))
        return tr
    monkeypatch.setattr(eng, "_train_rows", spy)
    bt = eng.backtest(df)
    assert calls
    for origin_pos, h, last_target, origin_week in calls:
        assert last_target <= origin_week               # every training target already known
    per_h = {}
    for origin_pos, h, *_ in calls:
        per_h.setdefault(h, []).append(origin_pos)
    for h, seq in per_h.items():
        assert seq == sorted(seq)                       # origins move forward in time, no shuffle
    assert len(set(bt["n_weeks"].values())) == 1        # all methods scored on the same weeks
    assert bt["n_weeks"]["1"] == 26


def test_baseline_chosen_when_it_beats_the_weather_model():
    r = eng.compute_run(periodic_frame())               # purely seasonal series, weather is noise
    assert r["method"] == "seasonal_baseline"
    assert r["backtest"]["method_avg_mae_h1_h2"]["seasonal_baseline"] == 0
    assert "did not beat both baselines" in r["backtest"]["why"]


def test_history_limits_and_missing_weeks():
    assert eng.compute_run(frame(weeks=7))["method"] == "insufficient_data"
    r30 = eng.compute_run(frame(weeks=30))
    assert r30["method"] == "recent_average" and r30["limited_history"] and r30["demand_factor"] == 1.0
    r60 = eng.compute_run(frame(weeks=60))
    assert r60["method"] == "seasonal_baseline" and r60["limited_history"] and r60["backtest"] is None
    r110 = eng.compute_run(frame(weeks=110))
    assert r110["backtest"] is not None and not r110["limited_history"]
    rows = sim.simulate("R", AS_OF, weeks=30)
    rows[-2]["cases"] = None                            # an incomplete week is missing, not zero
    df = eng.make_frame(rows, AS_OF)
    assert pd.isna(df["cases"].iloc[-2])
    assert eng.compute_run(df)["method"] == "insufficient_data"  # required recent value missing, no fallback


def test_predictions_non_negative_and_deterministic():
    a = eng.compute_run(frame())
    b = eng.compute_run(frame())
    assert all(p["forecast"] >= 0 and (p["low"] or 0) >= 0 for p in a["predictions"])
    assert a["method"] == b["method"] and a["demand_factor"] == pytest.approx(b["demand_factor"], abs=1e-6)
    for p, q in zip(a["predictions"], b["predictions"]):
        assert p["forecast"] == pytest.approx(q["forecast"], abs=1e-6)
    assert a["backtest"]["mae"]["weather_model"]["1"] == pytest.approx(b["backtest"]["mae"]["weather_model"]["1"], abs=1e-6)


def test_factor_is_limited_and_low_cases_give_one():
    assert eng.factor_from(5.0, 40) == (2.0, True)
    assert eng.factor_from(0.2, 40) == (0.5, True)
    assert eng.factor_from(1.3, 40) == (1.3, False)
    assert eng.factor_from(3.0, 4) == (1.0, False)       # under 5 recent cases
    assert eng.factor_from(None, 40) == (1.0, False)     # zero denominator
    assert eng.factor_from(float("inf"), 40) == (1.0, False)


# ------------------------------------------------------------ with the database
@pytest.mark.illness
def test_enabled_scenario_numbers_match_stored_factors(db, world):
    R, A, B, al = world["fac"]["R"], world["fac"]["A"], world["fac"]["B"], world["al"]
    runs = {k: db.execute(select(ForecastRun).where(ForecastRun.facility_id == f.id)).scalar_one()
            for k, f in (("R", R), ("A", A), ("B", B))}
    for k, run in runs.items():
        assert 1.15 <= float(run.demand_factor) <= 1.40, (k, run.method, run.demand_factor)
        assert run.method in ("weather_model", "seasonal_baseline", "recent_average")
    r, a, b = (fc.compute(db, f.id, al.id) for f in (R, A, B))
    fr = float(runs["R"].demand_factor)
    assert r["need"] > 80 and r["warning"] is True
    assert r["need"] == math.ceil(r["base_daily"] * fr * 14 - 60) and r["need_without_outlook"] == 80
    assert a["warning"] is False and a["available"] == 200
    assert 0 < a["safe_to_share"] < r["need"]
    assert b["safe_to_share"] >= r["need"]
    fa = float(runs["A"].demand_factor)
    assert a["safe_to_share"] == math.floor(200 - a["base_daily"] * max(1, fa) * 14)
    print("ENABLED", r["need"], a["safe_to_share"], b["safe_to_share"], {k: float(v.demand_factor) for k, v in runs.items()},
          {k: v.method for k, v in runs.items()})


def test_disabled_keeps_the_original_numbers(db, world):
    assert settings.illness_forecast_enabled is False
    r, a, b = (fc.compute(db, world["fac"][k].id, world["al"].id) for k in "RAB")
    assert (r["need"], a["safe_to_share"], b["safe_to_share"]) == (80, 10, 188)
    assert a["available"] == 150 and r["demand_factor"] == 1.0


@pytest.mark.illness
def test_donor_protection_unmapped_and_outdated(db, world):
    A, al, ors = world["fac"]["A"], world["al"], world["ors"]
    run = db.execute(select(ForecastRun).where(ForecastRun.facility_id == A.id)).scalar_one()
    # a falling forecast (factor 0.6) must not lower the donor's protected stock
    run.demand_factor = 0.6
    db.commit()
    a = fc.compute(db, A.id, al.id)
    assert a["daily_forecast"] == pytest.approx(a["base_daily"] * 0.6)      # own view uses the factor
    assert a["protected"] == pytest.approx(a["base_daily"] * 14)             # donor view never lower
    assert a["safe_to_share"] == math.floor(200 - a["base_daily"] * 14)
    # unmapped item is unchanged
    o = fc.compute(db, A.id, ors.id)
    assert o["demand_factor"] == 1.0 and o["daily_forecast"] == pytest.approx(o["base_daily"])
    # an outdated run falls back to factor 1 and says so
    run.demand_factor = 1.3
    run.created_at = clock.now() - timedelta(days=20)
    db.commit()
    old = fc.compute(db, A.id, al.id)
    assert old["demand_factor"] == 1.0 and "unavailable or outdated" in old["illness_note"]
    assert old["need"] == old["need_without_outlook"]


@pytest.mark.illness
def test_one_facility_cannot_read_another_outlook(db, world):
    r = ill.outlook(db, u(db, "pharmacist.r"))
    a = ill.outlook(db, u(db, "pharmacist.a"))
    assert r["facility"] == FN["R"] and a["facility"] == FN["A"]
    assert r["history"] != a["history"] and r["run_id"] != a["run_id"]
    from app.core.errors import Forbidden
    platform = User(full_name="P", email="p@medbridge.example", role="platform_admin", facility_id=None)
    db.add(platform)
    db.commit()
    with pytest.raises(Forbidden):
        ill.outlook(db, platform)
    assert r["simulated"] is True and "Simulated data" in r["label"]


@pytest.mark.illness
def test_agent_uses_outlook_then_donors_and_decline_backup(db, world):
    R = u(db, "pharmacist.r")
    run = ag.run_agent(db, R, "resolve_shortage", world["al"].id, force_rules=True)
    assert [s["tool"] for s in run.steps][:3] == ["get_risks", "get_illness_outlook", "find_donors"]
    risks = run.steps[0]["result"]["shortages"][0]
    assert risks["need_without_illness_adjustment"] == 80 and risks["need"] > 80
    outlook = run.steps[1]["result"]
    assert outlook["simulated"] is True and len(outlook["weekly_forecasts"]) == 4
    t = db.execute(select(Transfer)).scalar_one()
    assert t.donor_facility_id == world["fac"]["B"].id and t.quantity == risks["need"]
    # backup scene: B declines, A offers its safe amount, the rest is uncovered
    ex.decline(db, u(db, "pharmacist.b"), t.id, "no")
    run2 = ag.run_agent(db, R, "resolve_shortage", world["al"].id, force_rules=True)
    a_safe = fc.compute(db, world["fac"]["A"].id, world["al"].id)["safe_to_share"]
    new = db.execute(select(Transfer).where(Transfer.status == "requested")).scalar_one()
    assert new.donor_facility_id == world["fac"]["A"].id and new.quantity == a_safe
    assert run2.summary["uncovered_after_search"] == risks["need"] - a_safe
    # an outlook alone creates nothing: A is not short, so nothing is requested for A
    before = db.scalar(select(func.count()).select_from(Transfer))
    ag.run_agent(db, u(db, "pharmacist.a"), "resolve_shortage", world["al"].id, force_rules=True)
    assert db.scalar(select(func.count()).select_from(Transfer)) == before
