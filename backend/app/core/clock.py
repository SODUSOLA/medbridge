from datetime import date, datetime, timezone

_override: date | None = None


def today() -> date:
    return _override or datetime.now(timezone.utc).date()


def now() -> datetime:
    return datetime.now(timezone.utc)


def set_today(d: date | None) -> None:
    """Tests only."""
    global _override
    _override = d
