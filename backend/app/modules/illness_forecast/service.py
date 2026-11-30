"""DB layer for illness forecasting: store runs, expose outlook, supply the demand factor."""
from datetime import timedelta
from decimal import Decimal

from sqlalchemy import select

from app.core import clock
from app.core.config import settings
from app.core.errors import Forbidden, NotFound
from app.models import (Facility, FacilityItemSetting, ForecastRun, IllnessWeekly, Item,
                        ItemConditionMap, WeatherWeekly)
from app.modules.illness_forecast import data as sim
from app.modules.illness_forecast import engine

CONDITION = sim.CONDITION
MAX_AGE_DAYS = 14
OUTDATED = "Illness outlook unavailable or outdated. Factor 1 is used."
LABEL = "Simulated data. Shows how the system works, not how accurate it is."


def seed_history(session, key, facility, as_of_week, seed=2026):
    rows = sim.simulate(key, as_of_week, seed=seed)
    for r in rows:
        session.add(WeatherWeekly(facility_id=facility.id, week_start=r["week_start"],
                                  rainfall_mm=r["rainfall_mm"], mean_temp_c=r["mean_temp_c"],
                                  mean_humidity=r["mean_humidity"], source="simulated"))
        session.add(IllnessWeekly(facility_id=facility.id, condition=CONDITION,
                                  week_start=r["week_start"], cases=r["cases"], is_complete=True))


def _frame(session, facility_id, condition, as_of_week):
    ill = {r.week_start: r for r in session.execute(select(IllnessWeekly).where(
        IllnessWeekly.facility_id == facility_id, IllnessWeekly.condition == condition,
        IllnessWeekly.week_start <= as_of_week)).scalars()}
    wx = {r.week_start: r for r in session.execute(select(WeatherWeekly).where(
        WeatherWeekly.facility_id == facility_id, WeatherWeekly.week_start <= as_of_week)).scalars()}
    rows = []
    for wk in sorted(set(ill) | set(wx)):
        i, w = ill.get(wk), wx.get(wk)
        rows.append({"week_start": wk,
                     "cases": (i.cases if i is not None and i.is_complete else None),
                     "rainfall_mm": w.rainfall_mm if w else None,
                     "mean_temp_c": w.mean_temp_c if w else None,
                     "mean_humidity": w.mean_humidity if w else None})
    return engine.make_frame(rows, as_of_week)


def run_forecast(session, facility_id, condition=CONDITION, today=None) -> ForecastRun:
    """Compute from stored history and save a forecast run (same code as the script)."""
    today = today or clock.today()
    as_of = sim.latest_complete_week(today)
    res = engine.compute_run(_frame(session, facility_id, condition, as_of))
    run = ForecastRun(
        facility_id=facility_id, condition=condition,
        as_of_week=(as_of if res["as_of_week"] is None else as_of),
        history_weeks=res["history_weeks"], method=res["method"],
        predictions={k: res[k] for k in ("predictions", "recent_cases", "near_cases", "raw_factor",
                                         "weekly_factors", "highest_week", "pattern",
                                         "limited_history", "note")},
        backtest=res["backtest"] or {}, demand_factor=Decimal(str(res["demand_factor"])),
        factor_capped=res["factor_capped"])
    session.add(run)
    session.commit()
    return run


def fresh_run(session, facility_id, condition=CONDITION, today=None):
    today = today or clock.today()
    as_of = sim.latest_complete_week(today)
    run = session.execute(select(ForecastRun).where(
        ForecastRun.facility_id == facility_id, ForecastRun.condition == condition,
        ForecastRun.as_of_week == as_of).order_by(ForecastRun.created_at.desc())).scalars().first()
    if run is None or clock.now() - run.created_at > timedelta(days=MAX_AGE_DAYS):
        return None
    return run


def ensure_fresh(session, facility_id, condition=CONDITION, today=None):
    """Recompute only when the latest run is missing or outdated (not on every request)."""
    return fresh_run(session, facility_id, condition, today) or run_forecast(
        session, facility_id, condition, today)


def factor_info(session, facility_id, item_id, today=None):
    """-> (factor, run | None, reason). Factor 1 unless enabled, mapped, and the run is fresh."""
    if not settings.illness_forecast_enabled:
        return 1.0, None, "disabled"
    m = session.execute(select(ItemConditionMap).where(ItemConditionMap.item_id == item_id)
                        ).scalar_one_or_none()
    if m is None:
        return 1.0, None, "unmapped"
    run = fresh_run(session, facility_id, m.condition, today)
    if run is None:
        return 1.0, None, "outdated"
    return float(run.demand_factor), run, "ok"


def outlook(session, actor, today=None) -> dict:
    """Own facility only. Raises for roles without a facility."""
    if not actor.facility_id:
        raise Forbidden("No facility.")
    from app.modules.forecasting import service as fc
    today = today or clock.today()
    fac = session.get(Facility, actor.facility_id)
    run = ensure_fresh(session, actor.facility_id, CONDITION, today)
    hist = _history(session, actor.facility_id, run.as_of_week)
    p = run.predictions
    supplies = []
    for m in session.execute(select(ItemConditionMap)).scalars():
        if session.get(FacilityItemSetting, (actor.facility_id, m.item_id)) is None:
            continue
        item = session.get(Item, m.item_id)
        c = fc.compute(session, actor.facility_id, m.item_id, today)
        base = c["base_daily"]
        weekly = []
        for w, pr in zip(p["weekly_factors"], p["predictions"]):
            weekly.append({"h": w["h"], "week_start": pr["week_start"], "factor": w["factor"],
                           "expected_weekly_demand": round(base * 7 * w["factor"], 1)
                           if base is not None else None})
        supplies.append({"item_id": str(m.item_id), "item_name": item.name, "condition": m.condition,
                         "set_by": m.set_by, "base_daily": base, "demand_factor": c["demand_factor"],
                         "need_without_outlook": c["need_without_outlook"], "need_with_outlook": c["need"],
                         "weekly": weekly,
                         "note": "Estimate only. It never orders anything. Assumes demand moves "
                                 "in proportion to cases, which has not been validated."})
    return {
        "facility": fac.name, "condition": CONDITION, "enabled": settings.illness_forecast_enabled,
        "run_id": str(run.id), "as_of_week": str(run.as_of_week), "method": run.method,
        "history_weeks": run.history_weeks, "limited_history": p["limited_history"],
        "predictions": p["predictions"], "highest_week": p["highest_week"],
        "recent_cases": p["recent_cases"], "near_cases": p["near_cases"], "raw_factor": p["raw_factor"],
        "demand_factor": float(run.demand_factor), "factor_capped": run.factor_capped,
        "limits": [engine.FACTOR_MIN, engine.FACTOR_MAX],
        "backtest": {k: v for k, v in (run.backtest or {}).items() if k != "errors"},
        "range_label": "Rough range from past errors, not a confidence guarantee.",
        "pattern": p["pattern"], "history": hist, "supplies": supplies,
        "simulated": True, "label": LABEL,
        "assumption": "Demand for a mapped item is assumed to change in proportion to cases. "
                      "This has not been validated.",
        "future_work": "Swampy areas and mosquito breeding data are not modelled.",
    }


def _history(session, facility_id, as_of_week, weeks=52):
    start = as_of_week - timedelta(days=7 * (weeks - 1))
    ill = {r.week_start: r.cases for r in session.execute(select(IllnessWeekly).where(
        IllnessWeekly.facility_id == facility_id, IllnessWeekly.week_start >= start,
        IllnessWeekly.week_start <= as_of_week, IllnessWeekly.is_complete.is_(True))).scalars()}
    wx = {r.week_start: r.rainfall_mm for r in session.execute(select(WeatherWeekly).where(
        WeatherWeekly.facility_id == facility_id, WeatherWeekly.week_start >= start,
        WeatherWeekly.week_start <= as_of_week)).scalars()}
    return [{"week_start": str(w), "cases": ill.get(w), "rainfall_mm": wx.get(w)}
            for w in sorted(set(ill) | set(wx))]


def illness_tool_result(session, actor) -> dict:
    """Read-only agent tool: forecast numbers only, no user-typed text."""
    o = outlook(session, actor)
    return {"method": o["method"], "limited_history": o["limited_history"],
            "weekly_forecasts": [{"week_start": p["week_start"], "forecast": p["forecast"],
                                  "low": p["low"], "high": p["high"]} for p in o["predictions"]],
            "highest_forecast_week": o["highest_week"], "demand_factor": o["demand_factor"],
            "factor_capped": o["factor_capped"],
            "errors_mae_h1_h2": (o["backtest"].get("method_avg_mae_h1_h2") or {}),
            "forecast_run_id": o["run_id"], "simulated": True}

