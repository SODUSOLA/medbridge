"""CSV facility report (addition B): own facility only, simulated label, escaped cells, separate totals."""
import csv
import io

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text

from app.core.database import get_db
from app.main import app
from app.models import Item
from app.modules.reports import service as rep

API = "/api/v1"


@pytest.fixture()
def client(Session):
    def override():
        with Session() as s:
            yield s
    app.dependency_overrides[get_db] = override
    yield TestClient(app)
    app.dependency_overrides.clear()


def H(who):
    return {"X-Demo-User": f"{who}@medbridge.example"}


def rows(resp):
    return list(csv.reader(io.StringIO(resp.text)))


def test_report_is_csv_labelled_simulated_with_generated_time(client):
    r = client.get(f"{API}/reports/facility.csv", headers=H("pharmacist.r"))
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/csv")
    assert "attachment" in r.headers["content-disposition"]
    rs = rows(r)
    flat = [c for row in rs for c in row]
    assert "Generated" in flat and any("SIMULATED" in c for c in flat)
    for section in ("SHORTAGE WARNINGS", "EXPIRY ESTIMATES", "TRANSFERS BY STATUS", "DISPOSAL RECORDS", "TRANSFER TOTALS (kept separate)"):
        assert [section] in rs


def test_report_covers_only_the_signed_in_facility(client, world):
    r = rows(client.get(f"{API}/reports/facility.csv", headers=H("pharmacist.r")))
    flat = [c for row in r for c in row]
    assert ["Facility", "Greenfield Teaching Hospital"] in r
    assert not any(b in flat for b in ("ORS-A-001", "COLD-A-001", "ORS-B-001", "AL-A-001", "AL-B-001"))   # other facilities' batches
    assert "AL-R-001" in flat and "PCM-0412-R" in flat
    a = rows(client.get(f"{API}/reports/facility.csv", headers=H("pharmacist.a")))
    assert ["Facility", "Harbourview Specialist Hospital"] in a and "AL-R-001" not in [c for row in a for c in row]


def test_offered_received_used_kept_separate_and_no_savings_claims(client):
    text_ = client.get(f"{API}/reports/facility.csv", headers=H("pharmacist.r")).text
    for label in ("Offered and still open", "Sent and confirmed received", "Received here and confirmed", "Used"):
        assert label in text_
    assert "Not recorded" in text_
    low = text_.lower()
    assert "saved" not in low.replace("no accuracy, savings or waste-avoided claims", "") and "₦" not in text_ and "$" not in text_


def test_cells_starting_with_formula_characters_are_escaped():
    for bad in ("=1+1", "+SUM(A1)", "-2+3", "@cmd", "\tx"):
        assert rep.safe(bad).startswith("'")
    assert rep.safe("normal") == "normal" and rep.safe(None) == "" and rep.safe(5) == "5"
    out = rep.to_csv([["=HYPERLINK(\"x\")", "+1", "ok"]])
    assert out.startswith("\"'=HYPERLINK") or out.startswith("'=HYPERLINK")


def test_a_malicious_item_name_is_escaped_in_the_download(client, db, world):
    it = db.scalar(select(Item).where(Item.id == world["al"].id))
    it.name = "=cmd|' /C calc'!A0"
    db.commit()
    body = client.get(f"{API}/reports/facility.csv", headers=H("pharmacist.r")).text
    assert "'=cmd" in body and "\n=cmd" not in body and ",=cmd" not in body


def test_report_needs_a_facility_login_and_writes_nothing(client, db):
    assert client.get(f"{API}/reports/facility.csv").status_code in (401, 403)
    tables = ("batches", "transfers", "stock_movements", "audit_events", "incoming_supplies", "disposition_records")
    before = {t: db.execute(text(f"select count(*) from {t}")).scalar() for t in tables}
    client.get(f"{API}/reports/facility.csv", headers=H("pharmacist.r"))
    db.expire_all()
    assert before == {t: db.execute(text(f"select count(*) from {t}")).scalar() for t in tables}
