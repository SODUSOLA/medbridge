"""Seed SIMULATED data. Dates are relative to today. Usage: python -m scripts.seed --reset"""
import argparse
import uuid
from datetime import timedelta

from app.core import clock
from app.core.config import settings as app_settings
from app.core.database import Base, SessionLocal, engine
from app.models import (Batch, DispensingRecord, Facility, FacilityItemSetting, Handler,
                        Item, ItemConditionMap, RestockSchedule, User)
from app.modules.illness_forecast import data as illness_data
from app.modules.illness_forecast import service as illness

PLACEHOLDER = "simulated handler - not a real company"
FACILITY_NAMES = {"R": "Greenfield Teaching Hospital", "A": "Harbourview Specialist Hospital",
                  "B": "Palmgrove General Hospital"}
ITEM_AL = "Artemether-Lumefantrine 20/120 mg tablets (pack of 24)"
ITEM_ORS = "Oral rehydration salts sachets"
ITEM_PARA = "Paracetamol 500 mg tablets (pack of 100)"
ITEM_COLD = "Insulin glargine 100 IU/mL vial (cold chain)"
ITEM_SHARPS = "Used sharps container"
ITEM_GLOVES = "Opened nitrile gloves box"
ITEM_PACK = "Clean cardboard packaging"


def seed(session, today=None, illness_enabled=None):
    """illness_enabled=None uses ILLNESS_FORECAST_ENABLED. On: A has 200 available. Off: 150."""
    today = today or clock.today()
    on = app_settings.illness_forecast_enabled if illness_enabled is None else illness_enabled
    R = Facility(name=FACILITY_NAMES["R"], latitude=6.500, longitude=3.350)
    A = Facility(name=FACILITY_NAMES["A"], latitude=6.530, longitude=3.360)
    B = Facility(name=FACILITY_NAMES["B"], latitude=6.570, longitude=3.380)
    session.add_all([R, A, B])
    session.flush()

    def user(fac, name, email, role):
        u = User(facility_id=fac.id if fac else None, full_name=name, email=email, role=role)
        session.add(u)
        return u
    users = {
        "R": user(R, "Ada Okafor", "pharmacist.r@medbridge.example", "pharmacist"),
        "A": user(A, "Bayo Adeyemi", "pharmacist.a@medbridge.example", "pharmacist"),
        "B": user(B, "Chidi Eze", "pharmacist.b@medbridge.example", "pharmacist"),
        "R_admin": user(R, "Ngozi Bello", "admin.r@medbridge.example", "facility_admin"),
        "R_waste": user(R, "Tunde Lawal", "waste.r@medbridge.example", "waste_officer"),
    }

    def item(name, cat, unit="pack", **kw):
        i = Item(name=name, category=cat, unit=unit, **kw)
        session.add(i)
        return i
    al = item(ITEM_AL, "medicine", strength="20/120 mg", form="tablet")
    ors = item(ITEM_ORS, "medicine", unit="sachet", form="powder")
    para = item(ITEM_PARA, "medicine", form="tablet")
    cold = item(ITEM_COLD, "medicine",
                form="injection", temperature_sensitive=True)
    item(ITEM_SHARPS, "sharps")
    item(ITEM_GLOVES, "gloves")
    item(ITEM_PACK, "packaging")
    session.flush()

    def settings(fac, it, lead=10, safety=4, factor=1, case=None):
        session.add(FacilityItemSetting(facility_id=fac.id, item_id=it.id, lead_time_days=lead,
                                        safety_days=safety, season_factor=factor, units_per_case=case))

    def dispensing(fac, it, daily, days=28):
        for d in range(1, days + 1):
            session.add(DispensingRecord(facility_id=fac.id, item_id=it.id,
                                         record_date=today - timedelta(days=d),
                                         quantity=daily, stocked_out=False))

    def batch(fac, it, qty, exp_days, num, status="available", pack="sealed", reg=True, **kw):
        b = Batch(facility_id=fac.id, item_id=it.id, batch_number=num,
                  nafdac_reg_no=(f"SIM-{num}" if reg else None),
                  expiry_date=today + timedelta(days=exp_days), quantity_on_hand=qty,
                  status=status, packaging_condition=pack,
                  storage_declaration="Store below 30C, dry (simulated)", **kw)
        session.add(b)
        return b

    # Item 1: shortage scenario (R need 80; A safe 10; B safe 188)
    for key, fac, qty, daily in (("R", R, 60, 10), ("A", A, 200 if on else 150, 10), ("B", B, 300, 8)):
        settings(fac, al, case=6)  # simulated: 6 packs per case
        dispensing(fac, al, daily)
        batch(fac, al, qty, 180, f"AL-{key}-001")
    # Item 2: expiry rescue (A offers 200 to B)
    for key, fac, qty, exp, daily in (("A", A, 500, 60, 5), ("B", B, 100, 365, 10)):
        settings(fac, ors)
        dispensing(fac, ors, daily)
        batch(fac, ors, qty, exp, f"ORS-{key}-001")
    # Disposition demo batches at R (separate items; do not affect numbers above)
    batch(R, para, 40, -10, "PCM-0412-R")                       # expired -> D3
    batch(R, para, 25, 120, "PCM-0587-R", status="recalled")   # recalled -> D2
    batch(A, cold, 20, 90, "COLD-A-001")                            # blocked from transfers
    # Restock schedule (simulated) for Hospital R's antimalarial: a 6-month cycle
    session.add(RestockSchedule(facility_id=R.id, item_id=al.id, next_delivery_date=today + timedelta(days=21),
                                following_delivery_date=today + timedelta(days=21 + 182),
                                supplier_name="Simulated supplier (not a real company)", supplier_lead_days=14,
                                assumed_shelf_life_days=540, planned_quantity=None))
    # Handlers (placeholders)
    session.add_all([Handler(name=f"{PLACEHOLDER} (disposal)", type="disposal"),
                     Handler(name=f"{PLACEHOLDER} (recycler)", type="recycler")])
    if on:  # simulated illness + weather history, pharmacist-set mapping, stored forecast runs
        session.add(ItemConditionMap(item_id=al.id, condition=illness_data.CONDITION))
        as_of = illness_data.latest_complete_week(today)
        for key, fac in (("R", R), ("A", A), ("B", B)):
            illness.seed_history(session, key, fac, as_of)
        session.commit()
        for fac in (R, A, B):
            illness.run_forecast(session, fac.id, today=today)
    session.commit()
    return {"facilities": {"R": R, "A": A, "B": B}, "users": users,
            "items": {"al": al, "ors": ors, "para": para, "cold": cold}}


def reset():
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--reset", action="store_true", help="drop and recreate all tables first")
    args = p.parse_args()
    if args.reset:
        reset()
    else:
        Base.metadata.create_all(engine)
    with SessionLocal() as s:
        seed(s)
    print("Seeded SIMULATED data.")
