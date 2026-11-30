"""All tables. Prototype: no password/auth columns (demo user picker only)."""
import uuid
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import (
    JSON, Boolean, CheckConstraint, Date, DateTime, ForeignKey, Integer, Numeric,
    String, Text, UniqueConstraint, Index, func, text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base

JSONType = JSON().with_variant(JSONB(), "postgresql")


def _id():
    return mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)


def _fk(table: str, nullable=False, index=True):
    return mapped_column(UUID(as_uuid=True), ForeignKey(f"{table}.id"), nullable=nullable, index=index)


def _ts():
    return mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class Facility(Base):
    __tablename__ = "facilities"
    id: Mapped[uuid.UUID] = _id()
    name: Mapped[str] = mapped_column(String(200))
    latitude: Mapped[float]
    longitude: Mapped[float]
    is_simulated: Mapped[bool] = mapped_column(Boolean, default=True)


class User(Base):
    __tablename__ = "users"
    id: Mapped[uuid.UUID] = _id()
    facility_id: Mapped[uuid.UUID | None] = _fk("facilities", nullable=True)
    full_name: Mapped[str] = mapped_column(String(200))
    email: Mapped[str] = mapped_column(String(200), unique=True)
    role: Mapped[str] = mapped_column(String(30))  # pharmacist|facility_admin|waste_officer|platform_admin
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)


class Item(Base):
    __tablename__ = "items"
    id: Mapped[uuid.UUID] = _id()
    name: Mapped[str] = mapped_column(String(200))
    strength: Mapped[str | None] = mapped_column(String(100))
    form: Mapped[str | None] = mapped_column(String(100))
    unit: Mapped[str] = mapped_column(String(50), default="unit")
    category: Mapped[str] = mapped_column(String(30))
    controlled: Mapped[bool] = mapped_column(Boolean, default=False)
    temperature_sensitive: Mapped[bool] = mapped_column(Boolean, default=False)


class FacilityItemSetting(Base):
    __tablename__ = "facility_item_settings"
    facility_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("facilities.id"), primary_key=True)
    item_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("items.id"), primary_key=True)
    lead_time_days: Mapped[int] = mapped_column(Integer)
    safety_days: Mapped[int] = mapped_column(Integer, default=4)
    season_factor: Mapped[Decimal] = mapped_column(Numeric(6, 3), default=Decimal("1.0"))
    units_per_case: Mapped[int | None] = mapped_column(Integer)
    __table_args__ = (
        CheckConstraint("lead_time_days >= 0"),
        CheckConstraint("season_factor > 0"),
        CheckConstraint("units_per_case IS NULL OR units_per_case > 0"),
    )


class Batch(Base):
    __tablename__ = "batches"
    id: Mapped[uuid.UUID] = _id()
    facility_id: Mapped[uuid.UUID] = _fk("facilities")
    item_id: Mapped[uuid.UUID] = _fk("items")
    batch_number: Mapped[str | None] = mapped_column(String(100))
    nafdac_reg_no: Mapped[str | None] = mapped_column(String(100))
    expiry_date: Mapped[date | None] = mapped_column(Date, index=True)
    quantity_on_hand: Mapped[int] = mapped_column(Integer, default=0)
    quantity_reserved: Mapped[int] = mapped_column(Integer, default=0)
    status: Mapped[str] = mapped_column(String(20), default="available", index=True)
    packaging_condition: Mapped[str] = mapped_column(String(20), default="unknown")
    storage_declaration: Mapped[str | None] = mapped_column(String(200))
    source_transfer_line_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), unique=True)
    __table_args__ = (
        CheckConstraint("quantity_on_hand >= 0", name="ck_on_hand_nonneg"),
        CheckConstraint("quantity_reserved >= 0", name="ck_reserved_nonneg"),
        CheckConstraint("quantity_reserved <= quantity_on_hand", name="ck_reserved_le_on_hand"),
    )


class DispensingRecord(Base):
    __tablename__ = "dispensing_records"
    id: Mapped[uuid.UUID] = _id()
    facility_id: Mapped[uuid.UUID] = _fk("facilities")
    item_id: Mapped[uuid.UUID] = _fk("items")
    record_date: Mapped[date] = mapped_column(Date)
    quantity: Mapped[int] = mapped_column(Integer)
    stocked_out: Mapped[bool] = mapped_column(Boolean, default=False)
    __table_args__ = (
        UniqueConstraint("facility_id", "item_id", "record_date"),
        CheckConstraint("quantity >= 0"),
    )


class IncomingSupply(Base):
    __tablename__ = "incoming_supplies"
    id: Mapped[uuid.UUID] = _id()
    facility_id: Mapped[uuid.UUID] = _fk("facilities")
    item_id: Mapped[uuid.UUID] = _fk("items")
    quantity: Mapped[int] = mapped_column(Integer)
    expected_date: Mapped[date] = mapped_column(Date)
    status: Mapped[str] = mapped_column(String(20), default="confirmed")
    expiry_date: Mapped[date | None] = mapped_column(Date, nullable=True)  # known expiry of the ordered stock


class Transfer(Base):
    __tablename__ = "transfers"
    id: Mapped[uuid.UUID] = _id()
    kind: Mapped[str] = mapped_column(String(20))  # shortage|expiry_rescue
    item_id: Mapped[uuid.UUID] = _fk("items")
    donor_facility_id: Mapped[uuid.UUID] = _fk("facilities")
    receiver_facility_id: Mapped[uuid.UUID] = _fk("facilities")
    quantity: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(30), default="requested", index=True)
    created_by: Mapped[uuid.UUID] = _fk("users")
    created_via: Mapped[str] = mapped_column(String(10), default="manual")
    idempotency_key: Mapped[str | None] = mapped_column(String(100))
    request_hash: Mapped[str | None] = mapped_column(String(64))
    source_batch_id: Mapped[uuid.UUID | None] = _fk("batches", nullable=True, index=False)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = _ts()
    updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    donor_approved_by: Mapped[uuid.UUID | None] = _fk("users", nullable=True, index=False)
    donor_approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    receiver_approved_by: Mapped[uuid.UUID | None] = _fk("users", nullable=True, index=False)
    receiver_approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    dispatched_by: Mapped[uuid.UUID | None] = _fk("users", nullable=True, index=False)
    dispatched_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    received_by: Mapped[uuid.UUID | None] = _fk("users", nullable=True, index=False)
    received_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    status_reason: Mapped[str | None] = mapped_column(Text)
    fulfilment_stage: Mapped[str | None] = mapped_column(String(20))  # preparing|ready_for_pickup|arrived
    expected_arrival: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    __table_args__ = (
        CheckConstraint("donor_facility_id <> receiver_facility_id", name="ck_donor_ne_receiver"),
        CheckConstraint("quantity > 0"),
        UniqueConstraint("created_by", "idempotency_key"),
    )


class TransferEvent(Base):
    """Insert-only. Staff-recorded status updates, not live tracking."""
    __tablename__ = "transfer_events"
    id: Mapped[uuid.UUID] = _id()
    transfer_id: Mapped[uuid.UUID] = _fk("transfers")
    event_type: Mapped[str] = mapped_column(String(30))
    actor_type: Mapped[str] = mapped_column(String(10))  # user|agent|system
    actor_user_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    facility_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    note: Mapped[str | None] = mapped_column(Text)
    expected_arrival: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = _ts()
    __table_args__ = (
        Index("uq_transfer_milestone", "transfer_id", "event_type", unique=True,
              postgresql_where=text("event_type NOT IN ('delay_update', 'problem_reported')")),
    )


class TransferLine(Base):
    __tablename__ = "transfer_lines"
    id: Mapped[uuid.UUID] = _id()
    transfer_id: Mapped[uuid.UUID] = _fk("transfers")
    batch_id: Mapped[uuid.UUID] = _fk("batches")
    quantity: Mapped[int] = mapped_column(Integer)
    __table_args__ = (CheckConstraint("quantity > 0"),)


class StockMovement(Base):
    __tablename__ = "stock_movements"
    id: Mapped[uuid.UUID] = _id()
    batch_id: Mapped[uuid.UUID] = _fk("batches")
    transfer_line_id: Mapped[uuid.UUID | None] = _fk("transfer_lines", nullable=True, index=False)
    disposition_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    type: Mapped[str] = mapped_column(String(30))
    quantity: Mapped[int] = mapped_column(Integer)
    actor_user_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    created_at: Mapped[datetime] = _ts()
    __table_args__ = (
        Index("uq_movement_line_type", "transfer_line_id", "type", unique=True,
              postgresql_where=text("transfer_line_id IS NOT NULL")),
    )


class ProcurementDraft(Base):
    __tablename__ = "procurement_drafts"
    id: Mapped[uuid.UUID] = _id()
    facility_id: Mapped[uuid.UUID] = _fk("facilities")
    item_id: Mapped[uuid.UUID] = _fk("items")
    quantity: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(20), default="draft")
    created_by: Mapped[uuid.UUID] = _fk("users", index=False)
    created_via: Mapped[str] = mapped_column(String(10), default="manual")
    created_at: Mapped[datetime] = _ts()


class Handler(Base):
    __tablename__ = "handlers"
    id: Mapped[uuid.UUID] = _id()
    name: Mapped[str] = mapped_column(String(200))
    type: Mapped[str] = mapped_column(String(20))  # disposal|recycler
    is_placeholder: Mapped[bool] = mapped_column(Boolean, default=True)


class DispositionRecord(Base):
    __tablename__ = "disposition_records"
    id: Mapped[uuid.UUID] = _id()
    facility_id: Mapped[uuid.UUID] = _fk("facilities")
    batch_id: Mapped[uuid.UUID | None] = _fk("batches", nullable=True)
    description: Mapped[str] = mapped_column(String(300))
    category: Mapped[str] = mapped_column(String(30))
    quantity: Mapped[int] = mapped_column(Integer)
    unit: Mapped[str] = mapped_column(String(50), default="unit")
    facts: Mapped[dict] = mapped_column(JSONType)
    rule_code: Mapped[str] = mapped_column(String(4))
    suggested_route: Mapped[str] = mapped_column(String(30))
    allowed_routes: Mapped[list] = mapped_column(JSONType)
    confirmed_route: Mapped[str | None] = mapped_column(String(30))
    status: Mapped[str] = mapped_column(String(20), default="flagged", index=True)
    created_at: Mapped[datetime] = _ts()
    confirmed_by: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    change_reason: Mapped[str | None] = mapped_column(Text)
    handler_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    handed_over_by: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    handed_over_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    certificate_reference: Mapped[str | None] = mapped_column(String(200))
    closed_by: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class AgentRun(Base):
    __tablename__ = "agent_runs"
    id: Mapped[uuid.UUID] = _id()
    user_id: Mapped[uuid.UUID] = _fk("users")
    facility_id: Mapped[uuid.UUID] = _fk("facilities")
    goal: Mapped[str] = mapped_column(String(30))
    mode: Mapped[str] = mapped_column(String(10))  # ai|rules
    status: Mapped[str] = mapped_column(String(20), default="running")
    steps: Mapped[list] = mapped_column(JSONType, default=list)
    summary: Mapped[dict | None] = mapped_column(JSONType)
    trigger: Mapped[str] = mapped_column(String(10), default="user", server_default="user")  # user|worker
    situation_hash: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = _ts()


class AuditEvent(Base):
    __tablename__ = "audit_events"
    id: Mapped[uuid.UUID] = _id()
    actor_user_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    facility_id: Mapped[uuid.UUID | None] = _fk("facilities", nullable=True)
    action: Mapped[str] = mapped_column(String(60))
    entity_type: Mapped[str] = mapped_column(String(40))
    entity_id: Mapped[str | None] = mapped_column(String(60))
    detail: Mapped[dict] = mapped_column(JSONType, default=dict)
    created_at: Mapped[datetime] = _ts()


class WeatherWeekly(Base):
    """Aggregated weekly weather. Simulated in this prototype."""
    __tablename__ = "weather_weekly"
    id: Mapped[uuid.UUID] = _id()
    facility_id: Mapped[uuid.UUID] = _fk("facilities")
    week_start: Mapped[date] = mapped_column(Date)  # Monday
    rainfall_mm: Mapped[float | None]
    mean_temp_c: Mapped[float | None]
    mean_humidity: Mapped[float | None]
    source: Mapped[str] = mapped_column(String(20), default="simulated")
    __table_args__ = (UniqueConstraint("facility_id", "week_start"),)


class IllnessWeekly(Base):
    """Aggregated weekly counts per condition. No individual or patient data."""
    __tablename__ = "illness_weekly"
    id: Mapped[uuid.UUID] = _id()
    facility_id: Mapped[uuid.UUID] = _fk("facilities")
    condition: Mapped[str] = mapped_column(String(30))
    week_start: Mapped[date] = mapped_column(Date)
    cases: Mapped[int] = mapped_column(Integer)
    is_complete: Mapped[bool] = mapped_column(Boolean, default=True)
    __table_args__ = (UniqueConstraint("facility_id", "condition", "week_start"),
                      CheckConstraint("cases >= 0"))


class ItemConditionMap(Base):
    """Pharmacist-set link from a condition to a supply. The model never chooses a drug."""
    __tablename__ = "item_condition_map"
    id: Mapped[uuid.UUID] = _id()
    item_id: Mapped[uuid.UUID] = _fk("items")
    condition: Mapped[str] = mapped_column(String(30))
    set_by: Mapped[str] = mapped_column(String(100), default="simulated pharmacist setting")
    __table_args__ = (UniqueConstraint("item_id"),)


class ForecastRun(Base):
    __tablename__ = "forecast_runs"
    id: Mapped[uuid.UUID] = _id()
    facility_id: Mapped[uuid.UUID] = _fk("facilities")
    condition: Mapped[str] = mapped_column(String(30))
    as_of_week: Mapped[date] = mapped_column(Date)
    history_weeks: Mapped[int] = mapped_column(Integer)
    method: Mapped[str] = mapped_column(String(30))
    predictions: Mapped[dict] = mapped_column(JSONType)
    backtest: Mapped[dict] = mapped_column(JSONType)
    demand_factor: Mapped[Decimal] = mapped_column(Numeric(6, 3), default=Decimal("1.0"))
    factor_capped: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = _ts()


class RestockSchedule(Base):
    """A facility's planned restock cycle for one item. A scheduled delivery is NOT confirmed stock;
    confirmed orders stay in incoming_supplies."""
    __tablename__ = "restock_schedules"
    id: Mapped[uuid.UUID] = _id()
    facility_id: Mapped[uuid.UUID] = _fk("facilities")
    item_id: Mapped[uuid.UUID] = _fk("items")
    next_delivery_date: Mapped[date] = mapped_column(Date)
    following_delivery_date: Mapped[date] = mapped_column(Date)
    supplier_name: Mapped[str | None] = mapped_column(String(120))
    supplier_lead_days: Mapped[int] = mapped_column(Integer, default=0)
    assumed_shelf_life_days: Mapped[int] = mapped_column(Integer)
    planned_quantity: Mapped[int | None] = mapped_column(Integer)
    updated_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))
    updated_at: Mapped[datetime] = _ts()
    __table_args__ = (UniqueConstraint("facility_id", "item_id"),
                      CheckConstraint("following_delivery_date > next_delivery_date"),
                      CheckConstraint("supplier_lead_days >= 0"),
                      CheckConstraint("assumed_shelf_life_days > 0"),
                      CheckConstraint("planned_quantity IS NULL OR planned_quantity >= 0"))
