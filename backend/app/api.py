"""Thin REST layer over the services. Demo actor comes from the X-Demo-User header
(email or id). This is NOT production authentication."""
import uuid
from datetime import date, datetime

from fastapi import APIRouter, BackgroundTasks, Depends, Header
from fastapi.responses import Response
from pydantic import BaseModel
from sqlalchemy import select

from app.core.database import SessionLocal, get_db
from app.core.errors import Forbidden, NotFound
from app.models import Facility, Handler, Item, User
from app.modules.agent import service as ag
from app.modules.audit import service as audit
from app.modules.disposition import service as ds
from app.modules.exchange import service as ex
from app.modules.forecasting import service as fc
from app.modules.illness_forecast import service as illness
from app.modules.inventory import service as inv

router = APIRouter(prefix="/api/v1")
background_session = SessionLocal  # tests swap this


def actor(x_demo_user: str | None = Header(default=None), db=Depends(get_db)) -> User:
    if not x_demo_user:
        raise Forbidden("Choose a demo user (X-Demo-User header).")
    q = select(User).where(User.email == x_demo_user)
    try:
        q = select(User).where(User.id == uuid.UUID(x_demo_user))
    except ValueError:
        pass
    u = db.execute(q).scalar_one_or_none()
    if u is None or not u.is_active:
        raise Forbidden("Unknown demo user.")
    return u


def _user_dict(db, u):
    f = db.get(Facility, u.facility_id) if u.facility_id else None
    return {"id": str(u.id), "full_name": u.full_name, "email": u.email, "role": u.role,
            "facility_id": str(u.facility_id) if u.facility_id else None,
            "facility_name": f.name if f else None}


@router.get("/demo-users")
def demo_users(db=Depends(get_db)):
    return [_user_dict(db, u) for u in db.execute(select(User).order_by(User.email)).scalars()]


@router.get("/me")
def me(u=Depends(actor), db=Depends(get_db)):
    return _user_dict(db, u)


@router.get("/items")
def items(u=Depends(actor), db=Depends(get_db)):
    return [{"id": str(i.id), "name": i.name, "unit": i.unit, "category": i.category,
             "controlled": i.controlled, "temperature_sensitive": i.temperature_sensitive}
            for i in db.execute(select(Item).order_by(Item.name)).scalars()]


@router.get("/inventory/batches")
def batches(u=Depends(actor), db=Depends(get_db)):
    return inv.list_batches(db, u)


class BatchIn(BaseModel):
    item_id: uuid.UUID
    batch_number: str | None = None
    nafdac_reg_no: str | None = None
    expiry_date: date
    quantity: int
    packaging_condition: str = "sealed"
    storage_declaration: str | None = None


@router.post("/inventory/batches", status_code=201)
def add_batch(body: BatchIn, u=Depends(actor), db=Depends(get_db)):
    b = inv.add_batch(db, u, **body.model_dump())
    return {"id": str(b.id)}


class DispensingIn(BaseModel):
    item_id: uuid.UUID
    record_date: date
    quantity: int
    stocked_out: bool = False


@router.post("/inventory/dispensing", status_code=201)
def add_dispensing(body: DispensingIn, u=Depends(actor), db=Depends(get_db)):
    inv.add_dispensing(db, u, **body.model_dump())
    return {"ok": True}


class IncomingIn(BaseModel):
    item_id: uuid.UUID
    quantity: int
    expected_date: date
    expiry_date: date | None = None


@router.get("/incoming-supplies")
def incoming_list(u=Depends(actor), db=Depends(get_db)):
    return inv.list_incoming(db, u)


@router.post("/incoming-supplies", status_code=201)
def incoming_add(body: IncomingIn, u=Depends(actor), db=Depends(get_db)):
    r = inv.add_incoming(db, u, body.item_id, body.quantity, body.expected_date, body.expiry_date)
    return {"id": str(r.id), "status": r.status}


class ReceiveIn(BaseModel):
    batch_number: str
    nafdac_reg_no: str | None = None
    expiry_date: date
    packaging_condition: str = "sealed"
    storage_declaration: str | None = None
    quantity_received: int | None = None


@router.post("/incoming-supplies/{rid}/receive")
def incoming_receive(rid: uuid.UUID, body: ReceiveIn, u=Depends(actor), db=Depends(get_db)):
    r, b = inv.receive_incoming(db, u, rid, **body.model_dump())
    return {"id": str(r.id), "status": r.status, "batch_id": str(b.id), "quantity_added": b.quantity_on_hand}


@router.post("/incoming-supplies/{rid}/cancel")
def incoming_cancel(rid: uuid.UUID, u=Depends(actor), db=Depends(get_db)):
    r = inv.cancel_incoming(db, u, rid)
    return {"id": str(r.id), "status": r.status}


@router.get("/forecasts")
def forecasts(u=Depends(actor), db=Depends(get_db)):
    if not u.facility_id:
        raise Forbidden("No facility.")
    return fc.all_forecasts(db, u.facility_id)


@router.get("/forecasts/{item_id}")
def forecast_one(item_id: uuid.UUID, u=Depends(actor), db=Depends(get_db)):
    if not u.facility_id:
        raise Forbidden("No facility.")
    return fc.compute(db, u.facility_id, item_id)


@router.get("/coverage")
def coverage(u=Depends(actor), db=Depends(get_db)):
    return fc.coverage(db, u.facility_id)


@router.get("/exchange/donors")
def donors(item_id: uuid.UUID, quantity: int, u=Depends(actor), db=Depends(get_db)):
    return ex.find_donors(db, u, item_id, quantity)


@router.get("/exchange/takers")
def takers(batch_id: uuid.UUID, u=Depends(actor), db=Depends(get_db)):
    return ex.find_takers(db, u, batch_id)


class TransferIn(BaseModel):
    kind: str = "shortage"
    item_id: uuid.UUID
    counterparty_id: uuid.UUID
    quantity: int
    batch_id: uuid.UUID | None = None


@router.post("/transfers", status_code=201)
def create_transfer(body: TransferIn, u=Depends(actor), db=Depends(get_db),
                    idempotency_key: str | None = Header(default=None)):
    t, _ = ex.create_transfer(db, u, idempotency_key=idempotency_key, **body.model_dump())
    return ex.view(db, u, t)


@router.get("/transfers")
def transfers(u=Depends(actor), db=Depends(get_db)):
    return ex.list_transfers(db, u)


@router.get("/transfers/{tid}")
def transfer_one(tid: uuid.UUID, u=Depends(actor), db=Depends(get_db)):
    return ex.view(db, u, ex.load(db, u, tid))


class Check(BaseModel):
    physical_check_confirmed: bool = False
    receipt_check_confirmed: bool = False
    expected_arrival: datetime | None = None


class Reason(BaseModel):
    reason: str = ""


@router.post("/transfers/{tid}/donor-approve")
def donor_approve(tid: uuid.UUID, body: Check, u=Depends(actor), db=Depends(get_db)):
    return ex.view(db, u, ex.donor_approve(db, u, tid, body.physical_check_confirmed))


@router.post("/transfers/{tid}/accept")
def accept(tid: uuid.UUID, u=Depends(actor), db=Depends(get_db)):
    return ex.view(db, u, ex.accept(db, u, tid))


def _rerun_for_requester(requester_id, item_id):
    """After a declined shortage request the agent looks again: another donor, or if none can
    cover it, a purchase draft. If the (AI) run leaves the shortage with neither an open
    request nor a draft, finish with the deterministic rules so the follow-up always happens."""
    from sqlalchemy import func
    from app.models import ProcurementDraft
    with background_session() as s:
        requester = s.get(User, requester_id)
        if requester is None:
            return
        for force_rules in (False, True):
            try:
                ag.run_agent(s, requester, "resolve_shortage", item_id, force_rules=force_rules,
                             trigger="decline")
                info = fc.compute(s, requester.facility_id, item_id)
                has_draft = s.scalar(select(func.count()).select_from(ProcurementDraft).where(
                    ProcurementDraft.facility_id == requester.facility_id,
                    ProcurementDraft.item_id == item_id, ProcurementDraft.status == "draft"))
                if info["remaining_to_request"] <= 0 or has_draft:
                    return
            except Exception:
                s.rollback()


@router.post("/transfers/{tid}/decline")
def decline(tid: uuid.UUID, body: Reason, bg: BackgroundTasks, u=Depends(actor), db=Depends(get_db)):
    prior = ex.load(db, u, tid).status
    t = ex.decline(db, u, tid, body.reason)
    if prior != "declined" and t.status == "declined" and t.kind == "shortage":
        bg.add_task(_rerun_for_requester, t.created_by, t.item_id)
    return ex.view(db, u, t)


@router.post("/transfers/{tid}/cancel")
def cancel(tid: uuid.UUID, body: Reason, u=Depends(actor), db=Depends(get_db)):
    return ex.view(db, u, ex.cancel(db, u, tid, body.reason))


@router.post("/transfers/{tid}/dispatch")
def dispatch(tid: uuid.UUID, body: Check, u=Depends(actor), db=Depends(get_db)):
    return ex.view(db, u, ex.dispatch(db, u, tid, body.physical_check_confirmed, body.expected_arrival))


@router.post("/transfers/{tid}/receive")
def receive(tid: uuid.UUID, body: Check, u=Depends(actor), db=Depends(get_db)):
    return ex.view(db, u, ex.receive(db, u, tid, body.receipt_check_confirmed))


@router.post("/transfers/{tid}/reject-receipt")
def reject_receipt(tid: uuid.UUID, body: Reason, u=Depends(actor), db=Depends(get_db)):
    return ex.view(db, u, ex.reject_receipt(db, u, tid, body.reason))


class Note(BaseModel):
    note: str = ""
    expected_arrival: datetime | None = None


@router.post("/transfers/{tid}/mark-preparing")
def mark_preparing(tid: uuid.UUID, u=Depends(actor), db=Depends(get_db)):
    return ex.view(db, u, ex.mark_preparing(db, u, tid))


@router.post("/transfers/{tid}/mark-ready")
def mark_ready(tid: uuid.UUID, u=Depends(actor), db=Depends(get_db)):
    return ex.view(db, u, ex.mark_ready(db, u, tid))


@router.post("/transfers/{tid}/mark-arrived")
def mark_arrived(tid: uuid.UUID, u=Depends(actor), db=Depends(get_db)):
    return ex.view(db, u, ex.mark_arrived(db, u, tid))


@router.post("/transfers/{tid}/delay")
def delay(tid: uuid.UUID, body: Note, u=Depends(actor), db=Depends(get_db)):
    return ex.view(db, u, ex.update_delay(db, u, tid, body.note, body.expected_arrival))


@router.post("/transfers/{tid}/report-problem")
def report_problem(tid: uuid.UUID, body: Note, u=Depends(actor), db=Depends(get_db)):
    return ex.view(db, u, ex.report_problem(db, u, tid, body.note))


class DraftIn(BaseModel):
    item_id: uuid.UUID
    quantity: int


@router.get("/procurement-drafts")
def drafts(u=Depends(actor), db=Depends(get_db)):
    return inv.list_drafts(db, u)


@router.post("/procurement-drafts", status_code=201)
def make_draft(body: DraftIn, u=Depends(actor), db=Depends(get_db)):
    d, _ = inv.create_procurement_draft(db, u, body.item_id, body.quantity)
    return {"id": str(d.id), "status": d.status}


@router.get("/handlers")
def handlers(u=Depends(actor), db=Depends(get_db)):
    return [{"id": str(h.id), "name": h.name, "type": h.type, "is_placeholder": h.is_placeholder}
            for h in db.execute(select(Handler)).scalars()]


@router.get("/audit")
def audit_list(u=Depends(actor), db=Depends(get_db)):
    return audit.list_for(db, u)


class FlagIn(BaseModel):
    batch_id: uuid.UUID | None = None
    description: str | None = None
    category: str | None = None
    quantity: int | None = None
    unit: str = "unit"
    contamination: str = "unknown"
    hazardous: str = "unknown"
    unused: bool = False
    packaging_condition: str | None = None


class ConfirmIn(BaseModel):
    route: str
    reason: str | None = None


class HandoverIn(BaseModel):
    handler_id: uuid.UUID


class CloseIn(BaseModel):
    certificate_reference: str = ""


@router.get("/dispositions")
def dispositions(u=Depends(actor), db=Depends(get_db)):
    return ds.list_records(db, u)


@router.post("/dispositions", status_code=201)
def flag(body: FlagIn, u=Depends(actor), db=Depends(get_db)):
    return ds.view(db, ds.flag(db, u, **body.model_dump()))


@router.post("/dispositions/{rid}/confirm")
def confirm(rid: uuid.UUID, body: ConfirmIn, u=Depends(actor), db=Depends(get_db)):
    return ds.view(db, ds.confirm(db, u, rid, body.route, body.reason))


@router.post("/dispositions/{rid}/handover")
def handover(rid: uuid.UUID, body: HandoverIn, u=Depends(actor), db=Depends(get_db)):
    return ds.view(db, ds.handover(db, u, rid, body.handler_id))


@router.post("/dispositions/{rid}/close")
def close(rid: uuid.UUID, body: CloseIn, u=Depends(actor), db=Depends(get_db)):
    return ds.view(db, ds.close(db, u, rid, body.certificate_reference))


class AgentIn(BaseModel):
    goal: str
    item_id: uuid.UUID | None = None
    batch_id: uuid.UUID | None = None


@router.post("/agent/runs", status_code=201)
def agent_run(body: AgentIn, u=Depends(actor), db=Depends(get_db)):
    return ag.view(ag.run_agent(db, u, body.goal, body.item_id, body.batch_id))


@router.get("/agent/runs")
def agent_runs(u=Depends(actor), db=Depends(get_db)):
    from app.models import AgentRun
    rs = db.execute(select(AgentRun).where(AgentRun.facility_id == u.facility_id)
                    .order_by(AgentRun.created_at.desc()).limit(20)).scalars()
    return [ag.view(r) for r in rs]


@router.get("/agent/runs/{rid}")
def agent_run_one(rid: uuid.UUID, u=Depends(actor), db=Depends(get_db)):
    from app.models import AgentRun
    r = db.get(AgentRun, rid)
    if r is None or r.facility_id != u.facility_id:
        raise NotFound("Run not found.")
    return ag.view(r)


@router.get("/reports/facility.csv")
def facility_report(u=Depends(actor), db=Depends(get_db)):
    """CSV for the signed-in facility only. Read-only; every cell is escaped against formula injection."""
    from app.modules.reports import service as rep
    body = rep.to_csv(rep.build_rows(db, u))
    return Response(body, media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": 'attachment; filename="medbridge-facility-report-simulated.csv"'})


@router.get("/stock-plan/example")
def stock_plan_example(u=Depends(actor)):
    """Fixed invented example, calculated by the same engine. Read-only; touches no database."""
    from app.modules.stock_plan import example
    return example.run()


class ScheduleIn(BaseModel):
    next_delivery_date: date
    following_delivery_date: date
    supplier_name: str | None = None
    supplier_lead_days: int = 0
    assumed_shelf_life_days: int
    planned_quantity: int | None = None


@router.get("/stock-plan/{item_id}")
def stock_plan_get(item_id: uuid.UUID, u=Depends(actor), db=Depends(get_db)):
    from app.modules.stock_plan import service as sp
    return sp.plan(db, u, item_id)


@router.put("/stock-plan/{item_id}/schedule")
def stock_plan_schedule(item_id: uuid.UUID, body: ScheduleIn, u=Depends(actor), db=Depends(get_db)):
    from app.modules.stock_plan import service as sp
    sp.save_schedule(db, u, item_id, **body.model_dump())
    return sp.plan(db, u, item_id)


@router.get("/illness/outlook")
def illness_outlook(u=Depends(actor), db=Depends(get_db)):
    """Own facility only. The facility comes from the signed-in user, never the request."""
    return illness.outlook(db, u)
