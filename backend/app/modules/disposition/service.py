"""Safe disposition: rule-based route suggestions, person-confirmed, handover record.
The platform routes and records waste. It does not treat it."""
from sqlalchemy import select

from app.core import clock
from app.core.errors import Conflict, Forbidden, Invalid, NotFound
from app.models import Batch, DispositionRecord, Handler, Item, StockMovement
from app.modules.audit import service as audit
from app.modules.inventory import service as inv

ROUTES = ("reuse", "quarantine", "regulated_disposal", "recycle")
YNU = ("yes", "no", "unknown")
PACK = ("sealed", "opened", "damaged", "unknown")
REUSE_CATS = ("medicine", "test_kit", "gloves", "sharps", "sterile_supply")
OPENED_CATS = ("gloves", "sharps", "sterile_supply")
HANDLER_FOR = {"regulated_disposal": "disposal", "recycle": "recycler"}


def classify(category: str, facts: dict) -> dict:
    """First matching rule wins (4.7). facts: expired, recalled, contamination,
    packaging_condition, hazardous, unused, expiry_known_future."""
    cont = facts.get("contamination", "unknown")
    pack = facts.get("packaging_condition", "unknown")
    haz = facts.get("hazardous", "unknown")
    QD = ["quarantine", "regulated_disposal"]
    if cont == "yes":
        return _r("D1", "regulated_disposal", ["regulated_disposal"])
    if facts.get("recalled"):
        return _r("D2", "quarantine", QD)
    if facts.get("expired"):
        return _r("D3", "regulated_disposal", ["regulated_disposal"])
    if cont == "unknown" or pack in ("damaged", "unknown"):
        return _r("D4", "quarantine", QD)
    if category in OPENED_CATS and pack == "opened":
        return _r("D5", "regulated_disposal", ["regulated_disposal", "quarantine"])
    if (category in REUSE_CATS and pack == "sealed" and facts.get("unused") is True
            and cont == "no" and facts.get("expiry_known_future")):
        return _r("D6", "reuse", ["reuse", "quarantine", "regulated_disposal"])
    if category in ("packaging", "lab_plastic") and cont == "no" and haz == "no":
        return _r("D7", "recycle", ["recycle", "quarantine", "regulated_disposal"])
    return _r("D8", "quarantine", QD)


def _r(code, suggested, allowed):
    return {"rule_code": code, "suggested_route": suggested, "allowed_routes": allowed}


RULE_TEXT = {
    "D1": "Contaminated: regulated disposal only.",
    "D2": "Recalled: quarantine, or regulated disposal.",
    "D3": "Expired: regulated disposal only. Never reused or recycled.",
    "D4": "Contamination unknown or packaging damaged/unknown: quarantine first.",
    "D5": "Opened gloves, sharps or sterile supply: never reused.",
    "D6": "Sealed, unused, clean, unexpired: may be reused if transfer rules pass.",
    "D7": "Clean packaging or non-hazardous lab plastic: recycling after staff confirm.",
    "D8": "No other rule matched: quarantine until staff decide.",
}


def _can_flag(actor):
    if actor.role not in ("pharmacist", "waste_officer") or not actor.facility_id:
        raise Forbidden("Only a pharmacist or waste officer can flag items.")


def _officer(actor):
    # PRD: the waste officer may be the pharmacist. Both can confirm, hand over and close.
    if actor.role not in ("waste_officer", "pharmacist") or not actor.facility_id:
        raise Forbidden("Only a waste officer or pharmacist at this facility can do this.")


def _get(session, actor, rid, lock=False):
    q = select(DispositionRecord).where(DispositionRecord.id == rid)
    if lock:
        q = q.with_for_update().execution_options(populate_existing=True)
    r = session.execute(q).scalar_one_or_none()
    if r is None or r.facility_id != actor.facility_id:
        raise NotFound("Record not found.")
    return r


def view(session, r: DispositionRecord) -> dict:
    h = session.get(Handler, r.handler_id) if r.handler_id else None
    return {"id": str(r.id), "batch_id": str(r.batch_id) if r.batch_id else None,
            "description": r.description, "category": r.category, "quantity": r.quantity,
            "unit": r.unit, "facts": r.facts, "rule_code": r.rule_code,
            "rule_text": RULE_TEXT[r.rule_code], "suggested_route": r.suggested_route,
            "allowed_routes": r.allowed_routes, "confirmed_route": r.confirmed_route,
            "status": r.status, "change_reason": r.change_reason,
            "handler": {"id": str(h.id), "name": h.name} if h else None,
            "certificate_reference": r.certificate_reference,
            "created_at": r.created_at.isoformat(),
            "confirmed_at": r.confirmed_at.isoformat() if r.confirmed_at else None,
            "handed_over_at": r.handed_over_at.isoformat() if r.handed_over_at else None,
            "closed_at": r.closed_at.isoformat() if r.closed_at else None}


def list_records(session, actor):
    if not actor.facility_id:
        return []
    rs = session.execute(select(DispositionRecord).where(
        DispositionRecord.facility_id == actor.facility_id)
        .order_by(DispositionRecord.created_at.desc())).scalars().all()
    return [view(session, r) for r in rs]


def flag(session, actor, *, batch_id=None, description=None, category=None, quantity=None,
         unit="unit", contamination="unknown", hazardous="unknown", unused=False,
         packaging_condition=None):
    _can_flag(actor)
    if contamination not in YNU or hazardous not in YNU:
        raise Invalid("contamination and hazardous must be yes, no or unknown.")
    today = clock.today()
    if batch_id:
        b = session.execute(select(Batch).where(Batch.id == batch_id).with_for_update()
                            .execution_options(populate_existing=True)).scalar_one_or_none()
        if b is None or b.facility_id != actor.facility_id:
            raise NotFound("Batch not found.")
        if b.quantity_reserved > 0:
            raise Conflict("This batch has reserved stock. Cancel the transfer first.")
        if b.status == "disposed":
            raise Conflict("This batch has already been removed from stock.")
        open_rec = session.execute(select(DispositionRecord.id).where(
            DispositionRecord.batch_id == b.id,
            DispositionRecord.status.in_(("flagged", "confirmed", "handed_over")))).first()
        if open_rec:
            raise Conflict("This batch already has an open disposition record.")
        item = session.get(Item, b.item_id)
        category, description, quantity, unit = item.category, item.name, b.quantity_on_hand, item.unit
        packaging_condition = b.packaging_condition
        facts = {"expired": inv.is_expired(b, today), "recalled": b.status == "recalled",
                 "contamination": contamination, "packaging_condition": packaging_condition,
                 "hazardous": hazardous, "unused": bool(unused),
                 "expiry_known_future": bool(b.expiry_date and b.expiry_date > today)}
        if b.status == "available":
            b.status = "quarantined"  # flagging quarantines the whole batch
    else:
        if not description or not category or not quantity or quantity <= 0:
            raise Invalid("Describe the item, choose a category and give a quantity.")
        if packaging_condition not in PACK:
            raise Invalid("Choose a packaging condition.")
        facts = {"expired": False, "recalled": False, "contamination": contamination,
                 "packaging_condition": packaging_condition, "hazardous": hazardous,
                 "unused": bool(unused), "expiry_known_future": False}
    c = classify(category, facts)
    r = DispositionRecord(facility_id=actor.facility_id, batch_id=batch_id, description=description,
                          category=category, quantity=quantity, unit=unit, facts=facts, **c)
    session.add(r)
    session.flush()
    audit.record(session, actor, "disposition.flagged", "disposition", r.id,
                 {"rule_code": r.rule_code, "suggested_route": r.suggested_route})
    session.commit()
    return r


def confirm(session, actor, rid, route, reason=None):
    _officer(actor)
    r = _get(session, actor, rid, lock=True)
    if route not in r.allowed_routes:
        raise Invalid("That route is not allowed for this item.",
                      {"allowed_routes": r.allowed_routes})
    reassess = r.status == "confirmed" and r.confirmed_route == "quarantine"
    if r.status != "flagged" and not reassess:
        raise Conflict(f"Cannot confirm a record that is {r.status}.")
    if route != r.suggested_route and not (reason or "").strip():
        raise Invalid("Give a reason for changing the suggested route.")
    b = None
    if r.batch_id:
        b = session.execute(select(Batch).where(Batch.id == r.batch_id).with_for_update()
                            .execution_options(populate_existing=True)).scalar_one()
    if route == "reuse" and b is not None:
        if inv.is_expired(b) or b.status == "recalled":
            raise Invalid("An expired or recalled batch cannot be reused.")
        b.status = "available"  # transfer rules still apply
    r.confirmed_route, r.status = route, "confirmed"
    r.confirmed_by, r.confirmed_at = actor.id, clock.now()
    if reason:
        r.change_reason = reason[:500]
    audit.record(session, actor, "disposition.confirmed", "disposition", r.id,
                 {"route": route, "changed": route != r.suggested_route,
                  "reassessed": reassess})
    session.commit()
    return r


def handover(session, actor, rid, handler_id):
    _officer(actor)
    r = _get(session, actor, rid, lock=True)
    if r.status == "handed_over":
        return r
    if r.status != "confirmed" or r.confirmed_route not in HANDLER_FOR:
        raise Conflict("Only a confirmed disposal or recycling record can be handed over.")
    h = session.get(Handler, handler_id)
    if h is None:
        raise NotFound("Handler not found.")
    if h.type != HANDLER_FOR[r.confirmed_route]:
        raise Invalid("This handler type does not match the confirmed route.")
    if r.batch_id:
        b = session.execute(select(Batch).where(Batch.id == r.batch_id).with_for_update()
                            .execution_options(populate_existing=True)).scalar_one()
        if b.quantity_reserved > 0:
            raise Conflict("This batch has reserved stock.")
        qty = b.quantity_on_hand
        b.quantity_on_hand, b.status = 0, "disposed"  # disposed = removed from stock
        session.add(StockMovement(batch_id=b.id, disposition_id=r.id, type="dispose",
                                  quantity=qty, actor_user_id=actor.id))
    r.handler_id, r.status = h.id, "handed_over"
    r.handed_over_by, r.handed_over_at = actor.id, clock.now()
    audit.record(session, actor, "disposition.handed_over", "disposition", r.id,
                 {"handler_id": str(h.id)})
    session.commit()
    return r


def close(session, actor, rid, certificate_reference):
    _officer(actor)
    r = _get(session, actor, rid, lock=True)
    if r.status == "closed":
        return r
    if r.status != "handed_over":
        raise Conflict("Only a handed-over record can be closed.")
    if not (certificate_reference or "").strip():
        raise Invalid("A certificate or receipt reference is required to close.")
    r.certificate_reference = certificate_reference.strip()[:200]
    r.status, r.closed_by, r.closed_at = "closed", actor.id, clock.now()
    audit.record(session, actor, "disposition.closed", "disposition", r.id, {})
    session.commit()
    return r
