"""Database layer for the stock plan. READS ONLY, except save_schedule (one pharmacist-owned row).
Demand forecast = section 5 of the upgrade plan; projection = engine.project (pure)."""
from datetime import date, timedelta
from fractions import Fraction

from sqlalchemy import select

from app.core import clock
from app.core.errors import Forbidden, Invalid, NotFound
from app.models import (Batch, FacilityItemSetting, IllnessWeekly, IncomingSupply, Item,
                        ItemConditionMap, RestockSchedule)
from app.modules.audit import service as audit
from app.modules.forecasting import service as fc
from app.modules.illness_forecast import data as sim
from app.modules.illness_forecast import service as ill
from app.modules.inventory import service as inv
from app.modules.stock_plan import engine as eng

FACTOR_MIN, FACTOR_MAX = Fraction(1, 2), Fraction(2)
SCENARIOS = (("low", eng.LOW), ("expected", Fraction(1)), ("high", eng.HIGH))


def _pharm(actor):
    if actor.role != "pharmacist" or not actor.is_active or not actor.facility_id:
        raise Forbidden("Only a pharmacist at a facility can do this.")


def _woy(d: date) -> int:
    return min(d.isocalendar()[1], 52)          # ISO week 53 is folded into 52


def _neighbours(w: int):
    return ((w - 2) % 52 + 1, w, w % 52 + 1)    # wraps 52 -> 1


def seasonal_pattern(history: dict, t: date) -> dict:
    """S(w) = mean cases for week-of-year w and its two neighbours, using ONLY weeks <= t."""
    by = {}
    for wk, c in history.items():
        if wk <= t and c is not None:
            by.setdefault(_woy(wk), []).append(c)
    out = {}
    for w in range(1, 53):
        vals = [c for n in _neighbours(w) for c in by.get(n, [])]
        if vals:
            out[w] = Fraction(sum(vals), len(vals))
    return out


def _clip(f):
    capped = f < FACTOR_MIN or f > FACTOR_MAX
    return min(max(f, FACTOR_MIN), FACTOR_MAX), capped


def build_factors(session, facility_id, item_id, today, horizon_end):
    """-> (callable(date)->factor, methods list, notes list). Malaria-mapped items only; others 1."""
    m = session.execute(select(ItemConditionMap).where(ItemConditionMap.item_id == item_id)).scalar_one_or_none()
    if m is None:
        return (lambda d: Fraction(1)), [{"period": "all", "method": "recent average, not seasonal"}], []
    t = sim.latest_complete_week(today)
    run = ill.fresh_run(session, facility_id, m.condition, today)
    hist = {r.week_start: r.cases for r in session.execute(select(IllnessWeekly).where(
        IllnessWeekly.facility_id == facility_id, IllnessWeekly.condition == m.condition,
        IllnessWeekly.is_complete.is_(True), IllnessWeekly.week_start <= t)).scalars()}
    weeks_hist = len(hist)
    last4 = [hist.get(t - timedelta(days=7 * i)) for i in range(4)]
    Rv = Fraction(sum(last4), 4) if all(x is not None for x in last4) else None
    notes, factors = [], {}
    first = t + timedelta(days=7)               # the week containing today is h = 1
    # weeks 1..4: existing forecast / R
    if run is not None and Rv is not None and Rv >= 5:
        for i, pr in enumerate(run.predictions["predictions"][:4]):
            f, capped = _clip(Fraction(str(pr["forecast"])) / Rv)
            factors[first + timedelta(days=7 * i)] = f
            if capped:
                notes.append(f"Week {i + 1} factor limited to 0.5-2.0.")
    elif run is None:
        notes.append("Illness forecast missing or outdated: factor 1 for weeks 1-4.")
    elif Rv is not None and Rv < 5:
        notes.append("Recent cases under 5: factor 1.")
    else:
        notes.append("Recent weeks missing: factor 1 for weeks 1-4.")
    methods = [{"period": "weeks 1-4", "method": "existing illness forecast / recent weekly cases"}]
    # week 5 onwards: seasonal pattern, only if enough history
    S = seasonal_pattern(hist, t) if weeks_hist >= 52 else {}
    ref = None
    if S and Rv is not None:
        refs = [S.get(_woy(t - timedelta(days=7 * i))) for i in range(4)]
        ref = Fraction(sum(refs), 4) if all(x is not None for x in refs) else None
    if weeks_hist >= 104:
        methods.append({"period": "week 5 onwards", "method": "seasonal pattern, less certain"})
    elif weeks_hist >= 52:
        methods.append({"period": "week 5 onwards", "method": "seasonal pattern, limited history, less certain"})
        notes.append("Limited history (52-103 weeks).")
    else:
        methods.append({"period": "week 5 onwards", "method": "no seasonal forecast (factor 1)"})
        notes.append("Under 52 weeks of history: no seasonal forecast.")

    def factor(d: date) -> Fraction:
        wk = d - timedelta(days=d.weekday())
        if wk in factors:
            return factors[wk]
        if wk < first + timedelta(days=28):      # weeks 1-4 but no forecast available
            return Fraction(1)
        if not S or not ref:
            return Fraction(1)
        s = S.get(_woy(wk))
        if s is None:
            return Fraction(1)
        f, _ = _clip(s / ref)
        return f
    return factor, methods, notes


def get_schedule(session, facility_id, item_id):
    return session.execute(select(RestockSchedule).where(
        RestockSchedule.facility_id == facility_id, RestockSchedule.item_id == item_id)).scalar_one_or_none()


def save_schedule(session, actor, item_id, *, next_delivery_date, following_delivery_date, supplier_name=None,
                  supplier_lead_days=0, assumed_shelf_life_days, planned_quantity=None):
    _pharm(actor)
    if session.get(FacilityItemSetting, (actor.facility_id, item_id)) is None:
        raise Invalid("This item is not set up for your facility.")
    if following_delivery_date <= next_delivery_date:
        raise Invalid("The following delivery must be after the next delivery.")
    if supplier_lead_days is None or supplier_lead_days < 0:
        raise Invalid("Supplier lead time cannot be negative.")
    if assumed_shelf_life_days is None or assumed_shelf_life_days <= 0:
        raise Invalid("Assumed shelf life must be positive.")
    if planned_quantity is not None and planned_quantity < 0:
        raise Invalid("Planned quantity cannot be negative.")
    r = get_schedule(session, actor.facility_id, item_id)
    if r is None:
        r = RestockSchedule(facility_id=actor.facility_id, item_id=item_id)
        session.add(r)
    r.next_delivery_date, r.following_delivery_date = next_delivery_date, following_delivery_date
    r.supplier_name = (supplier_name or "").strip()[:120] or None
    r.supplier_lead_days, r.assumed_shelf_life_days = supplier_lead_days, assumed_shelf_life_days
    r.planned_quantity, r.updated_by = planned_quantity, actor.id
    r.updated_at = clock.now()
    session.flush()
    audit.record(session, actor, "stock_plan.schedule_saved", "restock_schedule", r.id,
                 {"item_id": str(item_id), "next": str(next_delivery_date), "following": str(following_delivery_date)})
    session.commit()
    return r


def _cannot(reason, extra=None):
    return {"status": "cannot_estimate", "reasons": [reason], "simulated": True, **(extra or {})}


def _context(session, facility_id, item_id, today):
    """Everything the projection needs for one facility and item. Read-only.
    Returns {"cannot": reason, ...} when no estimate can be made, else the full context."""
    item = session.get(Item, item_id)
    if item is None:
        raise NotFound("Item not found.")
    st = session.get(FacilityItemSetting, (facility_id, item_id))
    if st is None:
        return {"cannot": "This item is not set up for your facility."}
    sch = get_schedule(session, facility_id, item_id)
    base_d, n, status = fc.base_daily_forecast(session, facility_id, item_id, today)
    ctx = {"item": item, "st": st, "sch": sch, "schedule_view": _sched_view(sch)}
    if base_d is None:
        return {**ctx, "cannot": "Not enough dispensing data (under 14 usable days)."}
    if sch is None:
        return {**ctx, "cannot": "No restock schedule entered for this item."}
    d1, d2 = sch.next_delivery_date, sch.following_delivery_date
    if d1 < today or d2 < today:
        return {**ctx, "cannot": "Schedule outdated: a delivery date is in the past. Update it.", "outdated": True}
    horizon_end = d2 + timedelta(days=st.safety_days)
    cap = today + timedelta(days=eng.MAX_HORIZON_DAYS)
    factor, methods, notes = build_factors(session, facility_id, item_id, today, horizon_end)
    base = Fraction(str(base_d))

    def demand(d):
        return base * factor(d)
    batches = []
    for b in session.execute(select(Batch).where(Batch.facility_id == facility_id, Batch.item_id == item_id,
                                                 Batch.status == "available")).scalars():
        q = b.quantity_on_hand - b.quantity_reserved
        if q > 0 and not inv.is_expired(b, today):
            batches.append({"id": str(b.id), "label": f"Batch {b.batch_number or str(b.id)[:6]}",
                            "expiry": b.expiry_date, "qty": q})
    confirmed, skipped, assumed = [], [], []
    for o in session.execute(select(IncomingSupply).where(
            IncomingSupply.facility_id == facility_id, IncomingSupply.item_id == item_id,
            IncomingSupply.status == "confirmed")).scalars():
        if o.expected_date < today:
            skipped.append(f"Order of {o.quantity} is overdue and not counted.")
            continue
        exp = o.expiry_date
        if exp is None:
            exp = o.expected_date + timedelta(days=sch.assumed_shelf_life_days)
            assumed.append(str(o.id))
        confirmed.append({"id": f"ORD-{o.id}", "date": o.expected_date, "qty": o.quantity, "expiry": exp,
                          "assumed_expiry": o.expiry_date is None})
    return {**ctx, "today": today, "d1": d1, "d2": d2, "horizon_end": horizon_end, "cap": cap,
            "over": horizon_end > cap, "demand": demand, "methods": methods, "notes": notes,
            "batches": batches, "confirmed": confirmed, "skipped": skipped, "assumed": assumed}


def plan(session, actor, item_id, today=None) -> dict:
    """Own facility only. Read-only."""
    if not actor.facility_id:
        raise Forbidden("No facility.")
    today = today or clock.today()
    c = _context(session, actor.facility_id, item_id, today)
    item = c.get("item")
    head = {"item_id": str(item_id), "item_name": item.name if item else None, "simulated": True,
            "schedule": c.get("schedule_view"), "connected": True}
    if "cannot" in c:
        return {**head, **_cannot(c["cannot"], {"schedule_outdated": True} if c.get("outdated") else None)}
    sch, st, d1, d2 = c["sch"], c["st"], c["d1"], c["d2"]
    demand, batches, confirmed = c["demand"], c["batches"], c["confirmed"]
    # a confirmed order on the scheduled date replaces the planned quantity up to its amount
    on_d1 = sum(x["qty"] for x in confirmed if x["date"] == d1)
    planned = max(0, (sch.planned_quantity or 0) - on_d1) or None
    new_expiry = d1 + timedelta(days=sch.assumed_shelf_life_days)
    out = {**head, "start": today, "next_delivery": d1, "following_delivery": d2, "new_stock_expiry": new_expiry,
           "supplier_name": sch.supplier_name, "supplier_lead_days": sch.supplier_lead_days,
           "batches": [{"id": b["id"], "label": b["label"], "expiry": b["expiry"], "quantity": b["qty"]}
                       for b in batches],
           "method_notes": [f"{m['period']}: {m['method']}" for m in c["methods"]] + c["notes"] + c["skipped"] +
                           ([f"{len(c['assumed'])} order(s) use an assumed expiry (expected date + {sch.assumed_shelf_life_days} days)."]
                            if c["assumed"] else []),
           "assumptions": ASSUMPTIONS}
    safety_units = sum((demand(d2 + timedelta(days=i)) for i in range(st.safety_days)), Fraction(0))
    out["safety_units"] = ceil_int(safety_units)
    if c["over"]:
        horizon = min(d2, c["cap"])
        res = eng.project(today, horizon, batches, [x for x in confirmed if x["date"] < horizon], demand)
        out.update(status="cannot_estimate",
                   reasons=["The following delivery plus safety days is more than 365 days away. "
                            "No order estimate; projection shown only up to 365 days."],
                   projection_only={"until": str(horizon), "first_stockout": res["first_stockout"],
                                    "unused_by_batch": {k: round(float(v)) for k, v in res["unused"].items()},
                                    "monthly": eng.monthly(res)},
                   scenarios=[], max_early_surplus=0)
        return out
    scens = [eng.scenario(name, mult, today, d1, d2, batches, confirmed, planned, new_expiry, demand,
                          safety_units, sch.supplier_lead_days, st.lead_time_days, today)
             for name, mult in SCENARIOS]
    hi = next(s for s in scens if s["scenario"] == "high")
    out.update(status=("not_feasible" if any(s["recommended"]["status"] == "not_feasible" for s in scens) else "ok"),
               reasons=[s["recommended"]["reason"] for s in scens if s["recommended"]["reason"]] or [],
               scenarios=scens, max_early_surplus=sum(hi["surplus_by_batch"].values()))
    return out


# ---------------------------------------------------------------- Level 3: connection to other screens
def long_range(session, facility_id, item_id, today=None):
    """-> {"state": "none" | "unavailable" | "ok", ...}.
    none: no restock schedule (existing rules apply unchanged, labelled).
    unavailable: a schedule exists but no projection can be made (insufficient data, outdated, over 365 days).
    ok: a projection exists; carries what the other modules need. Read-only."""
    today = today or clock.today()
    sch = get_schedule(session, facility_id, item_id)
    if sch is None:
        return {"state": "none"}
    c = _context(session, facility_id, item_id, today)
    if "cannot" in c or c["over"]:
        return {"state": "unavailable", "reason": c.get("cannot") or "Horizon over 365 days."}
    window_end = min([x["date"] for x in c["confirmed"]], default=c["horizon_end"])
    window_end = max(window_end, today + timedelta(days=1))
    return {"state": "ok", "ctx": c, "window_end": window_end}


def _scen(mult):
    return dict(SCENARIOS)[mult]


def unused_by_batch(session, facility_id, item_id, today, scenario="expected"):
    """{batch_id (str): Fraction unused} up to the following delivery, confirmed deliveries only;
    only batches whose expiry falls inside the horizon are present (the rest are not determined).
    None if no projection is available."""
    lr = long_range(session, facility_id, item_id, today)
    if lr["state"] != "ok":
        return None
    c = lr["ctx"]
    demand = eng.scaled(c["demand"], _scen(scenario))
    res = eng.project(today, c["d2"], c["batches"], c["confirmed"], demand)
    return {b["id"]: res["unused"].get(b["id"], Fraction(0)) for b in c["batches"]
            if b["expiry"] is not None and b["expiry"] <= c["d2"]}


def _worse(before, after, window_end):
    """True if `after` has an earlier stockout or more unmet demand on any day before window_end."""
    fs_b, fs_a = before["first_stockout"], after["first_stockout"]
    if fs_a is not None and fs_a < window_end and (fs_b is None or fs_a < fs_b):
        return True
    tol = Fraction(1, 10**6)
    for xb, xa in zip(before["days"], after["days"]):
        if xb["date"] >= window_end:
            break
        if xa["unmet"] > xb["unmet"] + tol:
            return True
    return False


def donor_check(session, donor_id, item_id, lines, today=None, already_reserved=False):
    """Donor protection (7.3). lines: [(Batch, qty)] in allocation order.
    High scenario, confirmed deliveries only. Returns:
      {"applies": False, "label": ...}                       no schedule: existing rules unchanged
      {"applies": True, "available": False, "label": ...}    schedule but no projection
      {"applies": True, "available": True, "max_quantity": N, "ok": bool}
    When already_reserved, the lines are already subtracted from stock (on hand minus reserved), so
    'without the transfer' adds them back; the transfer is ok if it creates no worse position."""
    today = today or clock.today()
    lr = long_range(session, donor_id, item_id, today)
    if lr["state"] == "none":
        return {"applies": False, "label": "long-range donor check not available (no restock schedule)"}
    if lr["state"] == "unavailable":
        return {"applies": True, "available": False,
                "label": "long-range donor check unavailable: " + lr["reason"]}
    c, we = lr["ctx"], lr["window_end"]
    demand = eng.scaled(c["demand"], eng.HIGH)
    confirmed = c["confirmed"]
    total = sum(q for _, q in lines)

    def run(batches):
        return eng.project(today, we, batches, confirmed, demand)

    def with_taken(q):
        """batches after sending the first q units across `lines`, in order."""
        take, left = {}, q
        for b, bq in lines:
            n = min(bq, left)
            take[str(b.id)] = n
            left -= n
        out = []
        for b in c["batches"]:
            out.append({**b, "qty": b["qty"] - take.get(b["id"], 0)})
        return [x for x in out if x["qty"] > 0]

    if already_reserved:
        give_back = {str(b.id): q for b, q in lines}
        without, ids = [], {x["id"] for x in c["batches"]}
        for b in c["batches"]:
            without.append({**b, "qty": b["qty"] + give_back.get(b["id"], 0)})
        for b, q in lines:                      # a fully reserved batch is absent from c["batches"]
            if str(b.id) not in ids:
                without.append({"id": str(b.id), "label": "", "expiry": b.expiry_date, "qty": q})
        return {"applies": True, "available": True, "ok": not _worse(run(without), run(c["batches"]), we)}
    base = run(c["batches"])
    if not _worse(base, run(with_taken(total)), we):
        return {"applies": True, "available": True, "max_quantity": total, "ok": True}
    lo, hi = 0, total                          # lo is safe (0 units), hi is not
    while hi - lo > 1:
        mid = (lo + hi) // 2
        if _worse(base, run(with_taken(mid)), we):
            hi = mid
        else:
            lo = mid
    return {"applies": True, "available": True, "max_quantity": lo, "ok": lo >= total}


def trim_lines(lines, max_q):
    """Keep the first max_q units of [(batch, qty)] in order."""
    out, left = [], max_q
    for b, q in lines:
        if left <= 0:
            break
        n = min(q, left)
        out.append((b, n))
        left -= n
    return out


def ceil_int(x: Fraction) -> int:
    n = int(x)
    return n + (1 if x - n > Fraction(1, 10**6) else 0)


def _sched_view(s):
    if s is None:
        return None
    return {"next_delivery_date": str(s.next_delivery_date), "following_delivery_date": str(s.following_delivery_date),
            "supplier_name": s.supplier_name, "supplier_lead_days": s.supplier_lead_days,
            "assumed_shelf_life_days": s.assumed_shelf_life_days, "planned_quantity": s.planned_quantity}


ASSUMPTIONS = [
    "Expected demand = recent dispensing average x a weekly factor. Weeks 1-4 use the existing illness forecast; later weeks use a seasonal pattern with no future weather, which is less certain. Items not mapped to an illness use factor 1 ('recent average, not seasonal').",
    "Low and high are expected demand x 0.8 and x 1.2. This 20% is a configurable demo assumption, not a confidence interval or a maximum possible demand.",
    "Unmet demand is lost, not carried forward. Today's dispensing is assumed not to have happened yet.",
    "Only available batches count (on hand minus reserved). Quarantined, recalled and expired stock is excluded. Inbound transfers not yet received are not counted.",
    "A scheduled delivery is not confirmed stock. Confirmed orders come from Incoming stock; one without an expiry date uses an assumed expiry, labelled.",
    "Batches still in date at the end of the horizon are 'not determined within horizon', not 'will be used'.",
    "Estimate from simulated data. Longer forecasts are less certain. Nothing here creates a transfer, order or stock movement.",
]
