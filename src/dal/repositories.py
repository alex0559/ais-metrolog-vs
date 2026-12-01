"""Репозитории АИС «Метролог-ВС».

Слой доступа к данным: выборки и вставка журналов. Правила метрологии
(светофор, МПИ, боеготовность, горячая замена) здесь не считаются — их
исполняет MetrologyService. UI в эти классы не обращается.
"""

from __future__ import annotations

from datetime import date
from typing import Sequence

from sqlalchemy import exists, select
from sqlalchemy.orm import Session, aliased, joinedload, selectinload

from src.config import COMBAT_PLACEMENT_TYPES
from src.dal.models import (
    AuditLog,
    Instrument,
    InstrumentModel,
    MaintenanceLog,
    MeasurementType,
    MilitaryEquipment,
    Role,
    Unit,
    User,
    VerificationLog,
)

EXCHANGE_FUND_PLACEMENT = "Обменный фонд (Склад)"
EXCHANGE_FUND_STATUS = "Исправен"


class UnitRepository:
    """Подразделения воинской части и обход дерева parent_unit_id."""

    def __init__(self, session: Session) -> None:
        self.session = session

    def get(self, unit_id: int) -> Unit | None:
        """Возвращает подразделение или None."""
        return self.session.get(Unit, unit_id)

    def require(self, unit_id: int) -> Unit:
        """Возвращает подразделение либо поднимает ValueError."""
        unit = self.get(unit_id)
        if unit is None:
            raise ValueError(f"Подразделение с идентификатором {unit_id} не найдено.")
        return unit

    def list_all(self) -> list[Unit]:
        """Все подразделения, отсортированные по идентификатору."""
        stmt = select(Unit).order_by(Unit.id)
        return list(self.session.scalars(stmt).all())

    def get_by_code(self, code: str) -> Unit | None:
        """Подразделение по натуральному ключу ``code``."""
        stmt = select(Unit).where(Unit.code == code)
        return self.session.scalars(stmt).one_or_none()

    def add(self, unit: Unit) -> Unit:
        """Вставляет подразделение и возвращает его с присвоенным идентификатором."""
        self.session.add(unit)
        self.session.flush()
        return unit

    def with_ancestors(self, unit_ids: Sequence[int]) -> list[Unit]:
        """Переданные узлы и все предки до корня дерева части.

        Обмен ``.msync`` восстанавливает ``parent_unit_id`` по коду,
        поэтому контейнер подразделения включает путь до управления части.
        """
        catalog = self.list_all()
        by_id = {unit.id: unit for unit in catalog}
        needed: set[int] = set()
        for unit_id in unit_ids:
            current = by_id.get(unit_id)
            while current is not None and current.id not in needed:
                needed.add(current.id)
                parent_id = current.parent_unit_id
                current = by_id.get(parent_id) if parent_id is not None else None
        return [unit for unit in catalog if unit.id in needed]

    def subtree_ids(self, unit_id: int) -> list[int]:
        """Идентификаторы подразделения и всех потомков.

        Видимость командира подразделения в матрице RBAC — этот узел и ниже.
        В seed у узлов нет детей, обход всё равно рекурсивный.
        """
        self.require(unit_id)
        children: dict[int | None, list[int]] = {}
        for unit in self.list_all():
            children.setdefault(unit.parent_unit_id, []).append(unit.id)
        ordered: list[int] = []
        stack = [unit_id]
        seen: set[int] = set()
        while stack:
            current = stack.pop()
            if current in seen:
                continue
            seen.add(current)
            ordered.append(current)
            stack.extend(children.get(current, []))
        return ordered


class UserRepository:
    """Учётные записи. Пароль здесь не проверяется."""

    def __init__(self, session: Session) -> None:
        self.session = session

    def get_with_role(self, user_id: int) -> User | None:
        """Пользователь вместе с ролью RBAC и подразделением."""
        stmt = (
            select(User)
            .options(joinedload(User.role), joinedload(User.unit))
            .where(User.id == user_id)
        )
        return self.session.scalars(stmt).one_or_none()

    def get_by_username(self, username: str) -> User | None:
        """Учётная запись по логину. Роль и подразделение подгружаются сразу."""
        stmt = (
            select(User)
            .options(joinedload(User.role), joinedload(User.unit))
            .where(User.username == username)
        )
        return self.session.scalars(stmt).one_or_none()

    def list_with_roles(self) -> list[User]:
        """Все учётные записи для экрана администратора безопасности."""
        stmt = (
            select(User)
            .options(joinedload(User.role), joinedload(User.unit))
            .order_by(User.id)
        )
        return list(self.session.scalars(stmt).unique().all())

    def add(self, user: User) -> User:
        """Вставляет учётную запись. Удаление пользователей слой не предоставляет."""
        self.session.add(user)
        self.session.flush()
        return user


class RoleRepository:
    """Справочник ролей RBAC. Коды заводит seed, сервис их только читает."""

    def __init__(self, session: Session) -> None:
        self.session = session

    def get_by_code(self, code: str) -> Role | None:
        """Роль по коду ``CHIEF_METROLOGIST`` / ``VERIFIER`` / ``UNIT_OFFICER`` / ``SECURITY_ADMIN``."""
        stmt = select(Role).where(Role.code == code)
        return self.session.scalars(stmt).one_or_none()

    def require_by_code(self, code: str) -> Role:
        """Роль по коду либо ``ValueError``, если код вне матрицы seed."""
        role = self.get_by_code(code)
        if role is None:
            raise ValueError(f"Роль с кодом {code} не заведена в справочнике.")
        return role

    def list_all(self) -> list[Role]:
        """Все роли в порядке идентификатора."""
        stmt = select(Role).order_by(Role.id)
        return list(self.session.scalars(stmt).all())


class MeasurementTypeRepository:
    """Рода (виды) измерений."""

    def __init__(self, session: Session) -> None:
        self.session = session

    def get(self, measurement_type_id: int) -> MeasurementType | None:
        return self.session.get(MeasurementType, measurement_type_id)

    def require(self, measurement_type_id: int) -> MeasurementType:
        item = self.get(measurement_type_id)
        if item is None:
            raise ValueError(f"Вид измерений с идентификатором {measurement_type_id} не найден.")
        return item

    def get_by_code(self, code: str) -> MeasurementType | None:
        """Вид измерений по натуральному ключу."""
        stmt = select(MeasurementType).where(MeasurementType.code == code)
        return self.session.scalars(stmt).one_or_none()

    def list_all(self) -> list[MeasurementType]:
        """Все виды измерений."""
        stmt = select(MeasurementType).order_by(MeasurementType.id)
        return list(self.session.scalars(stmt).all())

    def add(self, item: MeasurementType) -> MeasurementType:
        """Вставляет вид измерений."""
        self.session.add(item)
        self.session.flush()
        return item


class InstrumentModelRepository:
    """Типы СИ. Натуральный ключ обмена — ``index_code``."""

    def __init__(self, session: Session) -> None:
        self.session = session

    def get_by_index_code(self, index_code: str) -> InstrumentModel | None:
        """Тип СИ по индексу модели."""
        stmt = (
            select(InstrumentModel)
            .options(selectinload(InstrumentModel.measurement_type))
            .where(InstrumentModel.index_code == index_code)
        )
        return self.session.scalars(stmt).one_or_none()

    def list_by_ids(self, model_ids: Sequence[int]) -> list[InstrumentModel]:
        """Типы СИ по идентификаторам вместе с видом измерений."""
        if len(model_ids) == 0:
            return []
        stmt = (
            select(InstrumentModel)
            .options(selectinload(InstrumentModel.measurement_type))
            .where(InstrumentModel.id.in_(tuple(model_ids)))
            .order_by(InstrumentModel.id)
        )
        return list(self.session.scalars(stmt).unique().all())

    def add(self, model: InstrumentModel) -> InstrumentModel:
        """Вставляет тип СИ."""
        self.session.add(model)
        self.session.flush()
        return model

    def list_all(self) -> list[InstrumentModel]:
        """Все типы СИ с родом измерений для форм паспорта и реестра."""
        stmt = (
            select(InstrumentModel)
            .options(selectinload(InstrumentModel.measurement_type))
            .order_by(InstrumentModel.index_code)
        )
        return list(self.session.scalars(stmt).unique().all())


class MilitaryEquipmentRepository:
    """Образцы ВВСТ."""

    def __init__(self, session: Session) -> None:
        self.session = session

    def get(self, equipment_id: int) -> MilitaryEquipment | None:
        stmt = (
            select(MilitaryEquipment)
            .options(selectinload(MilitaryEquipment.unit))
            .where(MilitaryEquipment.id == equipment_id)
        )
        return self.session.scalars(stmt).one_or_none()

    def require(self, equipment_id: int) -> MilitaryEquipment:
        equipment = self.get(equipment_id)
        if equipment is None:
            raise ValueError(f"Образец ВВСТ с идентификатором {equipment_id} не найден.")
        return equipment

    def get_by_chassis(self, serial_or_chassis_number: str) -> MilitaryEquipment | None:
        """Образец ВВСТ по заводскому или шассийному номеру."""
        stmt = (
            select(MilitaryEquipment)
            .options(selectinload(MilitaryEquipment.unit))
            .where(MilitaryEquipment.serial_or_chassis_number == serial_or_chassis_number)
        )
        return self.session.scalars(stmt).one_or_none()

    def add(self, equipment: MilitaryEquipment) -> MilitaryEquipment:
        """Вставляет образец ВВСТ."""
        self.session.add(equipment)
        self.session.flush()
        return equipment

    def list_filtered(self, unit_ids: Sequence[int] | None = None) -> list[MilitaryEquipment]:
        """Образцы части либо только указанных подразделений."""
        if unit_ids is not None and len(unit_ids) == 0:
            return []
        stmt = select(MilitaryEquipment).options(selectinload(MilitaryEquipment.unit)).order_by(MilitaryEquipment.id)
        if unit_ids is not None:
            stmt = stmt.where(MilitaryEquipment.unit_id.in_(tuple(unit_ids)))
        return list(self.session.scalars(stmt).all())


class InstrumentRepository:
    """Цифровые паспорта экземпляров СИ."""

    def __init__(self, session: Session) -> None:
        self.session = session

    def get(self, instrument_id: int) -> Instrument | None:
        stmt = (
            select(Instrument)
            .options(
                selectinload(Instrument.model).selectinload(InstrumentModel.measurement_type),
                selectinload(Instrument.equipment),
                selectinload(Instrument.unit),
            )
            .where(Instrument.id == instrument_id)
        )
        return self.session.scalars(stmt).unique().one_or_none()

    def require(self, instrument_id: int) -> Instrument:
        instrument = self.get(instrument_id)
        if instrument is None:
            raise ValueError(f"Средство измерений с идентификатором {instrument_id} не найдено.")
        return instrument

    def get_by_natural_key(self, index_code: str, serial_number: str) -> Instrument | None:
        """Экземпляр СИ по паре «индекс модели + заводской номер».

        Уникальность шага 1 — эта пара, а не голый заводской номер:
        разные модели могут нести одинаковый номер.
        """
        stmt = (
            select(Instrument)
            .join(InstrumentModel, Instrument.model_id == InstrumentModel.id)
            .options(
                selectinload(Instrument.model),
                selectinload(Instrument.unit),
                selectinload(Instrument.equipment),
            )
            .where(
                InstrumentModel.index_code == index_code,
                Instrument.serial_number == serial_number,
            )
        )
        return self.session.scalars(stmt).unique().one_or_none()

    def list_for_sync(self, unit_ids: Sequence[int] | None = None) -> list[Instrument]:
        """Паспорта для контейнера ``.msync``: модель, подразделение, образец, замена."""
        if unit_ids is not None and len(unit_ids) == 0:
            return []
        stmt = (
            select(Instrument)
            .options(
                selectinload(Instrument.model).selectinload(InstrumentModel.measurement_type),
                selectinload(Instrument.unit),
                selectinload(Instrument.equipment),
                selectinload(Instrument.replaced_by).selectinload(Instrument.model),
            )
            .order_by(Instrument.id)
        )
        if unit_ids is not None:
            stmt = stmt.where(Instrument.unit_id.in_(tuple(unit_ids)))
        return list(self.session.scalars(stmt).unique().all())

    def add(self, instrument: Instrument) -> Instrument:
        """Вставляет паспорт СИ."""
        self.session.add(instrument)
        self.session.flush()
        return instrument

    def list_filtered(
        self,
        *,
        unit_ids: Sequence[int] | None = None,
        measurement_type_id: int | None = None,
        equipment_ids: Sequence[int] | None = None,
        placement_types: Sequence[str] | None = None,
    ) -> list[Instrument]:
        """Паспорта СИ с моделью и видом измерений.

        Фильтры складываются по И. Пустой набор идентификаторов даёт пустой
        список и не порождает SQL ``IN ()``.
        """
        if unit_ids is not None and len(unit_ids) == 0:
            return []
        if equipment_ids is not None and len(equipment_ids) == 0:
            return []
        stmt = (
            select(Instrument)
            .options(
                selectinload(Instrument.model).selectinload(InstrumentModel.measurement_type),
                selectinload(Instrument.equipment),
                selectinload(Instrument.unit),
            )
            .order_by(Instrument.id)
        )
        if unit_ids is not None:
            stmt = stmt.where(Instrument.unit_id.in_(tuple(unit_ids)))
        if equipment_ids is not None:
            stmt = stmt.where(Instrument.equipment_id.in_(tuple(equipment_ids)))
        if placement_types is not None:
            stmt = stmt.where(Instrument.placement_type.in_(tuple(placement_types)))
        if measurement_type_id is not None:
            model_ids = select(InstrumentModel.id).where(
                InstrumentModel.measurement_type_id == measurement_type_id
            )
            stmt = stmt.where(Instrument.model_id.in_(model_ids))
        return list(self.session.scalars(stmt).unique().all())

    def list_for_mode_recalculation(self, equipment_id: int, placement_types: Sequence[str]) -> list[Instrument]:
        """Встроенные СИ образца, для которых пересчитывается МПИ при смене режима."""
        return self.list_filtered(equipment_ids=(equipment_id,), placement_types=placement_types)

    def list_combat_instruments(self, equipment_ids: Sequence[int]) -> list[Instrument]:
        """Бортовые СИ и комплекты КПА указанных образцов ВВСТ."""
        return self.list_filtered(equipment_ids=equipment_ids, placement_types=COMBAT_PLACEMENT_TYPES)

    def list_free_exchange_fund(self, on_date: date) -> list[Instrument]:
        """Свободные поверенные аналоги обменного фонда.

        Место — «Обменный фонд (Склад)», статус «Исправен», дата следующей
        поверки строго позже опорной, прибор никого не замещает и сам не
        заменён. Образец ВВСТ у складской позиции пуст.
        """
        other = aliased(Instrument)
        already_replaces_someone = exists(
            select(other.id).where(other.replaced_by_instrument_id == Instrument.id)
        )
        stmt = (
            select(Instrument)
            .options(selectinload(Instrument.model).selectinload(InstrumentModel.measurement_type))
            .where(
                Instrument.placement_type == EXCHANGE_FUND_PLACEMENT,
                Instrument.status == EXCHANGE_FUND_STATUS,
                Instrument.next_verification_date > on_date,
                Instrument.replaced_by_instrument_id.is_(None),
                Instrument.equipment_id.is_(None),
                ~already_replaces_someone,
            )
            .order_by(Instrument.id)
        )
        return list(self.session.scalars(stmt).unique().all())

    def equipment_ids_with_measurement_type(
        self,
        measurement_type_id: int,
        unit_ids: Sequence[int] | None = None,
    ) -> list[int]:
        """Образцы ВВСТ, на которых есть СИ заданного вида измерений."""
        if unit_ids is not None and len(unit_ids) == 0:
            return []
        stmt = (
            select(Instrument.equipment_id)
            .join(InstrumentModel, Instrument.model_id == InstrumentModel.id)
            .where(
                Instrument.equipment_id.is_not(None),
                InstrumentModel.measurement_type_id == measurement_type_id,
            )
            .distinct()
        )
        if unit_ids is not None:
            stmt = stmt.where(Instrument.unit_id.in_(tuple(unit_ids)))
        return [equipment_id for equipment_id in self.session.scalars(stmt).all() if equipment_id is not None]


class VerificationLogRepository:
    """Журнал поверок. Удаление записей слой не предоставляет."""

    def __init__(self, session: Session) -> None:
        self.session = session

    def add(self, entry: VerificationLog) -> VerificationLog:
        self.session.add(entry)
        self.session.flush()
        return entry

    def list_for_instrument(self, instrument_id: int) -> list[VerificationLog]:
        stmt = (
            select(VerificationLog)
            .where(VerificationLog.instrument_id == instrument_id)
            .order_by(VerificationLog.verification_date, VerificationLog.id)
        )
        return list(self.session.scalars(stmt).all())

    def list_for_instruments(self, instrument_ids: Sequence[int]) -> list[VerificationLog]:
        """Поверки указанных СИ вместе с учётной записью поверителя."""
        if len(instrument_ids) == 0:
            return []
        stmt = (
            select(VerificationLog)
            .options(joinedload(VerificationLog.performed_by), joinedload(VerificationLog.instrument).joinedload(Instrument.model))
            .where(VerificationLog.instrument_id.in_(tuple(instrument_ids)))
            .order_by(VerificationLog.id)
        )
        return list(self.session.scalars(stmt).unique().all())

    def find_natural(
        self,
        instrument_id: int,
        certificate_or_stamp_number: str,
        verification_date: date,
    ) -> VerificationLog | None:
        """Поверка по натуральному ключу. Повторный импорт находит ту же строку."""
        stmt = select(VerificationLog).where(
            VerificationLog.instrument_id == instrument_id,
            VerificationLog.certificate_or_stamp_number == certificate_or_stamp_number,
            VerificationLog.verification_date == verification_date,
        )
        return self.session.scalars(stmt).one_or_none()


class MaintenanceLogRepository:
    """Журнал ремонта, перемещения, смены режима и горячей замены."""

    def __init__(self, session: Session) -> None:
        self.session = session

    def add(self, entry: MaintenanceLog) -> MaintenanceLog:
        self.session.add(entry)
        self.session.flush()
        return entry

    def list_for_instrument(self, instrument_id: int) -> list[MaintenanceLog]:
        stmt = (
            select(MaintenanceLog)
            .where(MaintenanceLog.instrument_id == instrument_id)
            .order_by(MaintenanceLog.event_date, MaintenanceLog.id)
        )
        return list(self.session.scalars(stmt).all())

    def list_for_instruments(self, instrument_ids: Sequence[int]) -> list[MaintenanceLog]:
        """Ремонты и перемещения указанных СИ с натуральными ссылками."""
        if len(instrument_ids) == 0:
            return []
        stmt = (
            select(MaintenanceLog)
            .options(
                joinedload(MaintenanceLog.performed_by),
                joinedload(MaintenanceLog.instrument).joinedload(Instrument.model),
                joinedload(MaintenanceLog.from_unit),
                joinedload(MaintenanceLog.to_unit),
                joinedload(MaintenanceLog.from_equipment),
                joinedload(MaintenanceLog.to_equipment),
                joinedload(MaintenanceLog.replacement_instrument).joinedload(Instrument.model),
            )
            .where(MaintenanceLog.instrument_id.in_(tuple(instrument_ids)))
            .order_by(MaintenanceLog.id)
        )
        return list(self.session.scalars(stmt).unique().all())

    def find_natural(
        self,
        instrument_id: int,
        event_type: str,
        event_date: date,
        description: str,
    ) -> MaintenanceLog | None:
        """Событие по натуральному ключу обмена. В схеме нет UNIQUE, поиск делает сервис."""
        stmt = select(MaintenanceLog).where(
            MaintenanceLog.instrument_id == instrument_id,
            MaintenanceLog.event_type == event_type,
            MaintenanceLog.event_date == event_date,
            MaintenanceLog.description == description,
        )
        return self.session.scalars(stmt).one_or_none()


class AuditLogRepository:
    """Вставка хэш-цепочки. UPDATE и DELETE журнала репозиторий не выполняет."""

    def __init__(self, session: Session) -> None:
        self.session = session

    def latest_integrity_hash(self) -> str:
        """Хэш последней строки цепочки. Для пустого журнала — пустая строка."""
        stmt = select(AuditLog.integrity_hash).order_by(AuditLog.id.desc()).limit(1)
        value = self.session.scalars(stmt).first()
        return value or ""

    def add(self, entry: AuditLog) -> AuditLog:
        self.session.add(entry)
        self.session.flush()
        return entry

    def list_chain(self) -> list[AuditLog]:
        """Все записи журнала по возрастанию ``id`` — порядок хэш-цепочки."""
        stmt = select(AuditLog).order_by(AuditLog.id.asc())
        return list(self.session.scalars(stmt).all())
