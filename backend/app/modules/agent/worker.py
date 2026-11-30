"""Background worker: looks for new shortage or expiry situations and runs the agent without a
button click. It acts through the same agent, so it can only create requests and drafts that
people must approve. It runs as the facility's first active pharmacist (no separate system
identity in this prototype); audit events and runs are marked trigger=worker."""
import hashlib
import time
import uuid

from sqlalchemy import select, text

from app.models import AgentRun, User
from app.modules.agent import service as ag

EXPIRY_WINDOW_DAYS = 30
MAX_RUNS_PER_SCAN = 5
MAX_ATTEMPTS = 3
LOCK_KEY = 7_340_001  # Postgres advisory lock: one worker scan at a time across all processes


def _hash(*parts) -> str:
    return hashlib.sha256("|".join(str(p) for p in parts).encode()).hexdigest()


def situations(session, pharmacist) -> list[dict]:
    """Things that need attention now, each with a hash of the numbers that define it. An
    unchanged situation hashes the same, so it is not re-run."""
    r = ag.Executor(session, pharmacist, None)._get_risks()
    out = []
    for x in r["shortages"]:
        if x.get("remaining_to_request", 0) > 0:
            out.append({"goal": "resolve_shortage", "item_id": x["item_id"], "batch_id": None,
                        "hash": _hash("shortage", pharmacist.facility_id, x["item_id"], x["need"],
                                      x["remaining_to_request"])})
    for b in r["expiring_batches"]:
        if b["days_to_expiry"] <= EXPIRY_WINDOW_DAYS:
            out.append({"goal": "rescue_expiry", "item_id": None, "batch_id": b["batch_id"],
                        "hash": _hash("expiry", b["batch_id"], b["quantity"])})
    return out


def _acted(run) -> bool:
    """The run created a request or a purchase draft (or found nothing to do)."""
    if run.status != "completed":
        return False
    for st in run.steps or []:
        r = st.get("result") or {}
        if st.get("ok") and (r.get("created") or r.get("drafted")):
            return True
    return False


def scan_once(session, max_runs: int = MAX_RUNS_PER_SCAN, planner_factory=None) -> list[dict]:
    """One pass over all facilities. Returns what it did, for logging and tests."""
    done = []
    pharmacists = session.scalars(
        select(User).where(User.role == "pharmacist", User.is_active.is_(True),
                           User.facility_id.is_not(None)).order_by(User.email)).all()
    seen = set()
    for ph in pharmacists:
        if ph.facility_id in seen:
            continue
        seen.add(ph.facility_id)
        for s in situations(session, ph):
            if len(done) >= max_runs:
                return done
            prior = session.scalars(select(AgentRun).where(
                AgentRun.facility_id == ph.facility_id, AgentRun.situation_hash == s["hash"],
                AgentRun.trigger == "worker")).all()
            if any(_acted(r) for r in prior) or len(prior) >= MAX_ATTEMPTS:
                continue
            # A run that finished without creating anything is retried; the last attempt uses
            # the deterministic rules so the situation always gets a proper answer.
            force_rules = len(prior) >= MAX_ATTEMPTS - 1
            try:
                run = ag.run_agent(session, ph, s["goal"], uuid.UUID(s["item_id"]) if s["item_id"] else None,
                                   uuid.UUID(s["batch_id"]) if s["batch_id"] else None,
                                   planner=planner_factory() if planner_factory else None,
                                   force_rules=force_rules,
                                   trigger="worker", situation_hash=s["hash"])
                done.append({"facility_id": str(ph.facility_id), "goal": s["goal"],
                             "run_id": str(run.id), "mode": run.mode, "status": run.status})
            except Exception as e:  # one bad situation must not stop the scan
                session.rollback()
                done.append({"facility_id": str(ph.facility_id), "goal": s["goal"],
                             "error": type(e).__name__})
    return done


def scan_locked(session, **kw):
    """scan_once, but only if no other worker copy is scanning. Returns None when another copy
    holds the lock. The lock lives on its own connection, so it survives the session's commits
    and is released automatically if this process dies."""
    with session.get_bind().connect() as lock_conn:
        if not lock_conn.execute(text("select pg_try_advisory_lock(:k)"), {"k": LOCK_KEY}).scalar():
            return None
        try:
            return scan_once(session, **kw)
        finally:
            lock_conn.execute(text("select pg_advisory_unlock(:k)"), {"k": LOCK_KEY})


def loop(interval_seconds: int, session_factory, once: bool = False):
    while True:
        with session_factory() as s:
            done = scan_locked(s)
            if done is None:
                print("another worker holds the lock; skipping this scan", flush=True)
            for d in done or []:
                print(d, flush=True)
        if once:
            return
        time.sleep(interval_seconds)
