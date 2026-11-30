from datetime import date

from app.core import clock
from app.models import Batch, Item

MIN_SHELF_LIFE_DAYS = 30


def is_expired(batch: Batch, today: date | None = None) -> bool:
    today = today or clock.today()
    return batch.expiry_date is not None and batch.expiry_date <= today


def is_usable(batch: Batch, today: date | None = None) -> bool:
    return batch.status == "available" and not is_expired(batch, today)


def free_qty(batch: Batch) -> int:
    return batch.quantity_on_hand - batch.quantity_reserved


def eligibility_reasons(batch: Batch, item: Item, today: date | None = None,
                        check_shelf_life: bool = True) -> list[str]:
    """Empty list = eligible to be offered (rule 4.3, donor side). A registration number
    being present does not verify it."""
    today = today or clock.today()
    r = []
    if batch.status != "available":
        r.append(f"status is {batch.status}")
    if is_expired(batch, today):
        r.append("expired")
    if not batch.batch_number:
        r.append("missing batch number")
    if not batch.expiry_date:
        r.append("missing expiry date")
    if not batch.nafdac_reg_no:
        r.append("missing NAFDAC registration number")
    if not batch.storage_declaration:
        r.append("missing storage declaration")
    if batch.packaging_condition != "sealed":
        r.append("packaging not sealed")
    if item.controlled:
        r.append("controlled medicine")
    if item.temperature_sensitive:
        r.append("temperature-sensitive")
    if (check_shelf_life and batch.expiry_date and not is_expired(batch, today)
            and (batch.expiry_date - today).days < MIN_SHELF_LIFE_DAYS):
        r.append(f"less than {MIN_SHELF_LIFE_DAYS} days of shelf life")
    return r


# ------------------------------------------------------------------ queries and writes
from datetime import timedelta  # noqa: E402

from sqlalchemy import select  # noqa: E402

from app.core.errors import Conflict, Forbidden, Invalid, NotFound  # noqa: E402
from app.models import DispensingRecord, FacilityItemSetting, IncomingSupply, ProcurementDraft  # noqa: E402
from app.modules.audit import service as audit  # noqa: E402


def _pharm(actor):
    if actor.role != "pharmacist" or not actor.facility_id:
        raise Forbidden("Only a pharmacist can do this.")


def list_batches(session, actor, today=None):
    today = today or clock.today()
    if not actor.facility_id:
        return []
    out = []
    rows = session.execute(select(Batch, Item).join(Item, Item.id == Batch.item_id)
                           .where(Batch.facility_id == actor.facility_id)
                           .order_by(Item.name, Batch.expiry_date)).all()
    src = {}
    risk = at_risk_units(session, actor.facility_id, [b for b, _ in rows], today, sources=src)
    for b, it in rows:
        out.append({
            "id": str(b.id), "item_id": str(it.id), "item_name": it.name,
            "batch_number": b.batch_number, "nafdac_reg_no": b.nafdac_reg_no,
            "expiry_date": str(b.expiry_date) if b.expiry_date else None,
            "days_to_expiry": (b.expiry_date - today).days if b.expiry_date else None,
            "expired": is_expired(b, today), "status": b.status,
            "quantity_on_hand": b.quantity_on_hand, "quantity_reserved": b.quantity_reserved,
            "packaging_condition": b.packaging_condition,
            "storage_declaration": b.storage_declaration,
            "ineligible_reasons": eligibility_reasons(b, it, today),
            "at_risk_units": risk.get(b.id),   # None = cannot tell (not enough dispensing history)
            "at_risk_source": src.get(b.id),
        })
    return out


def at_risk_units(session, facility_id, batches, today, sources=None) -> dict:
    """Units of each batch unlikely to be used before expiry, at the recent dispensing rate.
    Earliest-expiry batches of an item are assumed used first. A simple estimate, not a
    prediction: it ignores illness changes and new deliveries."""
    from app.modules.forecasting import service as fc  # local import: forecasting imports this module
    out, by_item = {}, {}
    for b in batches:
        if b.status == "available" and b.expiry_date and not is_expired(b, today):
            by_item.setdefault(b.item_id, []).append(b)
    from app.modules.stock_plan import service as sp  # local import: stock_plan imports this module
    for item_id, bs in by_item.items():
        # one source of truth: when a long-range projection exists, use its EXPECTED scenario
        lr = sp.unused_by_batch(session, facility_id, item_id, today, "expected")
        if lr is not None:
            for b in bs:
                if str(b.id) in lr:
                    out[b.id] = round(float(lr[str(b.id)]))
                if sources is not None:
                    sources[b.id] = ("long-range plan (expected demand)" if str(b.id) in lr
                                     else "long-range plan: expiry not determined within horizon")
            continue
        base, _, why = fc.base_daily_forecast(session, facility_id, item_id, today)
        if why != "ok":
            continue
        if sources is not None:
            for b in bs:
                sources[b.id] = "short-term estimate"
        used_before = 0  # units of earlier-expiring batches that demand must cover first
        for b in sorted(bs, key=lambda x: x.expiry_date):
            demand = float(base) * (b.expiry_date - today).days
            usable = max(0.0, min(b.quantity_on_hand, demand - used_before))
            out[b.id] = max(0, int(b.quantity_on_hand - usable))
            used_before += b.quantity_on_hand
    return out


# ------------------------------------------------------------ incoming procurement
def add_incoming(session, actor, item_id, quantity, expected_date, expiry_date=None):
    """A pharmacist records stock they have ordered. Confirmed incoming counts toward the
    forecast need, so MedBridge does not request stock that is already on its way."""
    _pharm(actor)
    if quantity is None or quantity <= 0:
        raise Invalid("Quantity must be positive.")
    if expected_date < clock.today():
        raise Invalid("Expected date cannot be in the past.")
    if session.get(FacilityItemSetting, (actor.facility_id, item_id)) is None:
        raise Invalid("This item is not set up for your facility.")
    if expiry_date is not None and expiry_date <= expected_date:
        raise Invalid("Expiry date must be after the expected delivery date.")
    r = IncomingSupply(facility_id=actor.facility_id, item_id=item_id, quantity=quantity,
                       expected_date=expected_date, status="confirmed", expiry_date=expiry_date)
    session.add(r)
    session.flush()
    audit.record(session, actor, "incoming.recorded", "incoming_supply", r.id,
                 {"item_id": str(item_id), "quantity": quantity, "expected": str(expected_date)})
    session.commit()
    return r


def cancel_incoming(session, actor, rid):
    _pharm(actor)
    r = session.get(IncomingSupply, rid)
    if r is None or r.facility_id != actor.facility_id:
        raise NotFound("Incoming supply not found.")
    if r.status != "confirmed":
        raise Conflict("Already " + r.status + ".")
    r.status = "cancelled"
    audit.record(session, actor, "incoming.cancelled", "incoming_supply", r.id, {})
    session.commit()
    return r


def receive_incoming(session, actor, rid, *, batch_number, nafdac_reg_no, expiry_date, packaging_condition,
                     storage_declaration, quantity_received=None):
    """The ordered stock has arrived: create the batch and close the order in ONE transaction.
    The order row is locked, so a repeated or simultaneous call sees status 'received' and is
    refused with no second batch. Stock is added exactly once and leaves 'incoming'."""
    _pharm(actor)
    r = session.execute(select(IncomingSupply).where(IncomingSupply.id == rid).with_for_update()
                        .execution_options(populate_existing=True)).scalar_one_or_none()
    if r is None or r.facility_id != actor.facility_id:
        raise NotFound("Incoming supply not found.")
    if r.status != "confirmed":
        raise Conflict(f"This order is already {r.status}; no stock was added.")
    qty = r.quantity if quantity_received is None else quantity_received
    if qty <= 0:
        raise Invalid("Quantity received must be positive.")
    if packaging_condition not in ("sealed", "opened", "damaged", "unknown"):
        raise Invalid("Unknown packaging condition.")
    if not batch_number or not expiry_date:
        raise Invalid("Batch number and expiry date are required to receive stock.")
    b = Batch(facility_id=actor.facility_id, item_id=r.item_id, batch_number=batch_number,
              nafdac_reg_no=nafdac_reg_no or None, expiry_date=expiry_date, quantity_on_hand=qty,
              packaging_condition=packaging_condition, storage_declaration=storage_declaration or None,
              status="available")
    session.add(b)
    session.flush()
    from app.models import StockMovement
    session.add(StockMovement(batch_id=b.id, type="adjustment", quantity=qty, actor_user_id=actor.id))
    r.status = "received"
    audit.record(session, actor, "incoming.received", "incoming_supply", r.id,
                 {"batch_id": str(b.id), "ordered": r.quantity, "received": qty})
    session.commit()
    return r, b


def incoming_timing(expected_date, stockout_date, today) -> str:
    """counted | later | overdue, using the same rule as the forecast."""
    if expected_date < today:
        return "overdue"
    if stockout_date is not None and expected_date < stockout_date:
        return "counted"
    return "later"


def list_incoming(session, actor):
    from app.modules.forecasting import service as fc
    today = clock.today()
    rows = session.execute(select(IncomingSupply, Item).join(Item, Item.id == IncomingSupply.item_id)
                           .where(IncomingSupply.facility_id == actor.facility_id)
                           .order_by(IncomingSupply.expected_date)).all()
    stockout = {}
    out = []
    for r, i in rows:
        if i.id not in stockout:
            sd = fc.compute(session, actor.facility_id, i.id, today)["stockout_date"]
            stockout[i.id] = date.fromisoformat(sd) if sd else None
        out.append({"id": str(r.id), "item_id": str(i.id), "item_name": i.name, "quantity": r.quantity,
                    "expected_date": str(r.expected_date), "status": r.status,
                    "timing": incoming_timing(r.expected_date, stockout[i.id], today) if r.status == "confirmed" else None,
                    "stockout_date": str(stockout[i.id]) if stockout[i.id] else None})
    return out


def add_batch(session, actor, *, item_id, batch_number, nafdac_reg_no, expiry_date, quantity,
              packaging_condition, storage_declaration):
    _pharm(actor)
    if session.get(Item, item_id) is None:
        raise NotFound("Item not found.")
    if quantity is None or quantity < 0:
        raise Invalid("Quantity cannot be negative.")
    if packaging_condition not in ("sealed", "opened", "damaged", "unknown"):
        raise Invalid("Unknown packaging condition.")
    b = Batch(facility_id=actor.facility_id, item_id=item_id, batch_number=batch_number or None,
              nafdac_reg_no=nafdac_reg_no or None, expiry_date=expiry_date,
              quantity_on_hand=quantity, packaging_condition=packaging_condition,
              storage_declaration=storage_declaration or None, status="available")
    session.add(b)
    session.flush()
    from app.models import StockMovement
    session.add(StockMovement(batch_id=b.id, type="adjustment", quantity=quantity,
                              actor_user_id=actor.id))
    audit.record(session, actor, "inventory.batch_added", "batch", b.id,
                 {"item_id": str(item_id), "quantity": quantity})
    session.commit()
    return b


def add_dispensing(session, actor, *, item_id, record_date, quantity, stocked_out=False):
    _pharm(actor)
    if quantity is None or quantity < 0:
        raise Invalid("Quantity cannot be negative.")
    if record_date >= clock.today():
        raise Invalid("Record a day that has already finished.")
    if session.get(FacilityItemSetting, (actor.facility_id, item_id)) is None:
        raise Invalid("This item is not set up for your facility.")
    dup = session.execute(select(DispensingRecord).where(
        DispensingRecord.facility_id == actor.facility_id, DispensingRecord.item_id == item_id,
        DispensingRecord.record_date == record_date)).scalar_one_or_none()
    if dup:
        raise Conflict("A record already exists for that day.")
    r = DispensingRecord(facility_id=actor.facility_id, item_id=item_id, record_date=record_date,
                         quantity=quantity, stocked_out=stocked_out)
    session.add(r)
    audit.record(session, actor, "inventory.dispensing_added", "dispensing", None,
                 {"item_id": str(item_id), "date": str(record_date)})
    session.commit()
    return r


def create_procurement_draft(session, actor, item_id, quantity, via="manual"):
    """Draft only, never sent anywhere. No duplicate open drafts per item."""
    _pharm(actor)
    if quantity is None or quantity <= 0:
        raise Invalid("Quantity must be positive.")
    existing = session.execute(select(ProcurementDraft).where(
        ProcurementDraft.facility_id == actor.facility_id, ProcurementDraft.item_id == item_id,
        ProcurementDraft.status == "draft")).scalar_one_or_none()
    if existing:
        return existing, False
    d = ProcurementDraft(facility_id=actor.facility_id, item_id=item_id, quantity=quantity,
                         created_by=actor.id, created_via=via)
    session.add(d)
    session.flush()
    audit.record(session, actor, "procurement.draft_created", "procurement_draft", d.id,
                 {"item_id": str(item_id), "quantity": quantity, "via": via})
    session.commit()
    return d, True


def list_drafts(session, actor):
    rows = session.execute(select(ProcurementDraft, Item).join(Item, Item.id == ProcurementDraft.item_id)
                           .where(ProcurementDraft.facility_id == actor.facility_id)
                           .order_by(ProcurementDraft.created_at.desc())).all()
    return [{"id": str(d.id), "item_id": str(i.id), "item_name": i.name, "quantity": d.quantity,
             "status": d.status, "created_via": d.created_via,
             "created_at": d.created_at.isoformat(),
             "note": "Draft only. Never sent to any supplier."} for d, i in rows]
