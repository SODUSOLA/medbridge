"""Downloadable CSV report for the signed-in facility only. Read-only. Simulated data.
Offered, received and used are kept separate. No money saved or waste avoided is claimed."""
import csv
import io

from app.core import clock
from app.core.errors import Forbidden
from app.modules.disposition import service as ds
from app.modules.exchange import service as ex
from app.modules.forecasting import service as fc
from app.modules.inventory import service as inv
from app.models import Facility

OPEN = ("requested", "donor_approved", "accepted", "dispatched")


def safe(v):
    """Escape cells that a spreadsheet would run as a formula (start with = + - @, or a tab/CR)."""
    if v is None:
        return ""
    s = str(v)
    return "'" + s if s[:1] in ("=", "+", "-", "@", "\t", "\r") else s


def build_rows(session, actor, today=None) -> list[list]:
    if not actor.facility_id:
        raise Forbidden("No facility.")
    today = today or clock.today()
    fac = session.get(Facility, actor.facility_id)
    rows = [["MedBridge facility report"], ["Facility", fac.name], ["Generated", clock.now().isoformat(timespec="seconds")],
            ["Data", "SIMULATED data. Prototype. Not for real medical use. No accuracy, savings or waste-avoided claims."], []]

    rows += [["SHORTAGE WARNINGS"], ["Item", "Status", "Warning", "Available", "Days of cover", "Need", "Still to request",
                                     "Incoming counted", "Projected stockout date"]]
    for f in fc.all_forecasts(session, actor.facility_id):
        rows.append([f["item_name"], f["status"], "yes" if f["warning"] else "no", f["available"],
                     None if f["days_of_cover"] is None else round(f["days_of_cover"], 1), f["need"],
                     f["remaining_to_request"], f["incoming"], f["stockout_date"]])
    rows.append([])

    rows += [["EXPIRY ESTIMATES"], ["Item", "Batch", "Expiry date", "Days to expiry", "On hand", "Reserved", "Status",
                                    "Units unlikely to be used before expiry", "Estimate basis"]]
    for b in inv.list_batches(session, actor, today):
        rows.append([b["item_name"], b["batch_number"], b["expiry_date"], b["days_to_expiry"], b["quantity_on_hand"],
                     b["quantity_reserved"], b["status"],
                     "not available" if b["at_risk_units"] is None else b["at_risk_units"],
                     b.get("at_risk_source") or ("short-term estimate" if b["at_risk_units"] is not None else "")])
    rows.append([])

    ts = ex.list_transfers(session, actor)
    rows += [["TRANSFERS BY STATUS"], ["Status", "Kind", "Our side", "Item", "Quantity", "Other facility", "Created"]]
    for t in sorted(ts, key=lambda x: (x["status"], x["created_at"])):
        other = t["receiver"]["name"] if t["my_side"] == "donor" else t["donor"]["name"]
        rows.append([t["status"], t["kind"], t["my_side"], t["item_name"], t["quantity"], other, t["created_at"]])
    sent = sum(t["quantity"] for t in ts if t["status"] == "received" and t["my_side"] == "donor")
    got = sum(t["quantity"] for t in ts if t["status"] == "received" and t["my_side"] == "receiver")
    offered = sum(t["quantity"] for t in ts if t["status"] in OPEN and t["my_side"] == "donor")
    rows += [[], ["TRANSFER TOTALS (kept separate)"], ["Measure", "Units"],
             ["Offered and still open (we are donor)", offered],
             ["Sent and confirmed received by the other facility", sent],
             ["Received here and confirmed", got],
             ["Used", "Not recorded: MedBridge does not track whether received stock was used"], []]

    rows += [["DISPOSAL RECORDS"], ["Item", "Category", "Quantity", "Rule", "Suggested route", "Confirmed route", "Status",
                                    "Handler (simulated)", "Certificate or receipt reference", "Flagged"]]
    for d in ds.list_records(session, actor):
        rows.append([d["description"], d["category"], d["quantity"], d["rule_code"], d["suggested_route"],
                     d["confirmed_route"], d["status"], d["handler"]["name"] if d["handler"] else "",
                     d["certificate_reference"], d["created_at"]])
    return rows


def to_csv(rows) -> str:
    out = io.StringIO()
    w = csv.writer(out, lineterminator="\r\n")
    for r in rows:
        w.writerow([safe(c) for c in r])
    return out.getvalue()
