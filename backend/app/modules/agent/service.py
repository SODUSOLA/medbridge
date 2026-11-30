"""Agent: model chooses a tool, backend validates and runs it, result goes back. Max 8 steps.
No tool approves, accepts, dispatches, receives, changes stock or confirms disposal.
Code calculates all numbers. Free text typed by users never reaches the model."""
import time
import uuid

from sqlalchemy import select

from app.core import clock
from app.core.config import settings
from app.core.errors import AppError, Forbidden, Invalid, NotFound
from app.models import AgentRun, Batch, Item, Transfer
from app.modules.audit import service as audit
from app.modules.disposition import service as ds
from app.modules.exchange import service as ex
from app.modules.forecasting import service as fc
from app.modules.illness_forecast import service as illness
from app.modules.inventory import service as inv

MAX_STEPS = 8
MAX_REQUESTS = 3
DEADLINE_SECONDS = 60
RULES_LABEL = "Rules mode - no AI used"
AI_LABEL = "AI mode"
OPEN = ("requested", "donor_approved", "accepted", "dispatched")

TOOL_SPECS = {
    "get_risks": {"description": "Shortage and expiry risks for the signed-in facility.",
                  "properties": {}, "required": []},
    "get_illness_outlook": {"description": "Read-only malaria outlook for this facility: method, 4 weekly forecasts with ranges, demand factor. Numbers come from code.",
                            "properties": {}, "required": []},
    "find_donors": {"description": "Nearby facilities that can safely supply an item.",
                    "properties": {"item_id": {"type": "string"}, "quantity": {"type": "integer"}},
                    "required": ["item_id", "quantity"]},
    "find_takers": {"description": "Nearby facilities able to use a batch before it expires.",
                    "properties": {"batch_id": {"type": "string"}}, "required": ["batch_id"]},
    "create_request": {"description": "Create ONE transfer request. Quantity is capped by code.",
                       "properties": {"counterparty_id": {"type": "string"},
                                      "item_id": {"type": "string"},
                                      "quantity": {"type": "integer"},
                                      "batch_id": {"type": "string", "description": "Only for expiry offers. Never pass it for a shortage request."}},
                       "required": ["counterparty_id", "item_id", "quantity"]},
    "draft_procurement": {"description": "Draft a purchase request for an uncovered quantity. Not sent.",
                          "properties": {"item_id": {"type": "string"}, "quantity": {"type": "integer"}},
                          "required": ["item_id", "quantity"]},
    "suggest_route": {"description": "Rule-based disposal route for a batch (read-only).",
                      "properties": {"batch_id": {"type": "string"}}, "required": ["batch_id"]},
}


class ToolError(Exception):
    pass


def _uuid(v, name):
    try:
        return uuid.UUID(str(v))
    except (ValueError, TypeError):
        raise ToolError(f"{name} must be a valid id")


def _int(v, name):
    if isinstance(v, bool) or not isinstance(v, int) or v <= 0:
        raise ToolError(f"{name} must be a positive integer")
    return v


class Executor:
    """Runs validated tools with the signed-in user's permissions. Identity never comes
    from tool arguments."""

    def __init__(self, session, actor, run_id):
        self.s, self.actor, self.run_id = session, actor, run_id
        self.requests_created = 0
        self.attempts = 0

    def run(self, name, args):
        if name not in TOOL_SPECS:
            raise ToolError("unknown tool")
        spec = TOOL_SPECS[name]
        args = args or {}
        extra = set(args) - set(spec["properties"])
        if extra:
            raise ToolError(f"unexpected arguments: {sorted(extra)}")
        missing = [k for k in spec["required"] if k not in args]
        if missing:
            raise ToolError(f"missing arguments: {missing}")
        return getattr(self, f"_{name}")(**args)

    # Results contain ids, names and numbers only; never user-typed free text.
    def _get_risks(self):
        risks = []
        for f in fc.all_forecasts(self.s, self.actor.facility_id):
            if f["warning"] or f["status"] == "insufficient_data":
                risks.append({"item_id": f["item_id"], "item_name": f["item_name"],
                              "status": f["status"], "days_of_cover": f["days_of_cover"],
                              "target_days": f["target_days"], "need": f["need"],
                              "need_without_illness_adjustment": f["need_without_outlook"],
                              "remaining_to_request": f["remaining_to_request"]})
        expiring = [{"batch_id": b["id"], "item_name": b["item_name"],
                     "days_to_expiry": b["days_to_expiry"], "quantity": b["quantity_on_hand"]}
                    for b in inv.list_batches(self.s, self.actor)
                    if b["days_to_expiry"] is not None and 0 < b["days_to_expiry"] <= 90
                    and b["status"] == "available"]
        return {"shortages": risks, "expiring_batches": expiring}

    def _get_illness_outlook(self):
        return illness.illness_tool_result(self.s, self.actor)

    def _find_donors(self, item_id, quantity):
        r = ex.find_donors(self.s, self.actor, _uuid(item_id, "item_id"), _int(quantity, "quantity"))
        return {"plan": [{"counterparty_id": p["facility_id"], "name": p["name"],
                          "distance_km": p["distance_km"], "quantity": p["quantity"]}
                         for p in r["plan"]],
                "covered": r["covered"], "uncovered": r["uncovered"]}

    def _find_takers(self, batch_id):
        r = ex.find_takers(self.s, self.actor, _uuid(batch_id, "batch_id"))
        return {"takers": [{"counterparty_id": t["facility_id"], "name": t["name"],
                            "distance_km": t["distance_km"], "offerable": t["offerable"]}
                           for t in r["takers"]]}

    def _create_request(self, counterparty_id, item_id, quantity, batch_id=None):
        cp, item = _uuid(counterparty_id, "counterparty_id"), _uuid(item_id, "item_id")
        q = _int(quantity, "quantity")
        if self.requests_created >= MAX_REQUESTS:
            return {"created": False, "reason": "request limit for this run reached"}
        self.attempts += 1
        if batch_id:  # expiry rescue: the actor is the donor
            bid = _uuid(batch_id, "batch_id")
            b = self.s.get(Batch, bid)
            if b is None or b.facility_id != self.actor.facility_id:
                raise ToolError("batch not found")
            if self.s.execute(select(Transfer.id).where(
                    Transfer.source_batch_id == bid, Transfer.status.in_(OPEN))).first():
                return {"created": False, "reason": "an open request already exists for this batch"}
            q = min(q, ex.expiry_offer(self.s, self.actor.facility_id, b, cp)["offer"])
            kind = "expiry_rescue"
        else:
            info = fc.compute(self.s, self.actor.facility_id, item, clock.today())
            q = min(q, info["remaining_to_request"])
            if q <= 0:
                return {"created": False, "reason": "nothing left to request"}
            if self.s.execute(select(Transfer.id).where(
                    Transfer.receiver_facility_id == self.actor.facility_id,
                    Transfer.donor_facility_id == cp, Transfer.item_id == item,
                    Transfer.status.in_(OPEN))).first():
                return {"created": False, "reason": "an open request to this donor already exists"}
            it = self.s.get(Item, item)
            offer = sum(x for _, x in ex.allocate_shortage(self.s, cp, it, q, self.actor.facility_id))
            q, bid, kind = min(q, offer), None, "shortage"
        if q <= 0:
            return {"created": False, "reason": "no safe quantity available"}
        t, created = ex.create_transfer(
            self.s, self.actor, kind=kind, item_id=item, counterparty_id=cp, quantity=q,
            batch_id=bid, idempotency_key=f"agent-{self.run_id}-{self.attempts}", via="agent")
        if created:
            self.requests_created += 1
        v = ex.view(self.s, self.actor, t)
        return {"created": created, "transfer_id": str(t.id), "quantity": t.quantity, "kind": kind,
                "counterparty": v["donor" if kind == "shortage" else "receiver"]["name"]}

    def _draft_procurement(self, item_id, quantity):
        item = _uuid(item_id, "item_id")
        info = fc.compute(self.s, self.actor.facility_id, item, clock.today())
        q = min(_int(quantity, "quantity"), info["remaining_to_request"])
        if q <= 0:
            return {"drafted": False, "reason": "nothing uncovered"}
        d, created = inv.create_procurement_draft(self.s, self.actor, item, q, via="agent")
        return {"drafted": created, "quantity": d.quantity,
                "note": "Draft only. Not sent." if created else "An open draft already exists."}

    def _suggest_route(self, batch_id):
        b = self.s.get(Batch, _uuid(batch_id, "batch_id"))
        if b is None or b.facility_id != self.actor.facility_id:
            raise ToolError("batch not found")
        it = self.s.get(Item, b.item_id)
        facts = {"expired": inv.is_expired(b), "recalled": b.status == "recalled",
                 "contamination": "unknown", "packaging_condition": b.packaging_condition,
                 "hazardous": "unknown", "unused": False,
                 "expiry_known_future": bool(b.expiry_date and not inv.is_expired(b))}
        c = ds.classify(it.category, facts)
        return {"rule_code": c["rule_code"], "suggested_route": c["suggested_route"],
                "allowed_routes": c["allowed_routes"]}


# ------------------------------------------------------------------ planners
def rules_next(goal, item_id, batch_id, steps):
    """Deterministic planner calling the same services. Decides only from executed steps."""
    def last(tool):
        for s in reversed(steps):
            if s["tool"] == tool and s["ok"]:
                return s["result"]

    if goal == "resolve_shortage":
        if not any(s["tool"] == "get_risks" for s in steps):
            return "get_risks", {}
        risk = next((r for r in (last("get_risks") or {}).get("shortages", [])
                     if r["item_id"] == str(item_id)), None)
        if risk is None or risk["remaining_to_request"] <= 0:
            return None
        if not any(s["tool"] == "get_illness_outlook" for s in steps):
            return "get_illness_outlook", {}
        if not any(s["tool"] == "find_donors" for s in steps):
            return "find_donors", {"item_id": str(item_id), "quantity": risk["remaining_to_request"]}
        fd = last("find_donors")
        if fd is None:
            return None
        made = [s for s in steps if s["tool"] == "create_request"]
        if len(made) < min(len(fd["plan"]), MAX_REQUESTS):
            p = fd["plan"][len(made)]
            return "create_request", {"counterparty_id": p["counterparty_id"],
                                      "item_id": str(item_id), "quantity": p["quantity"]}
        covered = sum(s["result"].get("quantity", 0) for s in made
                      if s["ok"] and s["result"].get("created"))
        uncovered = risk["remaining_to_request"] - covered
        if uncovered > 0 and not any(s["tool"] == "draft_procurement" for s in steps):
            return "draft_procurement", {"item_id": str(item_id), "quantity": uncovered}
        return None
    if goal == "rescue_expiry":
        if not any(s["tool"] == "find_takers" for s in steps):
            return "find_takers", {"batch_id": str(batch_id)}
        ft = last("find_takers")
        if ft and ft["takers"] and not any(s["tool"] == "create_request" for s in steps):
            t = ft["takers"][0]
            return "create_request", {"counterparty_id": t["counterparty_id"],
                                      "item_id": str(item_id), "quantity": t["offerable"],
                                      "batch_id": str(batch_id)}
    return None


class RulesPlanner:
    name = "rules"

    def __init__(self, goal, item_id, batch_id, steps):
        self.goal, self.item_id, self.batch_id, self.steps = goal, item_id, batch_id, steps

    def next(self, _):
        return rules_next(self.goal, self.item_id, self.batch_id, self.steps)

    def report(self, name, result):
        pass


class GeminiPlanner:
    """Gemini function calling, manual loop (automatic calling disabled)."""
    name = "gemini"

    def __init__(self, goal, item_id, batch_id):
        from google import genai
        from google.genai import types
        self.t = types
        self.client = genai.Client(api_key=settings.llm_api_key,
                                   http_options=types.HttpOptions(timeout=20000))
        decls = [types.FunctionDeclaration(
            name=n, description=s["description"],
            parameters_json_schema={"type": "object", "properties": s["properties"],
                                    "required": s["required"]})
            for n, s in TOOL_SPECS.items() if n != "suggest_route"]  # disposal routing is not an agent goal
        self.config = types.GenerateContentConfig(
            tools=[types.Tool(function_declarations=decls)],
            automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
            system_instruction=(
                "You coordinate a drug-shortage rescue for a pharmacist. Use the tools. "
                "You cannot approve, dispatch or change stock. Never invent ids or numbers; "
                "use only values returned by tools. Do not claim that rain caused a forecast change; "
                "you may say which inputs the model uses. An outlook alone never justifies a "
                "request; only a calculated shortage does. Stop calling tools when done."))
        target = f"item_id={item_id}" if goal == "resolve_shortage" else \
            f"batch_id={batch_id} item_id={item_id}"
        self.contents = [types.Content(role="user", parts=[types.Part(
            text=f"Goal: {goal}. {target}. Start with get_risks, then get_illness_outlook.")])]
        self._pending = None

    def report(self, name, result):
        self._pending = (name, result)

    def next(self, _):
        t = self.t
        if self._pending:
            name, res = self._pending
            self.contents.append(t.Content(role="user", parts=[
                t.Part.from_function_response(name=name, response={"result": res})]))
            self._pending = None
        for attempt in range(3):  # retry transient overload (5xx / 429); anything else fails fast
            try:
                resp = self.client.models.generate_content(
                    model=settings.llm_model, contents=self.contents, config=self.config)
                break
            except Exception as e:
                code = getattr(e, "code", None)
                if attempt == 2 or not (code == 429 or (isinstance(code, int) and code >= 500)):
                    raise
                time.sleep(2 * (attempt + 1))
        cand = resp.candidates[0].content
        self.contents.append(cand)
        for part in cand.parts or []:
            if part.function_call:
                return part.function_call.name, dict(part.function_call.args or {})
        return None


# ------------------------------------------------------------------ the loop
def run_agent(session, actor, goal, item_id=None, batch_id=None, planner=None, force_rules=False,
              trigger="user", situation_hash=None):
    """`planner` is anything with next(last)->(tool,args)|None and report(name,result); tests
    pass a fake model. Returns the saved AgentRun."""
    if actor.role != "pharmacist" or not actor.facility_id:
        raise Forbidden("Only a pharmacist can run the agent.")
    if goal not in ("resolve_shortage", "rescue_expiry"):
        raise Invalid("Unknown goal.")
    if goal == "resolve_shortage" and not item_id:
        raise Invalid("item_id is required.")
    if goal == "rescue_expiry":
        b = session.get(Batch, batch_id) if batch_id else None
        if b is None or b.facility_id != actor.facility_id:
            raise NotFound("Batch not found.")
        item_id = b.item_id
    steps: list = []
    ai_configured = bool(not force_rules and settings.llm_provider == "gemini"
                         and settings.llm_api_key and settings.llm_model)
    use_ai = planner is not None or ai_configured
    run = AgentRun(user_id=actor.id, facility_id=actor.facility_id, goal=goal,
                   mode="ai" if use_ai else "rules", status="running", steps=[],
                   trigger=trigger, situation_hash=situation_hash)
    session.add(run)
    session.flush()
    audit.record(session, actor, "agent.run_started", "agent_run", run.id,
                 {"goal": goal, "mode": run.mode, "trigger": trigger})
    session.commit()
    run_id = run.id
    ex_ = Executor(session, actor, run_id)
    fallback_reason = None
    if planner is None and use_ai:
        try:
            planner = GeminiPlanner(goal, item_id, batch_id)
        except Exception as e:
            fallback_reason = f"AI unavailable ({type(e).__name__})"
            run.mode = "rules"
    if planner is None:
        planner = RulesPlanner(goal, item_id, batch_id, steps)
    started, last, status = time.monotonic(), None, "step_limit"
    while len(steps) < MAX_STEPS:
        if time.monotonic() - started > DEADLINE_SECONDS:
            status = "timed_out"
            break
        try:
            nxt = planner.next(last)
        except Exception as e:
            if isinstance(planner, RulesPlanner):
                status = "failed"
                break
            # Model failed: finish in labelled rules mode. No duplicates: services and the
            # executor refuse a second open request/draft for the same need.
            code = getattr(e, "code", None)
            fallback_reason = (f"AI model failed after {len(steps)} step(s) "
                               f"({type(e).__name__}{' ' + str(code) if code else ''})")
            run = session.get(AgentRun, run_id)
            run.mode = "rules"
            planner = RulesPlanner(goal, item_id, batch_id, steps)
            continue
        if nxt is None:
            status = "completed"
            break
        name, args = nxt
        step = {"n": len(steps) + 1, "tool": name, "args": args, "ok": True, "result": None,
                "at": clock.now().isoformat()}
        try:
            step["result"] = ex_.run(name, args)
        except ToolError as e:
            session.rollback()
            step["ok"], step["result"] = False, {"error": str(e)}
        except AppError as e:
            session.rollback()
            step["ok"], step["result"] = False, {"error": e.code}
        steps.append(step)
        planner.report(name, step["result"])
        last = step["result"]
        audit.record(session, actor, "agent.tool_called", "agent_run", run_id,
                     {"tool": name, "ok": step["ok"]})
        session.get(AgentRun, run_id).steps = list(steps)
        session.commit()
    run = session.get(AgentRun, run_id)
    run.steps, run.status = list(steps), status
    run.summary = build_summary(steps, run.mode, fallback_reason)
    audit.record(session, actor, "agent.run_finished", "agent_run", run_id,
                 {"status": status, "mode": run.mode})
    session.commit()
    return run


def build_summary(steps, mode, fallback_reason=None) -> dict:
    """Factual list built from tool results, never from model text."""
    actions, created, requested, uncovered, draft = [], [], 0, None, None
    for s in steps:
        r, ok = s["result"], s["ok"]
        if not ok:
            actions.append(f"{s['tool']} was rejected: {r.get('error')}.")
        elif s["tool"] == "get_risks":
            actions.append(f"Read risks: {len(r['shortages'])} shortage(s), "
                           f"{len(r['expiring_batches'])} expiring batch(es).")
        elif s["tool"] == "get_illness_outlook":
            actions.append(f"Read illness outlook: method {r['method'].replace('_', ' ')}, "
                           f"demand factor {r['demand_factor']} (simulated data).")
        elif s["tool"] == "find_donors":
            uncovered = r["uncovered"]
            actions.append(f"Searched donors: {r['covered']} covered, {r['uncovered']} uncovered.")
        elif s["tool"] == "find_takers":
            actions.append(f"Searched takers: {len(r['takers'])} found.")
        elif s["tool"] == "create_request":
            if r.get("created"):
                created.append({"transfer_id": r["transfer_id"], "counterparty": r["counterparty"],
                                "quantity": r["quantity"]})
                requested += r["quantity"] if r["kind"] == "shortage" else 0
                actions.append(f"Requested {r['quantity']} from {r['counterparty']}.")
            else:
                actions.append(f"Request not created: {r.get('reason')}.")
        elif s["tool"] == "draft_procurement":
            if r.get("drafted"):
                draft = r["quantity"]
                actions.append(f"Drafted a purchase request for {r['quantity']} (not sent).")
            else:
                actions.append(f"No new purchase draft: {r.get('reason') or r.get('note')}")
        elif s["tool"] == "suggest_route":
            actions.append(f"Suggested route {r['suggested_route']} (rule {r['rule_code']}).")
    return {"mode_label": RULES_LABEL if mode == "rules" else AI_LABEL, "actions": actions,
            "requests_created": created, "requested_quantity": requested,
            "uncovered_after_search": uncovered, "procurement_draft_quantity": draft,
            "fallback_reason": fallback_reason,
            "approval_note": "The agent cannot approve, dispatch or change stock. People do."}


def view(run: AgentRun) -> dict:
    return {"id": str(run.id), "goal": run.goal, "mode": run.mode, "status": run.status,
            "steps": run.steps, "summary": run.summary, "trigger": run.trigger,
            "created_at": run.created_at.isoformat() if run.created_at else None}
