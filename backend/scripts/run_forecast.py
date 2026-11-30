"""Compute and store illness forecast runs. Usage: python -m scripts.run_forecast"""
from sqlalchemy import select

from app.core.database import SessionLocal
from app.models import Facility
from app.modules.illness_forecast import service as illness

if __name__ == "__main__":
    with SessionLocal() as s:
        for f in s.execute(select(Facility)).scalars().all():
            run = illness.run_forecast(s, f.id)
            print(f.name, run.method, "factor", run.demand_factor, "capped", run.factor_capped)
