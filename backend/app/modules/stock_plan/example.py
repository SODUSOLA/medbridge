"""Fixed invented example (dated 2027), calculated by the same engine. No database, no model, no current date."""
from datetime import date
from fractions import Fraction

from app.modules.stock_plan import engine as e

START, D1, D2 = date(2027, 2, 1), date(2027, 7, 1), date(2028, 1, 1)
NEW_EXPIRY = date(2028, 12, 31)
SAFETY_UNITS = 100
BATCHES = [{"id": "X", "label": "Batch X", "expiry": date(2027, 7, 1), "qty": 600},
           {"id": "Y", "label": "Batch Y", "expiry": date(2027, 9, 1), "qty": 700}]
MONTHLY = {(2027, 2): 80, (2027, 3): 90, (2027, 4): 100, (2027, 5): 130, (2027, 6): 170, (2027, 7): 200,
           (2027, 8): 200, (2027, 9): 180, (2027, 10): 160, (2027, 11): 110, (2027, 12): 80}


def run(supplier_lead_days=30, resupply_lead_days=10):
    demand = e.monthly_demand(MONTHLY)
    scen = [e.scenario(n, m, START, D1, D2, BATCHES, [], None, NEW_EXPIRY, demand, SAFETY_UNITS,
                       supplier_lead_days, resupply_lead_days, today=START)
            for n, m in (("low", e.LOW), ("expected", Fraction(1)), ("high", e.HIGH))]
    hi = next(s for s in scen if s["scenario"] == "high")
    return {"simulated": True, "fixed_example": True,
            "banner": "Fixed example - not your hospital's data",
            "start": START, "next_delivery": D1, "following_delivery": D2, "new_stock_expiry": NEW_EXPIRY,
            "safety_units": SAFETY_UNITS, "batches": [{"id": b["id"], "label": b["label"],
                                                       "expiry": b["expiry"], "quantity": b["qty"]} for b in BATCHES],
            "scenarios": scen, "max_early_surplus": sum(hi["surplus_by_batch"].values()),
            "assumptions": ASSUMPTIONS}


ASSUMPTIONS = [
    "Demand is injected: monthly totals spread evenly over each month's days.",
    "Low and high are expected demand x 0.8 and x 1.2. This 20% is a demo assumption, not a confidence interval or a maximum possible demand.",
    "Unmet demand is lost, not carried forward.",
    "Batches use earliest-expiry-first. A batch expiring on a day is not usable that day; a delivery is usable on its own date.",
    "Batches still in date at the end of the horizon are 'not determined within horizon', not 'will be used'.",
    "Estimate from invented numbers. It shows how the method works, not how accurate it is.",
]
