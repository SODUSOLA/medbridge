from app.models import AuditEvent


def record(session, actor, action: str, entity_type: str, entity_id, detail: dict | None = None,
           facility_id=None):
    """Insert-only. Never pass secrets in detail."""
    ev = AuditEvent(
        actor_user_id=getattr(actor, "id", None),
        facility_id=facility_id or getattr(actor, "facility_id", None),
        action=action, entity_type=entity_type,
        entity_id=str(entity_id) if entity_id else None,
        detail=detail or {},
    )
    session.add(ev)
    return ev


def list_for(session, actor, limit=200):
    """Own facility history. Counterparty events on shared transfers show action only."""
    from sqlalchemy import or_, select
    from app.models import Transfer
    if not actor.facility_id:
        return []
    my_t = [str(i) for i in session.execute(select(Transfer.id).where(or_(
        Transfer.donor_facility_id == actor.facility_id,
        Transfer.receiver_facility_id == actor.facility_id))).scalars()]
    evs = session.execute(select(AuditEvent).where(or_(
        AuditEvent.facility_id == actor.facility_id,
        (AuditEvent.entity_type == "transfer") & AuditEvent.entity_id.in_(my_t)))
        .order_by(AuditEvent.created_at.desc()).limit(limit)).scalars().all()
    out = []
    for e in evs:
        own = e.facility_id == actor.facility_id
        out.append({"id": str(e.id), "action": e.action, "entity_type": e.entity_type,
                    "entity_id": e.entity_id, "created_at": e.created_at.isoformat(),
                    "actor_user_id": str(e.actor_user_id) if e.actor_user_id else None,
                    "own_facility": own, "detail": e.detail if own else {}})
    return out
