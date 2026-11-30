import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.core.config import settings
from app.core.database import Base
from scripts.seed import seed


@pytest.fixture(autouse=True)
def no_real_model(monkeypatch):
    """Tests must never call a real model, even if backend/.env holds a key."""
    monkeypatch.setattr(settings, "llm_api_key", "")
    monkeypatch.setattr(settings, "llm_model", "")


@pytest.fixture(scope="session")
def test_engine():
    eng = create_engine(settings.test_database_url)
    yield eng
    eng.dispose()


@pytest.fixture()
def Session(test_engine, request):
    """Fresh seeded schema per test; committed data so separate sessions can see it.
    Default: illness forecast OFF (A has 150; 80/10/188). Mark a test @pytest.mark.illness
    to seed with it ON (A has 200 plus simulated illness history and forecast runs)."""
    on = request.node.get_closest_marker("illness") is not None
    settings.illness_forecast_enabled = on
    Base.metadata.drop_all(test_engine)
    Base.metadata.create_all(test_engine)
    maker = sessionmaker(test_engine, expire_on_commit=False)
    with maker() as s:
        seed(s, illness_enabled=on)
    yield maker
    settings.illness_forecast_enabled = True


@pytest.fixture()
def db(Session):
    with Session() as s:
        yield s


@pytest.fixture()
def world(db):
    from sqlalchemy import select
    from app.models import Facility, Item, User
    from scripts.seed import FACILITY_NAMES, ITEM_AL, ITEM_ORS
    rev = {v: k for k, v in FACILITY_NAMES.items()}
    fac = {rev.get(f.name, f.name[-1]): f for f in db.execute(select(Facility)).scalars()}
    items = {i.name: i for i in db.execute(select(Item)).scalars()}
    users = {u.email: u for u in db.execute(select(User)).scalars()}
    return {"fac": fac, "items": items, "users": users,
            "al": items[ITEM_AL],
            "ors": items[ITEM_ORS]}
