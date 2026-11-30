"""Background worker. `python -m scripts.run_worker --interval 300` (or --once)."""
import argparse

from app.core.database import SessionLocal
from app.modules.agent.worker import loop

if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--interval", type=int, default=300, help="seconds between scans")
    ap.add_argument("--once", action="store_true")
    a = ap.parse_args()
    loop(a.interval, SessionLocal, once=a.once)
