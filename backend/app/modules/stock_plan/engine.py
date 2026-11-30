"""Long-range stock projection. Pure functions: no database, no clock, no writes.

Two layers (see the upgrade plan): a demand forecast supplies expected use per day, and project()
simulates what happens to each batch. Gemini never touches these numbers.

Rules for project():
  for each day d in [start, end):
    1. expire: batches with expiry <= d leave stock; their remaining quantity is recorded as unused
    2. deliver: deliveries dated d are added and can be used that day
    3. consume: that day's demand, earliest expiry first (tie: batch id)
    4. record closing stock and unmet demand. Unmet demand is LOST, not carried forward.
  at `end`, batches with expiry <= end are expired before the remaining stock is read, and
  before any delivery dated `end` (which is not added).
Quantities are Fractions, so daily demand is never rounded inside the simulation.
"""
from collections import OrderedDict
from datetime import date, timedelta
from fractions import Fraction
from math import ceil, floor

LOW, HIGH = Fraction(8, 10), Fraction(12, 10)   # DEMO ASSUMPTION, not a confidence interval
MAX_HORIZON_DAYS = 365


def _days(a: date, b: date):
    d = a
    while d < b:
        yield d
        d += timedelta(days=1)


def project(start, end, batches, deliveries, demand):
    """batches: [{id, expiry (date), qty}]; deliveries: [{id, date, qty, expiry}];
    demand: callable(date) -> Fraction. Returns a dict (nothing is written anywhere)."""
    live = {}
    meta = {}
    for b in batches:
        live[b["id"]] = Fraction(b["qty"])
        meta[b["id"]] = b
    for dv in deliveries:
        meta[dv["id"]] = {"id": dv["id"], "expiry": dv["expiry"], "qty": dv["qty"]}
    by_date = {}
    for dv in deliveries:
        by_date.setdefault(dv["date"], []).append(dv)
    unused, days = {}, []
    first_stockout = None

    def expire(d):
        gone = 0
        for bid in [k for k in live if meta[k]["expiry"] is not None and meta[k]["expiry"] <= d]:
            q = live.pop(bid)
            unused[bid] = unused.get(bid, 0) + q
            gone += q
        return gone

    for d in _days(start, end):
        expired = expire(d)
        for dv in by_date.get(d, []):
            live[dv["id"]] = live.get(dv["id"], 0) + Fraction(dv["qty"])
        need = Fraction(demand(d))
        left = need
        # earliest expiry first; no expiry sorts last; tie broken by id
        for bid in sorted(live, key=lambda k: (meta[k]["expiry"] is None, meta[k]["expiry"] or date.max, str(k))):
            if left <= 0:
                break
            take = min(live[bid], left)
            live[bid] -= take
            left -= take
        for bid in [k for k, v in live.items() if v == 0]:
            del live[bid]
        unmet = left
        if unmet > 0 and first_stockout is None:
            first_stockout = d
        days.append({"date": d, "demand": need, "unmet": unmet, "expired": expired,
                     "closing": sum(live.values(), Fraction(0))})
    expire(end)   # before reading the stock at `end`
    stock_at_end = sum(live.values(), Fraction(0))
    remaining = {k: v for k, v in live.items()}
    return {"days": days, "unused": unused, "first_stockout": first_stockout,
            "unmet_total": sum((x["unmet"] for x in days), Fraction(0)),
            "stock_at_end": stock_at_end, "remaining": remaining, "start": start, "end": end}


def unmet_before(res, when):
    return sum((x["unmet"] for x in res["days"] if x["date"] < when), Fraction(0))


def monthly(res):
    out = OrderedDict()
    for x in res["days"]:
        k = (x["date"].year, x["date"].month)
        m = out.setdefault(k, {"month": f"{k[0]}-{k[1]:02d}", "demand": Fraction(0), "unmet": Fraction(0),
                               "expired": Fraction(0), "closing": Fraction(0)})
        m["demand"] += x["demand"]
        m["unmet"] += x["unmet"]
        m["expired"] += x["expired"]
        m["closing"] = x["closing"]
    return [{"month": m["month"], "demand": round(float(m["demand"])), "closing_stock": round(float(m["closing"])),
             "unmet": ceil(m["unmet"] - Fraction(1, 10**6)) if m["unmet"] > Fraction(1, 10**6) else 0,
             "expired": round(float(m["expired"]))} for m in out.values()]


def scaled(demand, factor):
    return lambda d: Fraction(demand(d)) * factor


def monthly_demand(table):
    """table: {(year, month): units}. Spread evenly over that month's days."""
    def f(d):
        import calendar
        n = calendar.monthrange(d.year, d.month)[1]
        return Fraction(table.get((d.year, d.month), 0), n)
    return f


def recommend_order(start, d1, d2, batches, confirmed, demand, new_expiry, safety_units):
    """Smallest whole Q added at d1 (on top of confirmed orders, not the planned quantity) so that
    (a) there is no unmet demand from d1 up to d2 and (b) usable stock at d2, after expiry and before
    d2's delivery, is at least safety_units. Returns {status, quantity, reason}.
    An early gap before d1 cannot be fixed by this order and is reported separately."""
    def run(q):
        extra = [{"id": "NEW", "date": d1, "qty": q, "expiry": new_expiry}] if q > 0 else []
        r = project(start, d2, batches, list(confirmed) + extra, demand)
        ok = (unmet_before(r, d2) - unmet_before(r, d1) <= Fraction(1, 10**6)
              and r["stock_at_end"] >= Fraction(safety_units) - Fraction(1, 10**6))
        return ok, r
    total = sum((demand(d) for d in _days(d1, d2)), Fraction(0))
    upper = ceil(total + Fraction(safety_units)) + 1
    ok, _ = run(upper)       # test the upper bound first
    if not ok:
        why = ("The new stock would expire before the following delivery." if new_expiry <= d2 else
               "No single delivery on that date can cover demand and the safety stock.")
        return {"status": "not_feasible", "quantity": None,
                "reason": why + " Review split deliveries or longer shelf life."}
    ok0, _ = run(0)
    if ok0:
        return {"status": "ok", "quantity": 0, "reason": "Current stock and confirmed orders already cover it."}
    lo, hi = 0, upper     # run(lo) fails, run(hi) passes
    while hi - lo > 1:
        mid = (lo + hi) // 2
        if run(mid)[0]:
            hi = mid
        else:
            lo = mid
    return {"status": "ok", "quantity": hi, "reason": None}


def scenario(name, mult, start, d1, d2, batches, confirmed, planned_qty, new_expiry, demand_base,
             safety_units, supplier_lead_days=0, resupply_lead_days=0, today=None):
    """Everything for one scenario. `confirmed` are confirmed deliveries only."""
    demand = scaled(demand_base, mult)
    base = project(start, d2, batches, confirmed, demand)            # no D1 delivery
    out = {"scenario": name, "multiplier": float(mult)}
    out["confirmed_only"] = _summary(base, d1)
    # with the planned delivery (labelled unconfirmed)
    if planned_qty:
        extra = [{"id": "PLAN", "date": d1, "qty": planned_qty, "expiry": new_expiry}]
        out["with_plan"] = _summary(project(start, d2, batches, list(confirmed) + extra, demand), d1)
        out["with_plan"]["label"] = "Unconfirmed planned delivery included"
    rec = recommend_order(start, d1, d2, batches, confirmed, demand, new_expiry, safety_units)
    out["recommended"] = rec
    if rec["quantity"]:
        extra = [{"id": "NEW", "date": d1, "qty": rec["quantity"], "expiry": new_expiry}]
        r = project(start, d2, batches, list(confirmed) + extra, demand)
        s = _summary(r, d1)
        s["new_stock_unused_within_horizon"] = (round(float(r["unused"].get("NEW", 0)))
                                                if new_expiry <= d2 else None)
        out["recommended"]["projection"] = s
    out["order_by_date"] = d1 - timedelta(days=supplier_lead_days)
    gap = out["confirmed_only"]["first_stockout"]
    out["early_gap_units"] = out["confirmed_only"]["unmet_before_next_delivery"]
    out["action_by_date"] = (gap - timedelta(days=resupply_lead_days)) if (gap and gap < d1) else None
    if today:
        out["order_by_urgent"] = out["order_by_date"] <= today
        out["action_by_urgent"] = bool(out["action_by_date"] and out["action_by_date"] <= today)
    # early surplus: floor(unused) per batch whose expiry result is determined inside the horizon
    out["surplus_by_batch"] = {b["id"]: floor(base["unused"].get(b["id"], 0))
                               for b in batches if b["expiry"] is not None and b["expiry"] <= d2}
    return out


def _summary(res, d1):
    gap = unmet_before(res, d1)
    return {"unused_by_batch": {k: round(float(v)) for k, v in res["unused"].items()},
            "first_stockout": res["first_stockout"],
            "unmet_before_next_delivery": ceil(gap - Fraction(1, 10**6)) if gap > Fraction(1, 10**6) else 0,
            "stock_at_following_delivery": floor(res["stock_at_end"] + Fraction(1, 10**6)),
            "undetermined_batches": {k: round(float(v)) for k, v in res["remaining"].items()},
            "monthly": monthly(res)}
