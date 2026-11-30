import math
from datetime import timedelta
from decimal import Decimal

from sqlalchemy import func, select

from app.core import clock
from app.models import (Batch, DispensingRecord, FacilityItemSetting, IncomingSupply, Item,
                        Transfer)
from app.modules.inventory import service as inv

MIN_RECORDS = 14
WINDOW_RECORDS = 28
HISTORY_DAYS = 90
OPEN_INBOUND = ("requested", "donor_approved", "accepted", "dispatched")


def base_daily_forecast(session, facility_id, item_id, today=None):
    """Existing dispensing average (28 non-stockout days in the past 90) x season factor.
    Returns (base Decimal | None, n_records, status)."""
    today = today or clock.today()
    st = session.get(FacilityItemSetting, (facility_id, item_id))
    if st is None:
        return None, 0, "no_settings"
    rows = session.execute(
        select(DispensingRecord.quantity)
        .where(DispensingRecord.facility_id == facility_id,
               DispensingRecord.item_id == item_id,
               DispensingRecord.stocked_out.is_(False),
               DispensingRecord.record_date >= today - timedelta(days=HISTORY_DAYS),
               DispensingRecord.record_date <= today - timedelta(days=1))
        .order_by(DispensingRecord.record_date.desc()).limit(WINDOW_RECORDS)
    ).scalars().all()
    if len(rows) < MIN_RECORDS:
        return None, len(rows), "insufficient_data"
    avg = Decimal(sum(rows)) / Decimal(len(rows))
    return avg * Decimal(st.season_factor), len(rows), "ok"


def daily_forecast(session, facility_id, item_id, today=None, donor=False):
    """Base daily demand times the illness demand factor for mapped items. Own/receiver use
    base x factor. Donor protection uses base x max(1, factor), so a forecast fall never
    lowers protected stock."""
    from app.modules.illness_forecast import service as ill
    base, n, status = base_daily_forecast(session, facility_id, item_id, today)
    if base is None:
        return None, n, status
    factor, _, _ = ill.factor_info(session, facility_id, item_id, today)
    f = Decimal(str(max(1.0, factor) if donor else factor))
    return base * f, n, status


def open_inbound_qty(session, facility_id, item_id) -> int:
    return session.execute(
        select(func.coalesce(func.sum(Transfer.quantity), 0))
        .where(Transfer.receiver_facility_id == facility_id, Transfer.item_id == item_id,
               Transfer.status.in_(OPEN_INBOUND))
    ).scalar_one()


def compute(session, facility_id, item_id, today=None) -> dict:
    """Full forecast/warning/safe-to-share picture with inputs (NFR-07).
    Warning and need use the own forecast (base x factor). Protected stock and Safe-to-Share
    always use donor protection (base x max(1, factor)), in every code path that calls this."""
    from app.modules.illness_forecast import service as ill
    today = today or clock.today()
    item = session.get(Item, item_id)
    st = session.get(FacilityItemSetting, (facility_id, item_id))
    base, n, status = base_daily_forecast(session, facility_id, item_id, today)
    factor, _run, why = ill.factor_info(session, facility_id, item_id, today)
    batches = session.execute(select(Batch).where(
        Batch.facility_id == facility_id, Batch.item_id == item_id)).scalars().all()
    usable_b = [b for b in batches if inv.is_usable(b, today)]
    usable = sum(b.quantity_on_hand for b in usable_b)
    reserved = sum(b.quantity_reserved for b in usable_b)
    available = usable - reserved
    out = {
        "facility_id": str(facility_id), "item_id": str(item_id), "item_name": item.name,
        "status": status, "records_used": n,
        "usable": usable, "reserved": reserved, "available": available,
        "base_daily": None, "daily_forecast": None, "days_of_cover": None, "lead_time_days": None,
        "safety_days": None, "season_factor": None, "target_days": None,
        "demand_factor": 1.0, "illness_note": None, "need_without_outlook": 0,
        "warning": False, "incoming": 0, "incoming_later": 0, "incoming_overdue": 0,
        "stockout_date": None, "need": 0, "open_inbound": 0,
        "remaining_to_request": 0, "protected": None, "safe_to_share": 0,
        "offerable": 0, "is_donor": False,
    }
    if why == "outdated":
        out["illness_note"] = ill.OUTDATED
    if st is None:
        return out
    out.update(lead_time_days=st.lead_time_days, safety_days=st.safety_days,
               season_factor=float(st.season_factor), target_days=st.lead_time_days + st.safety_days)
    if base is None:
        return out
    target = st.lead_time_days + st.safety_days
    f_own = base * Decimal(str(factor))
    f_donor = base * Decimal(str(max(1.0, factor)))
    out.update(base_daily=float(base), daily_forecast=float(f_own),
               demand_factor=factor if why == "ok" else 1.0)
    if f_own > 0:
        cover = Decimal(available) / f_own
        out["days_of_cover"] = float(cover)
        out["warning"] = cover < target
    # Confirmed, unarrived orders reduce the immediate need only if they are due on a day from
    # today up to (not including) the projected stockout date. Orders due on or after that date
    # are "later"; orders past their date and not received are "overdue". Neither is counted.
    # Incoming stock is never used by donor protection or Safe-to-Share below.
    stockout_date = today + timedelta(days=int(out["days_of_cover"])) if f_own > 0 else None
    counted = later = overdue = 0
    for q, d in session.execute(select(IncomingSupply.quantity, IncomingSupply.expected_date).where(
            IncomingSupply.facility_id == facility_id, IncomingSupply.item_id == item_id,
            IncomingSupply.status == "confirmed")).all():
        if d < today:
            overdue += q
        elif stockout_date is not None and d < stockout_date:
            counted += q
        else:
            later += q
    incoming = counted
    out.update(incoming=counted, incoming_later=later, incoming_overdue=overdue,
               stockout_date=str(stockout_date) if stockout_date else None)
    out["need"] = max(0, math.ceil(f_own * target - available - incoming))
    out["need_without_outlook"] = max(0, math.ceil(base * target - available - incoming))
    inbound = open_inbound_qty(session, facility_id, item_id)
    out["open_inbound"] = inbound
    out["remaining_to_request"] = max(0, out["need"] - inbound)
    protected = f_donor * target
    out["protected"] = float(protected)
    safe = max(0, math.floor(Decimal(available) - protected))
    out["safe_to_share"] = safe
    if f_donor > 0:
        eligible_free = sum(inv.free_qty(b) for b in usable_b
                            if not inv.eligibility_reasons(b, item, today))
        out["offerable"] = min(safe, eligible_free)
        out["is_donor"] = out["offerable"] > 0
    return out


def all_forecasts(session, facility_id, today=None) -> list[dict]:
    """One row per item the facility has settings for."""
    ids = session.execute(select(FacilityItemSetting.item_id)
                          .where(FacilityItemSetting.facility_id == facility_id)).scalars().all()
    return [compute(session, facility_id, i, today) for i in ids]


def coverage(session, facility_id, today=None) -> dict:
    """Supply readiness: lowest of available/units_per_case across items with a case size."""
    rows = []
    for fcst in all_forecasts(session, facility_id, today):
        st = session.get(FacilityItemSetting, (facility_id, fcst["item_id"]))
        if st and st.units_per_case:
            rows.append({"item_name": fcst["item_name"], "available": fcst["available"],
                         "units_per_case": st.units_per_case,
                         "cases": fcst["available"] // st.units_per_case})
    return {"label": "Supply readiness (not beds or staff)",
            "cases_covered": min((r["cases"] for r in rows), default=None), "items": rows}
