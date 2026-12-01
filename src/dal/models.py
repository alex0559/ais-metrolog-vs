"""Реляционная модель АИС «Метролог-ВС» в третьей нормальной форме.

Десять таблиц описывают цепочку «воинская часть → подразделение → образец ВВСТ
→ экземпляр СИ» и журналы поверки, ремонта и информационной безопасности.
Признак боеготовности образца в таблице не хранится: его считает сервис
метрологии по ГОСТ В (просроченное или недоступное бортовое СИ / КПА без замены).
Перечни значений совпадают с src.config и одинаково применимы к SQLite и PostgreSQL:
нативный ENUM СУБД не используется.
"""

from __future__ import annotations

from datetime import date, datetime, timezone
from typing import Optional

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
    true,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

from src.config import (
    AUDIT_ACTIONS,
    HASH_ALGORITHM_LABEL,
    INSTRUMENT_STATUSES,
    MAINTENANCE_EVENT_TYPES,
    OPERATION_MODE_COEFFICIENTS,
    PLACEMENT_TYPES,
    VERIFICATION_ORGANS,
    VERIFICATION_RESULTS,
)


class Base(DeclarativeBase):
    """Базовый класс моделей SQLAlchemy 2.0."""


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _sql_in(column: str, values: tuple[str, ...] | dict[str, float]) -> str:
    items = values.keys() if isinstance(values, dict) else values
    quoted = ", ".join("'" + item.replace("'", "''") + "'" for item in items)
    return f"{column} IN ({quoted})"


class Role(Base):
    """Роль RBAC. Коды фиксированы политикой доступа АИС."""

    __tablename__ = "roles"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    code: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")

    users: Mapped[list["User"]] = relationship(back_populates="role")

    def __repr__(self) -> str:
        return f"Role(code={self.code!r})"


class Unit(Base):
    """Подразделение воинской части. Корень дерева — управление в/ч."""

    __tablename__ = "units"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    code: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    parent_unit_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("units.id", name="fk_units_parent_unit_id"),
        nullable=True,
    )

    parent: Mapped[Optional["Unit"]] = relationship(
        back_populates="children",
        remote_side=lambda: [Unit.id],
        foreign_keys=lambda: [Unit.parent_unit_id],
    )
    children: Mapped[list["Unit"]] = relationship(
        back_populates="parent",
        foreign_keys=lambda: [Unit.parent_unit_id],
    )
    users: Mapped[list["User"]] = relationship(back_populates="unit")
    equipment: Mapped[list["MilitaryEquipment"]] = relationship(back_populates="unit")
    instruments: Mapped[list["Instrument"]] = relationship(back_populates="unit")

    def __repr__(self) -> str:
        return f"Unit(code={self.code!r})"


class User(Base):
    """Учётная запись. Пароль хранится только как PBKDF2-HMAC-SHA256 (СТБ 34.101.31)."""

    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    username: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    full_name: Mapped[str] = mapped_column(String(255), nullable=False)
    military_rank: Mapped[str] = mapped_column(String(128), nullable=False)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    salt: Mapped[str] = mapped_column(String(255), nullable=False)
    hash_algorithm: Mapped[str] = mapped_column(
        String(128),
        nullable=False,
        default=HASH_ALGORITHM_LABEL,
        server_default=f"'{HASH_ALGORITHM_LABEL}'",
    )
    role_id: Mapped[int] = mapped_column(ForeignKey("roles.id"), nullable=False, index=True)
    unit_id: Mapped[Optional[int]] = mapped_column(ForeignKey("units.id"), nullable=True, index=True)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True, server_default=true())
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utc_now)

    role: Mapped["Role"] = relationship(back_populates="users")
    unit: Mapped[Optional["Unit"]] = relationship(back_populates="users")
    verification_logs: Mapped[list["VerificationLog"]] = relationship(back_populates="performed_by")
    maintenance_logs: Mapped[list["MaintenanceLog"]] = relationship(back_populates="performed_by")
    audit_logs: Mapped[list["AuditLog"]] = relationship(back_populates="user")

    def __repr__(self) -> str:
        return f"User(username={self.username!r})"


class MilitaryEquipment(Base):
    """Образец ВВСТ. Боеготовность по метрологии вычисляется, а не хранится."""

    __tablename__ = "military_equipment"
    __table_args__ = (
        CheckConstraint(
            _sql_in("operation_mode", OPERATION_MODE_COEFFICIENTS),
            name="ck_military_equipment_operation_mode",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    unit_id: Mapped[int] = mapped_column(ForeignKey("units.id"), nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    index_code: Mapped[str] = mapped_column(String(64), nullable=False)
    serial_or_chassis_number: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    operation_mode: Mapped[str] = mapped_column(String(64), nullable=False)
    mode_changed_at: Mapped[date] = mapped_column(Date, nullable=False)
    notes: Mapped[str] = mapped_column(Text, nullable=False, default="")

    unit: Mapped["Unit"] = relationship(back_populates="equipment")
    instruments: Mapped[list["Instrument"]] = relationship(back_populates="equipment")

    def __repr__(self) -> str:
        return f"MilitaryEquipment(chassis={self.serial_or_chassis_number!r})"


class MeasurementType(Base):
    """Род измерений по классификатору метрологической службы."""

    __tablename__ = "measurement_types"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    code: Mapped[str] = mapped_column(String(32), unique=True, nullable=False)
    name: Mapped[str] = mapped_column(String(255), nullable=False)

    models: Mapped[list["InstrumentModel"]] = relationship(back_populates="measurement_type")

    def __repr__(self) -> str:
        return f"MeasurementType(code={self.code!r})"


class InstrumentModel(Base):
    """Тип СИ: базовый МПИ и орган поверки по умолчанию (СТБ 8003)."""

    __tablename__ = "instrument_models"
    __table_args__ = (
        CheckConstraint(
            "base_mpe_months > 0",
            name="ck_instrument_models_base_mpe_months",
        ),
        CheckConstraint(
            _sql_in("default_verification_organ", VERIFICATION_ORGANS),
            name="ck_instrument_models_verification_organ",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    index_code: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    measurement_type_id: Mapped[int] = mapped_column(
        ForeignKey("measurement_types.id"),
        nullable=False,
        index=True,
    )
    accuracy_class: Mapped[str] = mapped_column(String(64), nullable=False)
    measurement_range: Mapped[str] = mapped_column(String(255), nullable=False)
    base_mpe_months: Mapped[int] = mapped_column(Integer, nullable=False)
    storage_mpe_multiplier: Mapped[float] = mapped_column(
        Float,
        nullable=False,
        default=2.0,
        server_default="2.0",
    )
    default_verification_organ: Mapped[str] = mapped_column(String(64), nullable=False)

    measurement_type: Mapped["MeasurementType"] = relationship(back_populates="models")
    instruments: Mapped[list["Instrument"]] = relationship(back_populates="model")

    def __repr__(self) -> str:
        return f"InstrumentModel(index_code={self.index_code!r})"


class Instrument(Base):
    """Цифровой паспорт экземпляра СИ военного назначения."""

    __tablename__ = "instruments"
    __table_args__ = (
        UniqueConstraint("model_id", "serial_number", name="uq_instruments_model_serial"),
        CheckConstraint(_sql_in("placement_type", PLACEMENT_TYPES), name="ck_instruments_placement_type"),
        CheckConstraint(_sql_in("status", INSTRUMENT_STATUSES), name="ck_instruments_status"),
        CheckConstraint(
            "value_category >= 1 AND value_category <= 5",
            name="ck_instruments_value_category",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    model_id: Mapped[int] = mapped_column(ForeignKey("instrument_models.id"), nullable=False, index=True)
    unit_id: Mapped[int] = mapped_column(ForeignKey("units.id"), nullable=False, index=True)
    equipment_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("military_equipment.id"),
        nullable=True,
        index=True,
    )
    placement_type: Mapped[str] = mapped_column(String(64), nullable=False)
    serial_number: Mapped[str] = mapped_column(String(128), nullable=False)
    inventory_number: Mapped[str] = mapped_column(String(64), nullable=False)
    manufacture_year: Mapped[int] = mapped_column(Integer, nullable=False)
    value_category: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(64), nullable=False)
    last_verification_date: Mapped[date] = mapped_column(Date, nullable=False)
    next_verification_date: Mapped[date] = mapped_column(Date, nullable=False)
    replaced_by_instrument_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("instruments.id", ondelete="SET NULL", name="fk_instruments_replaced_by"),
        nullable=True,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=_utc_now,
        onupdate=_utc_now,
    )

    model: Mapped["InstrumentModel"] = relationship(back_populates="instruments")
    unit: Mapped["Unit"] = relationship(back_populates="instruments")
    equipment: Mapped[Optional["MilitaryEquipment"]] = relationship(back_populates="instruments")
    replaced_by: Mapped[Optional["Instrument"]] = relationship(
        remote_side=lambda: [Instrument.id],
        foreign_keys=lambda: [Instrument.replaced_by_instrument_id],
    )
    verification_logs: Mapped[list["VerificationLog"]] = relationship(back_populates="instrument")
    maintenance_logs: Mapped[list["MaintenanceLog"]] = relationship(
        back_populates="instrument",
        foreign_keys=lambda: [MaintenanceLog.instrument_id],
    )

    def __repr__(self) -> str:
        return f"Instrument(serial_number={self.serial_number!r}, status={self.status!r})"


class VerificationLog(Base):
    """Запись о поверке СИ. Номер свидетельства участвует в идемпотентном обмене."""

    __tablename__ = "verification_logs"
    __table_args__ = (
        UniqueConstraint(
            "instrument_id",
            "certificate_or_stamp_number",
            "verification_date",
            name="uq_verification_natural_key",
        ),
        CheckConstraint(_sql_in("result", VERIFICATION_RESULTS), name="ck_verification_logs_result"),
        CheckConstraint(
            _sql_in("verification_organ", VERIFICATION_ORGANS),
            name="ck_verification_logs_organ",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    instrument_id: Mapped[int] = mapped_column(ForeignKey("instruments.id"), nullable=False, index=True)
    verification_date: Mapped[date] = mapped_column(Date, nullable=False)
    next_verification_date: Mapped[date] = mapped_column(Date, nullable=False)
    result: Mapped[str] = mapped_column(String(32), nullable=False)
    certificate_or_stamp_number: Mapped[str] = mapped_column(String(128), nullable=False)
    verification_organ: Mapped[str] = mapped_column(String(64), nullable=False)
    performed_by_user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), nullable=False, index=True)
    notes: Mapped[str] = mapped_column(Text, nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utc_now)

    instrument: Mapped["Instrument"] = relationship(back_populates="verification_logs")
    performed_by: Mapped["User"] = relationship(back_populates="verification_logs")


class MaintenanceLog(Base):
    """Ремонт, перемещение, смена режима ВВСТ и горячая замена из обменного фонда."""

    __tablename__ = "maintenance_logs"
    __table_args__ = (
        CheckConstraint(
            _sql_in("event_type", MAINTENANCE_EVENT_TYPES),
            name="ck_maintenance_logs_event_type",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    instrument_id: Mapped[int] = mapped_column(ForeignKey("instruments.id"), nullable=False, index=True)
    event_type: Mapped[str] = mapped_column(String(64), nullable=False)
    event_date: Mapped[date] = mapped_column(Date, nullable=False)
    from_unit_id: Mapped[Optional[int]] = mapped_column(ForeignKey("units.id"), nullable=True)
    to_unit_id: Mapped[Optional[int]] = mapped_column(ForeignKey("units.id"), nullable=True)
    from_equipment_id: Mapped[Optional[int]] = mapped_column(ForeignKey("military_equipment.id"), nullable=True)
    to_equipment_id: Mapped[Optional[int]] = mapped_column(ForeignKey("military_equipment.id"), nullable=True)
    replacement_instrument_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("instruments.id", ondelete="SET NULL"),
        nullable=True,
    )
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    performed_by_user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), nullable=False, index=True)

    instrument: Mapped["Instrument"] = relationship(
        back_populates="maintenance_logs",
        foreign_keys=lambda: [MaintenanceLog.instrument_id],
    )
    from_unit: Mapped[Optional["Unit"]] = relationship(foreign_keys=lambda: [MaintenanceLog.from_unit_id])
    to_unit: Mapped[Optional["Unit"]] = relationship(foreign_keys=lambda: [MaintenanceLog.to_unit_id])
    from_equipment: Mapped[Optional["MilitaryEquipment"]] = relationship(
        foreign_keys=lambda: [MaintenanceLog.from_equipment_id],
    )
    to_equipment: Mapped[Optional["MilitaryEquipment"]] = relationship(
        foreign_keys=lambda: [MaintenanceLog.to_equipment_id],
    )
    replacement_instrument: Mapped[Optional["Instrument"]] = relationship(
        foreign_keys=lambda: [MaintenanceLog.replacement_instrument_id],
    )
    performed_by: Mapped["User"] = relationship(back_populates="maintenance_logs")


class AuditLog(Base):
    """Неизменяемая запись журнала ИБ. Допустим только INSERT.

    UPDATE и DELETE блокируются событием ORM и SQL-триггером диалекта.
    integrity_hash связывает строку с предыдущей (хэш-цепочка).
    """

    __tablename__ = "audit_logs"
    __table_args__ = (
        CheckConstraint(_sql_in("action", AUDIT_ACTIONS), name="ck_audit_logs_action"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id"), nullable=True, index=True)
    username_snapshot: Mapped[str] = mapped_column(String(64), nullable=False)
    timestamp: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=_utc_now)
    action: Mapped[str] = mapped_column(String(32), nullable=False)
    table_name: Mapped[str] = mapped_column(String(64), nullable=False)
    record_id: Mapped[str] = mapped_column(String(64), nullable=False)
    old_values_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    new_values_json: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    integrity_hash: Mapped[str] = mapped_column(String(64), nullable=False)

    user: Mapped[Optional["User"]] = relationship(back_populates="audit_logs")
