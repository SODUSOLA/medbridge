"""Safe exchange: donor search, expiry rescue offers, transfer state machine.
All business rules live here. Row-lock order: transfer row, then donor batches ORDER BY id."""
import hashlib
import json
import math
from datetime import timedelta
from decimal import Decimal

from sqlalchemy import or_, select

from app.core import clock
from app.core.errors import Conflict, Forbidden, Invalid, NotFound
from app.models import (Batch, Facility, FacilityItemSetting, Item, StockMovement, Transfer,
                        TransferEvent, TransferLine, User)
from app.modules.audit import service as audit
from app.modules.forecasting import service as fc
from app.modules.inventory import service as inv
from app.modules.stock_plan import service as sp

DEFAULT_RADIUS_KM = 20.0
EXPIRY_HOURS = 2
DECLINE_COOLDOWN_HOURS = 24
NOT_ROAD = "Straight-line distance, not road distance."
SAFE_NOTE = "Safe quantity after protecting the donor's forecast need and safety stock."


def haversine_km(lat1, lon1, lat2, lon2) -> float:
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def require_pharmacist(actor: User):
    if actor.role != "pharmacist" or not actor.is_active or not actor.facility_id:
        raise Forbidden("Only a pharmacist at a facility can do this.")


# ---------------------------------------------------------------- allocation helpers
def _receiver_capacity(session, receiver_id, item_id, expiry, allocated_so_far, today):
    """How much the receiver can use before `expiry`, on top of stock expiring on/before it."""
    f, _, _ = fc.daily_forecast(session, receiver_id, item_id, today)
    if f is None or f <= 0:
        return 0
    days = (expiry - today).days
    existing = session.execute(select(Batch).where(
        Batch.facility_id == receiver_id, Batch.item_id == item_id)).scalars().all()
    existing_q = sum(inv.free_qty(b) for b in existing
                     if inv.is_usable(b, today) and b.expiry_date <= expiry)
    return max(0, math.floor(f * days) - existing_q - allocated_so_far)


def allocate_shortage(session, donor_id, item, qty, receiver_id, today=None):
    """Earliest-expiry-first lines from eligible donor batches, capped by Safe-to-Share and
    by what the receiver can use before expiry. Returns [(batch, qty)]."""
    today = today or clock.today()
    info = fc.compute(session, donor_id, item.id, today)
    if not info["daily_forecast"] or info["daily_forecast"] <= 0:
        return []
    remaining = min(qty, info["safe_to_share"])
    batches = session.execute(select(Batch).where(
        Batch.facility_id == donor_id, Batch.item_id == item.id)
        .order_by(Batch.expiry_date, Batch.id)).scalars().all()
    lines, allocated = [], 0
    for b in batches:
        if remaining <= 0:
            break
        if not inv.is_usable(b, today) or inv.eligibility_reasons(b, item, today):
            continue
        cap = _receiver_capacity(session, receiver_id, item.id, b.expiry_date, allocated, today)
        take = min(inv.free_qty(b), remaining, cap)
        if take > 0:
            lines.append((b, take))
            remaining -= take
            allocated += take
    # long-range donor protection (only when the donor has a usable restock plan); never raises the limit
    chk = sp.donor_check(session, donor_id, item.id, lines, today)
    if chk.get("available") and not chk["ok"]:
        lines = sp.trim_lines(lines, chk["max_quantity"])
    return lines


def batch_excess(session, donor_id, item_id, today=None) -> dict:
    """4.4: sequential use of the donor's batches by expiry. Returns {batch_id: excess}."""
    today = today or clock.today()
    f, _, _ = fc.daily_forecast(session, donor_id, item_id, today, donor=True)
    if not f or f <= 0:
        return {}
    batches = session.execute(select(Batch).where(
        Batch.facility_id == donor_id, Batch.item_id == item_id)
        .order_by(Batch.expiry_date, Batch.id)).scalars().all()
    used_before, out = 0, {}
    for b in batches:
        if not inv.is_usable(b, today):
            continue
        days = (b.expiry_date - today).days
        capacity = max(0, math.floor(f * days) - used_before)
        avail = inv.free_qty(b)
        used = min(avail, capacity)
        out[b.id] = avail - used
        used_before += used
    return out


def expiry_offer(session, donor_id, batch: Batch, taker_id, today=None, exclude_transfer_id=None) -> dict:
    today = today or clock.today()
    item = session.get(Item, batch.item_id)
    reasons = inv.eligibility_reasons(batch, item, today)
    base = {"excess": 0, "donor_safe": 0, "taker_capacity": 0, "offer": 0, "blocked": reasons}
    if reasons:
        return base
    excess = batch_excess(session, donor_id, batch.item_id, today).get(batch.id, 0)
    donor = fc.compute(session, donor_id, batch.item_id, today)
    note = None
    lr = sp.unused_by_batch(session, donor_id, batch.item_id, today, "high")
    chk = sp.donor_check(session, donor_id, batch.item_id, [(batch, inv.free_qty(batch))], today)
    if lr is not None:
        # long-range surplus: floor of the batch's unused quantity (high demand, confirmed deliveries only),
        # minus quantities already committed in open requests that are not reserved yet
        q = select(Transfer.quantity).where(Transfer.source_batch_id == batch.id, Transfer.status == "requested")
        if exclude_transfer_id is not None:
            q = q.where(Transfer.id != exclude_transfer_id)
        committed = sum(session.execute(q).scalars())
        excess = max(0, math.floor(lr.get(str(batch.id), 0)) - committed)
        if chk.get("available"):
            excess = min(excess, chk["max_quantity"])
        note = "long-range plan (high demand)"
    elif chk.get("applies") and not chk.get("available"):
        excess, note = 0, chk["label"]          # schedule but no usable projection: no long-range surplus
    else:
        note = "short-term estimate"
    tf, _, _ = fc.daily_forecast(session, taker_id, batch.item_id, today)
    if not tf or tf <= 0:
        return {**base, "excess": excess, "donor_safe": donor["safe_to_share"]}
    days = (batch.expiry_date - today).days
    taker_stock = session.execute(select(Batch).where(
        Batch.facility_id == taker_id, Batch.item_id == batch.item_id)).scalars().all()
    on_or_before = sum(inv.free_qty(b) for b in taker_stock
                       if inv.is_usable(b, today) and b.expiry_date <= batch.expiry_date)
    cap = max(0, math.floor(tf * days) - on_or_before - fc.open_inbound_qty(session, taker_id, batch.item_id))
    offer = max(0, min(excess, donor["safe_to_share"], cap))
    return {"excess": excess, "donor_safe": donor["safe_to_share"], "taker_capacity": cap,
            "offer": offer, "blocked": [], "basis": note}


# ---------------------------------------------------------------- discovery
def _nearby(session, facility_id, radius_km):
    me = session.get(Facility, facility_id)
    out = []
    for f in session.execute(select(Facility).where(Facility.id != facility_id)).scalars():
        d = haversine_km(me.latitude, me.longitude, f.latitude, f.longitude)
        if d <= radius_km:
            out.append((f, d))
    return out


def find_donors(session, actor, item_id, quantity, radius_km=DEFAULT_RADIUS_KM, today=None) -> dict:
    require_pharmacist(actor)
    today = today or clock.today()
    item = session.get(Item, item_id)
    if item is None:
        raise NotFound("Item not found.")
    if quantity <= 0:
        raise Invalid("Quantity must be positive.")
    cutoff = clock.now() - timedelta(hours=DECLINE_COOLDOWN_HOURS)
    declined = {r for r in session.execute(select(Transfer.donor_facility_id).where(
        Transfer.receiver_facility_id == actor.facility_id, Transfer.item_id == item_id,
        Transfer.status == "declined", Transfer.updated_at >= cutoff)).scalars()}
    pending = {r for r in session.execute(select(Transfer.donor_facility_id).where(
        Transfer.receiver_facility_id == actor.facility_id, Transfer.item_id == item_id,
        Transfer.status.in_(("requested", "donor_approved", "accepted")))).scalars()}
    cands, checks = [], {}
    for fac, dist in sorted(_nearby(session, actor.facility_id, radius_km), key=lambda x: x[1]):
        if fac.id in declined or fac.id in pending:  # no second open request to the same donor
            continue
        lines = allocate_shortage(session, fac.id, item, quantity, actor.facility_id, today)
        offer = sum(q for _, q in lines)
        if offer > 0:
            chk = sp.donor_check(session, fac.id, item.id, lines, today)
            checks[str(fac.id)] = "applied" if chk.get("available") else chk["label"]
            cands.append({"facility_id": str(fac.id), "name": fac.name,
                          "distance_km": round(dist, 1), "offerable": offer})
    full = [c for c in cands if c["offerable"] >= quantity]  # already nearest first
    if full:
        plan = [{**full[0], "quantity": quantity}]
    else:
        plan, left = [], quantity
        for c in sorted(cands, key=lambda c: -c["offerable"])[:3]:
            take = min(c["offerable"], left)
            plan.append({**c, "quantity": take})
            left -= take
            if left <= 0:
                break
    covered = sum(p["quantity"] for p in plan)
    return {"item_id": str(item_id), "requested": quantity, "candidates": cands, "plan": plan, "long_range_checks": checks,
            "covered": covered, "uncovered": max(0, quantity - covered),
            "distance_note": NOT_ROAD, "quantity_note": SAFE_NOTE,
            "registration_note": "A NAFDAC registration number being present does not verify it."}


def find_takers(session, actor, batch_id, radius_km=DEFAULT_RADIUS_KM, today=None) -> dict:
    require_pharmacist(actor)
    today = today or clock.today()
    batch = session.get(Batch, batch_id)
    if batch is None or batch.facility_id != actor.facility_id:
        raise NotFound("Batch not found.")
    takers, basis = [], None
    for fac, dist in sorted(_nearby(session, actor.facility_id, radius_km), key=lambda x: x[1]):
        o = expiry_offer(session, actor.facility_id, batch, fac.id, today)
        basis = o.get("basis") or basis
        if o["offer"] > 0:
            takers.append({"facility_id": str(fac.id), "name": fac.name,
                           "distance_km": round(dist, 1), "offerable": o["offer"]})
    return {"batch_id": str(batch_id), "takers": takers, "distance_note": NOT_ROAD,
            "quantity_note": "Quantity the taker can use before this batch expires.",
            "basis": basis}


# ---------------------------------------------------------------- loading and locking
def _lock_batches(session, facility_id, item_id):
    return session.execute(select(Batch).where(
        Batch.facility_id == facility_id, Batch.item_id == item_id)
        .order_by(Batch.id).with_for_update()
        .execution_options(populate_existing=True)).scalars().all()


def _lines(session, t):
    return session.execute(select(TransferLine).where(TransferLine.transfer_id == t.id)
                           .order_by(TransferLine.id)).scalars().all()


def _move(session, batch, line, typ, qty, actor):
    session.add(StockMovement(batch_id=batch.id, transfer_line_id=line.id if line else None,
                              type=typ, quantity=qty, actor_user_id=getattr(actor, "id", None)))


def _release(session, t, actor):
    lines = _lines(session, t)
    if not lines:
        return
    batches = {b.id: b for b in _lock_batches(session, t.donor_facility_id, t.item_id)}
    for ln in lines:
        b = batches[ln.batch_id]
        b.quantity_reserved -= ln.quantity
        _move(session, b, ln, "release", ln.quantity, actor)


def _expire_if_due(session, t):
    if t.status in ("requested", "donor_approved") and t.expires_at and t.expires_at <= clock.now():
        _release(session, t, None)
        t.status, t.status_reason, t.updated_at = "expired", "Time limit passed", clock.now()
        _event(session, t, "expired", None)
        audit.record(session, None, "transfer.expired", "transfer", t.id,
                     {"item_id": str(t.item_id)}, facility_id=t.donor_facility_id)
        session.commit()


def load(session, actor, transfer_id, lock=False) -> Transfer:
    """404 for non-participants; applies lazy expiry."""
    q = select(Transfer).where(Transfer.id == transfer_id)
    if lock:
        q = q.with_for_update().execution_options(populate_existing=True)
    t = session.execute(q).scalar_one_or_none()
    if t is None or actor.facility_id not in (t.donor_facility_id, t.receiver_facility_id):
        raise NotFound("Transfer not found.")
    _expire_if_due(session, t)
    if t.status == "expired":
        session.refresh(t)
    return t


# ---------------------------------------------------------------- create
def create_transfer(session, actor, *, kind, item_id, counterparty_id, quantity,
                    idempotency_key, batch_id=None, via="manual") -> tuple[Transfer, bool]:
    """Returns (transfer, created). Shortage: actor is receiver. Expiry rescue: actor is donor."""
    require_pharmacist(actor)
    if not idempotency_key:
        raise Invalid("Idempotency-Key is required.")
    if kind not in ("shortage", "expiry_rescue"):
        raise Invalid("Unknown transfer kind.")
    if quantity is None or quantity <= 0:
        raise Invalid("Quantity must be positive.")
    body = {"kind": kind, "item_id": str(item_id), "counterparty_id": str(counterparty_id),
            "quantity": quantity, "batch_id": str(batch_id) if batch_id else None}
    h = hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()
    prev = session.execute(select(Transfer).where(
        Transfer.created_by == actor.id, Transfer.idempotency_key == idempotency_key)).scalar_one_or_none()
    if prev:
        if prev.request_hash != h:
            raise Conflict("This Idempotency-Key was already used with a different request.")
        return prev, False
    item = session.get(Item, item_id)
    if item is None:
        raise NotFound("Item not found.")
    if counterparty_id == actor.facility_id or session.get(Facility, counterparty_id) is None:
        raise Invalid("Choose a different, valid facility.")
    today = clock.today()
    if kind == "shortage":
        donor_id, receiver_id, src = counterparty_id, actor.facility_id, None
        # lock the receiver's settings row so repeated runs cannot double-request
        session.execute(select(FacilityItemSetting).where(
            FacilityItemSetting.facility_id == receiver_id,
            FacilityItemSetting.item_id == item_id).with_for_update()).scalar_one_or_none()
        info = fc.compute(session, receiver_id, item_id, today)
        if quantity > info["remaining_to_request"]:
            raise Conflict("Quantity exceeds what is still needed.",
                           {"remaining_to_request": info["remaining_to_request"]})
        offer = sum(q for _, q in allocate_shortage(session, donor_id, item, quantity, receiver_id, today))
        if quantity > offer:
            raise Conflict("The donor cannot safely offer this quantity.", {"offerable": offer})
    else:
        donor_id, receiver_id = actor.facility_id, counterparty_id
        batch = session.get(Batch, batch_id) if batch_id else None
        if batch is None or batch.facility_id != donor_id or batch.item_id != item_id:
            raise NotFound("Source batch not found.")
        src = batch.id
        o = expiry_offer(session, donor_id, batch, receiver_id, today)
        if quantity > o["offer"]:
            raise Conflict("The taker cannot use this quantity before expiry.", {"offer": o["offer"]})
    t = Transfer(kind=kind, item_id=item_id, donor_facility_id=donor_id,
                 receiver_facility_id=receiver_id, quantity=quantity, status="requested",
                 created_by=actor.id, created_via=via, idempotency_key=idempotency_key,
                 request_hash=h, source_batch_id=src,
                 expires_at=clock.now() + timedelta(hours=EXPIRY_HOURS))
    session.add(t)
    session.flush()
    _event(session, t, "requested", actor, agent=(via == "agent"))
    audit.record(session, actor, "transfer.requested", "transfer", t.id,
                 {"kind": kind, "item_id": str(item_id), "quantity": quantity, "via": via},
                 facility_id=actor.facility_id)
    session.commit()
    return t, True


# ---------------------------------------------------------------- actions
def _event(session, t, etype, actor, *, note=None, expected=None, agent=False):
    """Insert-only event, written in the same transaction as the change."""
    atype = "agent" if agent else ("system" if actor is None else "user")
    session.add(TransferEvent(
        transfer_id=t.id, event_type=etype, actor_type=atype,
        actor_user_id=actor.id if (actor is not None and atype == "user") else None,
        facility_id=actor.facility_id if actor is not None else None,
        note=(note or "").strip()[:500] or None, expected_arrival=expected))


def _need_check(flag, msg):
    if flag is not True:
        raise Invalid(msg)


def _bad(t, action):
    raise Conflict(f"Cannot {action} a transfer that is {t.status}.", {"status": t.status})


def donor_approve(session, actor, transfer_id, physical_check_confirmed):
    require_pharmacist(actor)
    t = load(session, actor, transfer_id, lock=True)
    if actor.facility_id != t.donor_facility_id:
        raise Forbidden("Only the donor facility's pharmacist can approve.")
    if t.status == "donor_approved":
        return t
    if t.status != "requested":
        _bad(t, "approve")
    _need_check(physical_check_confirmed,
                "Confirm you physically checked batch, expiry, storage and packaging.")
    item = session.get(Item, t.item_id)
    _lock_batches(session, t.donor_facility_id, t.item_id)
    today = clock.today()
    if t.kind == "shortage":
        lines = allocate_shortage(session, t.donor_facility_id, item, t.quantity,
                                  t.receiver_facility_id, today)
    else:
        b = session.get(Batch, t.source_batch_id)
        o = expiry_offer(session, t.donor_facility_id, b, t.receiver_facility_id, today, exclude_transfer_id=t.id)
        lines = [(b, t.quantity)] if o["offer"] >= t.quantity else []
    if sum(q for _, q in lines) < t.quantity:
        session.rollback()
        raise Conflict("Not enough stock can be safely shared any more. Nothing was reserved.")
    if t.kind == "expiry_rescue":
        lines = [(lines[0][0], t.quantity)]
    for b, q in lines:
        ln = TransferLine(transfer_id=t.id, batch_id=b.id, quantity=q)
        session.add(ln)
        session.flush()
        b.quantity_reserved += q
        _move(session, b, ln, "reserve", q, actor)
    t.status, t.donor_approved_by = "donor_approved", actor.id
    t.donor_approved_at = t.updated_at = clock.now()
    _event(session, t, "donor_approved", actor)
    audit.record(session, actor, "transfer.donor_approved", "transfer", t.id,
                 {"physical_check_confirmed": True, "lines": len(lines)})
    session.commit()
    return t


def accept(session, actor, transfer_id):
    require_pharmacist(actor)
    t = load(session, actor, transfer_id, lock=True)
    if actor.facility_id != t.receiver_facility_id:
        raise Forbidden("Only the receiving facility's pharmacist can accept.")
    if t.status == "accepted":
        return t
    if t.status != "donor_approved":
        _bad(t, "accept")
    t.status, t.receiver_approved_by = "accepted", actor.id
    t.receiver_approved_at = t.updated_at = clock.now()
    _event(session, t, "accepted", actor)
    audit.record(session, actor, "transfer.accepted", "transfer", t.id, {})
    session.commit()
    return t


def decline(session, actor, transfer_id, reason):
    require_pharmacist(actor)
    t = load(session, actor, transfer_id, lock=True)
    if t.status == "declined":
        return t
    if t.status == "requested":
        allowed = actor.facility_id == t.donor_facility_id
    elif t.status == "donor_approved":
        allowed = actor.facility_id in (t.donor_facility_id, t.receiver_facility_id)
    else:
        _bad(t, "decline")
    if not allowed:
        raise Forbidden("You cannot decline this transfer.")
    _release(session, t, actor)
    t.status, t.status_reason, t.updated_at = "declined", (reason or "")[:500], clock.now()
    _event(session, t, "declined", actor, note=reason)
    audit.record(session, actor, "transfer.declined", "transfer", t.id, {"has_reason": bool(reason)})
    session.commit()
    return t


def cancel(session, actor, transfer_id, reason):
    require_pharmacist(actor)
    t = load(session, actor, transfer_id, lock=True)
    if t.status == "cancelled":
        return t
    if t.status not in ("requested", "donor_approved", "accepted"):
        _bad(t, "cancel")
    _release(session, t, actor)
    t.status, t.status_reason, t.updated_at = "cancelled", (reason or "")[:500], clock.now()
    _event(session, t, "cancelled", actor, note=reason)
    audit.record(session, actor, "transfer.cancelled", "transfer", t.id, {"has_reason": bool(reason)})
    session.commit()
    return t


def dispatch(session, actor, transfer_id, physical_check_confirmed, expected_arrival=None):
    require_pharmacist(actor)
    t = load(session, actor, transfer_id, lock=True)
    if actor.facility_id != t.donor_facility_id:
        raise Forbidden("Only the donor facility's pharmacist can dispatch.")
    if t.status == "dispatched":
        return t
    if t.status != "accepted":
        _bad(t, "dispatch")
    if t.donor_approved_by is None or t.receiver_approved_by is None:
        raise Conflict("Both approvals are required before dispatch.")
    if t.fulfilment_stage != "ready_for_pickup":
        raise Conflict("Mark the order ready for pickup before dispatch.")
    if expected_arrival is not None and expected_arrival <= clock.now():
        raise Invalid("Expected arrival must be in the future.")
    _need_check(physical_check_confirmed,
                "Confirm you physically checked batch, expiry, storage and packaging.")
    item = session.get(Item, t.item_id)
    batches = {b.id: b for b in _lock_batches(session, t.donor_facility_id, t.item_id)}
    today = clock.today()
    lines = _lines(session, t)
    info = fc.compute(session, t.donor_facility_id, t.item_id, today)
    problems = []
    for ln in lines:
        b = batches[ln.batch_id]
        problems += inv.eligibility_reasons(b, item, today, check_shelf_life=False)
        if b.quantity_reserved < ln.quantity or b.quantity_on_hand < ln.quantity:
            problems.append("reserved stock mismatch")
    if info["protected"] is None or info["available"] < info["protected"]:
        problems.append("dispatch would leave the donor below its protected stock")
    chk = sp.donor_check(session, t.donor_facility_id, t.item_id,
                         [(batches[ln.batch_id], ln.quantity) for ln in lines], today, already_reserved=True)
    if chk.get("available") and not chk["ok"]:
        problems.append("dispatch would break the donor's long-range stock plan")
    if problems:
        session.rollback()
        raise Conflict("Dispatch blocked. Staff may cancel this transfer.",
                       {"problems": sorted(set(problems))})
    for ln in lines:
        b = batches[ln.batch_id]
        b.quantity_on_hand -= ln.quantity
        b.quantity_reserved -= ln.quantity
        _move(session, b, ln, "dispatch", ln.quantity, actor)
    t.status, t.dispatched_by = "dispatched", actor.id
    t.dispatched_at = t.updated_at = clock.now()
    t.expected_arrival = expected_arrival
    _event(session, t, "dispatched", actor, expected=expected_arrival)
    audit.record(session, actor, "transfer.dispatched", "transfer", t.id,
                 {"physical_check_confirmed": True})
    session.commit()
    return t


def _receive_lines(session, t, actor, status, movement_type):
    for ln in _lines(session, t):
        if session.execute(select(Batch.id).where(Batch.source_transfer_line_id == ln.id)).first():
            continue
        src = session.get(Batch, ln.batch_id)
        nb = Batch(facility_id=t.receiver_facility_id, item_id=t.item_id,
                   batch_number=src.batch_number, nafdac_reg_no=src.nafdac_reg_no,
                   expiry_date=src.expiry_date, quantity_on_hand=ln.quantity,
                   status=status, packaging_condition=src.packaging_condition,
                   storage_declaration=src.storage_declaration, source_transfer_line_id=ln.id)
        session.add(nb)
        session.flush()
        _move(session, nb, ln, movement_type, ln.quantity, actor)


def receive(session, actor, transfer_id, receipt_check_confirmed):
    require_pharmacist(actor)
    t = load(session, actor, transfer_id, lock=True)
    if actor.facility_id != t.receiver_facility_id:
        raise Forbidden("Only the receiving facility's pharmacist can confirm receipt.")
    if t.status == "received":
        return t
    if t.status != "dispatched":
        _bad(t, "receive")
    if t.fulfilment_stage != "arrived":
        raise Conflict("Record that the delivery has arrived first.")
    _need_check(receipt_check_confirmed, "Confirm you checked the delivery on receipt.")
    _receive_lines(session, t, actor, "available", "receive")
    t.status, t.received_by = "received", actor.id
    t.received_at = t.updated_at = clock.now()
    _event(session, t, "received", actor)
    audit.record(session, actor, "transfer.received", "transfer", t.id,
                 {"receipt_check_confirmed": True})
    session.commit()
    return t


def reject_receipt(session, actor, transfer_id, reason):
    require_pharmacist(actor)
    t = load(session, actor, transfer_id, lock=True)
    if actor.facility_id != t.receiver_facility_id:
        raise Forbidden("Only the receiving facility's pharmacist can reject at receipt.")
    if t.status == "rejected_at_receipt":
        return t
    if t.status != "dispatched":
        _bad(t, "reject")
    if t.fulfilment_stage != "arrived":
        raise Conflict("Record that the delivery has arrived first.")
    _receive_lines(session, t, actor, "quarantined", "quarantine_receive")
    t.status, t.status_reason, t.updated_at = "rejected_at_receipt", (reason or "")[:500], clock.now()
    _event(session, t, "rejected_at_receipt", actor, note=reason)
    audit.record(session, actor, "transfer.rejected_at_receipt", "transfer", t.id,
                 {"has_reason": bool(reason)})
    session.commit()
    return t


# ---------------------------------------------------------------- fulfilment tracking
# Status updates recorded by staff. Stage changes never move stock.
OPEN_STATES = ("requested", "donor_approved", "accepted", "dispatched")


def _donor_side(actor, t):
    require_pharmacist(actor)
    if actor.facility_id != t.donor_facility_id:
        raise Forbidden("Only the donor facility's pharmacist can do this.")


def mark_preparing(session, actor, transfer_id):
    t = load(session, actor, transfer_id, lock=True)
    _donor_side(actor, t)
    if t.status == "accepted" and t.fulfilment_stage == "preparing":
        return t
    if t.status != "accepted" or t.fulfilment_stage is not None:
        _bad(t, "start preparing")
    t.fulfilment_stage, t.updated_at = "preparing", clock.now()
    _event(session, t, "preparing", actor)
    audit.record(session, actor, "transfer.preparing", "transfer", t.id, {})
    session.commit()
    return t


def mark_ready(session, actor, transfer_id):
    t = load(session, actor, transfer_id, lock=True)
    _donor_side(actor, t)
    if t.status == "accepted" and t.fulfilment_stage == "ready_for_pickup":
        return t
    if t.status != "accepted" or t.fulfilment_stage != "preparing":
        raise Conflict("Mark the order as preparing first.", {"status": t.status})
    t.fulfilment_stage, t.updated_at = "ready_for_pickup", clock.now()
    _event(session, t, "ready_for_pickup", actor)
    audit.record(session, actor, "transfer.ready_for_pickup", "transfer", t.id, {})
    session.commit()
    return t


def mark_arrived(session, actor, transfer_id):
    require_pharmacist(actor)
    t = load(session, actor, transfer_id, lock=True)
    if actor.facility_id != t.receiver_facility_id:
        raise Forbidden("Only the receiving facility's pharmacist can record arrival.")
    if t.fulfilment_stage == "arrived" and t.status in ("dispatched", "received", "rejected_at_receipt"):
        return t
    if t.status != "dispatched" or t.fulfilment_stage != "ready_for_pickup":
        _bad(t, "record arrival for")
    t.fulfilment_stage, t.updated_at = "arrived", clock.now()
    _event(session, t, "arrived", actor)
    audit.record(session, actor, "transfer.arrived", "transfer", t.id, {})
    session.commit()
    return t


def update_delay(session, actor, transfer_id, note, expected_arrival=None):
    t = load(session, actor, transfer_id, lock=True)
    _donor_side(actor, t)
    if t.status != "dispatched" or t.fulfilment_stage == "arrived":
        raise Conflict("Delay updates are only possible while the delivery is on its way.")
    if not (note or "").strip() and expected_arrival is None:
        raise Invalid("Add a note or a new expected arrival.")
    if expected_arrival is not None:
        if expected_arrival <= clock.now():
            raise Invalid("Expected arrival must be in the future.")
        t.expected_arrival = expected_arrival
    t.updated_at = clock.now()
    _event(session, t, "delay_update", actor, note=note, expected=expected_arrival)
    audit.record(session, actor, "transfer.delay_update", "transfer", t.id, {})
    session.commit()
    return t


def report_problem(session, actor, transfer_id, note):
    """Either side may report a problem on an open transfer. No status or stock change."""
    require_pharmacist(actor)
    t = load(session, actor, transfer_id, lock=True)
    if t.status not in OPEN_STATES:
        raise Conflict("This transfer is no longer open.", {"status": t.status})
    if not (note or "").strip():
        raise Invalid("Describe the problem.")
    _event(session, t, "problem_reported", actor, note=note)
    audit.record(session, actor, "transfer.problem_reported", "transfer", t.id, {})
    session.commit()
    return t


# ---------------------------------------------------------------- views (privacy)
STEPS = [("requested", "Requested"), ("donor_approved", "Donor approved"), ("accepted", "Receiver accepted"),
         ("preparing", "Preparing"), ("ready_for_pickup", "Ready for pickup"),
         ("dispatched", "Dispatched"), ("arrived", "Arrived"), ("received", "Received")]
TERMINAL = {"declined": "Declined", "cancelled": "Cancelled", "expired": "Expired",
            "rejected_at_receipt": "Rejected at receipt"}


def _next_actions(actor, t) -> list[str]:
    if actor.role != "pharmacist":
        return []
    donor = actor.facility_id == t.donor_facility_id
    st, stage = t.status, t.fulfilment_stage
    a: list[str] = []
    if st == "requested":
        a = ["donor_approve", "decline", "cancel"] if donor else ["cancel"]
    elif st == "donor_approved":
        a = ["decline", "cancel"] if donor else ["accept", "decline", "cancel"]
    elif st == "accepted":
        if donor:
            a = {None: ["mark_preparing"], "preparing": ["mark_ready"],
                 "ready_for_pickup": ["dispatch"]}.get(stage, [])
        a = a + ["cancel"]
    elif st == "dispatched":
        if donor and stage != "arrived":
            a = ["update_delay"]
        if not donor:
            a = ["mark_arrived"] if stage != "arrived" else ["receive", "reject_receipt"]
    if st in OPEN_STATES:
        a = a + ["report_problem"]
    return a


def view(session, actor, t: Transfer) -> dict:
    donor = session.get(Facility, t.donor_facility_id)
    recv = session.get(Facility, t.receiver_facility_id)
    item = session.get(Item, t.item_id)
    is_donor = actor.facility_id == t.donor_facility_id
    events = session.execute(select(TransferEvent).where(TransferEvent.transfer_id == t.id)
                             .order_by(TransferEvent.created_at, TransferEvent.id)).scalars().all()
    fnames = {donor.id: donor.name, recv.id: recv.name}
    done_at = {}
    for e in events:
        done_at.setdefault(e.event_type, e.created_at)
    steps, current_set = [], False
    for key, label in STEPS:
        if key in done_at:
            steps.append({"key": key, "label": label, "state": "done", "at": done_at[key].isoformat()})
        elif t.status in TERMINAL:
            steps.append({"key": key, "label": label, "state": "not_reached", "at": None})
        elif not current_set:
            current_set = True
            steps.append({"key": key, "label": label, "state": "current", "at": None})
        else:
            steps.append({"key": key, "label": label, "state": "upcoming", "at": None})
    if t.status == "rejected_at_receipt":  # the last step is replaced, never shown as completed
        steps = [x for x in steps if x["key"] != "received"]
    terminal = None
    if t.status in TERMINAL:
        terminal = {"key": t.status, "label": TERMINAL[t.status],
                    "at": done_at[t.status].isoformat() if t.status in done_at else None}
    overdue = bool(t.status == "dispatched" and t.fulfilment_stage != "arrived"
                   and t.expected_arrival and t.expected_arrival <= clock.now())
    out = {
        "id": str(t.id), "kind": t.kind, "status": t.status, "item_id": str(t.item_id),
        "item_name": item.name, "quantity": t.quantity, "created_via": t.created_via,
        "donor": {"id": str(donor.id), "name": donor.name},
        "receiver": {"id": str(recv.id), "name": recv.name},
        "my_side": "donor" if is_donor else "receiver",
        "expires_at": t.expires_at.isoformat() if t.expires_at else None,
        "created_at": t.created_at.isoformat() if t.created_at else None,
        "status_reason": t.status_reason,
        "fulfilment_stage": t.fulfilment_stage,
        "expected_arrival": t.expected_arrival.isoformat() if t.expected_arrival else None,
        "overdue": overdue,
        "overdue_note": "Expected arrival has passed and arrival is not recorded." if overdue else None,
        "steps": steps, "terminal": terminal,
        "events": [{"event_type": e.event_type, "actor_type": e.actor_type,
                    "facility_name": fnames.get(e.facility_id), "note": e.note,
                    "expected_arrival": e.expected_arrival.isoformat() if e.expected_arrival else None,
                    "created_at": e.created_at.isoformat()} for e in events],
        "next_actions": _next_actions(actor, t),
        "tracking_label": "Status updates recorded by staff, not live GPS tracking.",
        "lines": [],
    }
    if t.status not in ("requested",):  # batch details only after donor approval, this transfer only
        for ln in _lines(session, t):
            b = session.get(Batch, ln.batch_id)
            out["lines"].append({"batch_number": b.batch_number, "expiry_date": str(b.expiry_date),
                                 "nafdac_reg_no": b.nafdac_reg_no,
                                 "storage_declaration": b.storage_declaration,
                                 "packaging_condition": b.packaging_condition, "quantity": ln.quantity})
    if is_donor and t.status in ("requested", "donor_approved", "accepted"):
        out["donor_calc"] = fc.compute(session, t.donor_facility_id, t.item_id)
    else:
        out["safe_note"] = SAFE_NOTE
    return out


def list_transfers(session, actor) -> list[dict]:
    if actor.facility_id is None:
        return []
    ts = session.execute(select(Transfer).where(or_(
        Transfer.donor_facility_id == actor.facility_id,
        Transfer.receiver_facility_id == actor.facility_id))
        .order_by(Transfer.created_at.desc())).scalars().all()
    for t in ts:
        _expire_if_due(session, t)
    return [view(session, actor, t) for t in ts]
