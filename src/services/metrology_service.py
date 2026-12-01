"""Ядро метрологического учёта АИС «Метролог-ВС».

Светофор, боеготовность образца ВВСТ, динамический МПИ и горячая замена
считаются здесь. Формула срока — ГОСТ В и СТБ 8003:

    дата следующей поверки = дата последней поверки
        + round(базовый МПИ в месяцах × k режима) месяцев

Месяцы прибавляет только dateutil.relativedelta, поэтому 29 февраля
не сдвигается на сутки вручную. Для режима «Длительное хранение (НЗ)»
k — это storage_mpe_multiplier модели (если он не задан, 2.0).
Для «Эксплуатация» и «Боевое дежурство» k = 1.0. Второй раз коэффициент
режима не умножается.

Признак is_combat_ready в таблице military_equipment не хранится.
"""

from __future__ import annotations

import re
from datetime import date, datetime, timezone
from typing import Callable, Sequence

from dateutil.relativedelta import relativedelta
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from src.config import (
    BLUE_HORIZON_DAYS,
    COMBAT_PLACEMENT_TYPES,
    INSTRUMENT_STATUSES,
    MODE_RECALC_PLACEMENT_TYPES,
    OPERATION_MODE_COEFFICIENTS,
    PLACEMENT_TYPES,
    UNAVAILABLE_STATUSES,
    VERIFICATION_ORGANS,
    VERIFICATION_RESULTS,
    YELLOW_THRESHOLD_DAYS,
)
from src.dal.database import SessionLocal
from src.dal.models import Instrument, MaintenanceLog, MilitaryEquipment, User, VerificationLog
from src.dal.repositories import (
    EXCHANGE_FUND_PLACEMENT,
    EXCHANGE_FUND_STATUS,
    InstrumentModelRepository,
    InstrumentRepository,
    MaintenanceLogRepository,
    MeasurementTypeRepository,
    MilitaryEquipmentRepository,
    UnitRepository,
    UserRepository,
    VerificationLogRepository,
)
from src.services.security_service import (
    PERM_READ_INSTRUMENTS,
    PERM_WRITE_PASSPORT,
    SecurityService,
    log_audit_event,
)

MODE_OPERATION = "Эксплуатация"
MODE_DUTY = "Боевое дежурство"
MODE_STORAGE = "Длительное хранение (НЗ)"

STATUS_SERVICEABLE = "Исправен"
STATUS_DUTY = "На боевом дежурстве"
STATUS_STORAGE = "На длительном хранении"
STATUS_AWAITING = "Ожидает поверки"
STATUS_SENT = "Отправлен на поверку"
STATUS_REPAIR = "В ремонте"
STATUS_REJECTED = "Забракован"

RESULT_PASS = "Годен"
RESULT_FAIL = "Негоден (брак)"

EVENT_MODE = "Перевод режима ВВСТ"
EVENT_HOT_SWAP = "Горячая замена из ЗИП"
EVENT_WRITE_OFF = "Списание"

HOT_SWAP_TARGET_STATUSES = (STATUS_SENT, STATUS_REPAIR)
NEGATIVE_VERIFICATION_STATUSES = (STATUS_REPAIR, STATUS_REJECTED)
OPERATIONAL_STATUSES = frozenset(
    {STATUS_SERVICEABLE, STATUS_DUTY, STATUS_STORAGE, STATUS_AWAITING}
)
VERIFICATION_ROLES = frozenset({"CHIEF_METROLOGIST", "VERIFIER"})
HOT_SWAP_ROLES = frozenset({"CHIEF_METROLOGIST", "VERIFIER"})
MODE_CHANGE_ROLES = frozenset({"CHIEF_METROLOGIST"})
WRITE_OFF_ROLES = frozenset({"CHIEF_METROLOGIST"})
REPAIR_STATUS_ROLES = frozenset({"CHIEF_METROLOGIST", "VERIFIER"})
_OPERATION_PERMISSIONS = {
    "record_verification": "record_verification",
    "perform_hot_swap": "perform_hot_swap",
    "change_equipment_operation_mode": "change_operation_mode",
    "write_off_instrument": "write_off",
    "soft_delete_instrument": "delete_instrument",
    "change_instrument_status": "change_repair_status",
}

TRAFFIC_LIGHTS: dict[str, dict[str, str]] = {
    "GRAY_UNAVAILABLE": {
        "color": "#EAECEE",
        "label": "Не в строю (ремонт/поверка/брак)",
    },
    "RED": {
        "color": "#FADBD8",
        "label": "МПИ ИСТЁК (Эксплуатация запрещена!)",
    },
    "YELLOW": {
        "color": "#FCF3CF",
        "label": "Подготовка к поверке (< 30 сут.)",
    },
    "BLUE": {
        "color": "#D6EAF8",
        "label": "Плановая поверка в текущем квартале",
    },
    "GREEN": {
        "color": "#D5F5E3",
        "label": "СИ поверено и исправно",
    },
}

_SCIENTIFIC_ACCURACY = re.compile(
    r"([+-]?\d+(?:[.,]\d+)?)\s*[·*x×]\s*10\s*\^\s*([+-]?\d+)",
    re.IGNORECASE,
)
_FIRST_NUMBER = re.compile(r"[+-]?\d+(?:[.,]\d+)?")


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _as_date(value: date | datetime | None) -> date | None:
    """Приводит значение колонки Date к date. datetime проверяется раньше: он наследник date."""
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    raise ValueError("Ожидалась календарная дата.")


def _require_date(value: date | datetime | None, field_name: str) -> date:
    converted = _as_date(value)
    if converted is None:
        raise ValueError(f"Поле «{field_name}» не заполнено.")
    return converted


def _quarter_bounds(reference: date) -> tuple[date, date]:
    """Первый и последний день календарного квартала опорной даты."""
    start_month = ((reference.month - 1) // 3) * 3 + 1
    start = date(reference.year, start_month, 1)
    if start_month == 10:
        end = date(reference.year, 12, 31)
    else:
        end = date(reference.year, start_month + 3, 1) - relativedelta(days=1)
    return start, end


def _mode_coefficient(operation_mode: str, model_multiplier: float) -> float:
    """Один коэффициент k. На хранении — множитель модели, иначе 1.0."""
    if operation_mode not in OPERATION_MODE_COEFFICIENTS:
        raise ValueError(f"Неизвестный режим эксплуатации ВВСТ: {operation_mode}.")
    if operation_mode == MODE_STORAGE:
        coefficient = float(model_multiplier)
    else:
        coefficient = 1.0
    if coefficient <= 0:
        raise ValueError("Коэффициент межповерочного интервала должен быть положительным.")
    return coefficient


class MetrologyService:
    """Расчётные операции метрологической службы части.

    Сессия живёт один вызов. Если сессия передана снаружи, commit остаётся
    на вызывающем коде (кроме записи отказа в доступе: она фиксируется сразу,
    чтобы журнал пережил последующий PermissionError).
    """

    def __init__(self, session: Session | None = None) -> None:
        self._external_session = session

    def _call(self, operation: Callable[[Session], object], *, write: bool) -> object:
        if self._external_session is not None:
            return operation(self._external_session)
        session = SessionLocal()
        try:
            result = operation(session)
            if write:
                session.commit()
            return result
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()

    def _actor(self, session: Session, current_user: User) -> User:
        if current_user is None or getattr(current_user, "id", None) is None:
            raise PermissionError("Операция доступна только аутентифицированному пользователю.")
        actor = UserRepository(session).get_with_role(current_user.id)
        if actor is None:
            raise PermissionError("Учётная запись не найдена.")
        if not actor.is_active:
            raise PermissionError("Учётная запись заблокирована.")
        if actor.role is None:
            raise PermissionError("У учётной записи не назначена роль.")
        return actor

    def _require_role(self, session: Session, actor: User, allowed: frozenset[str], operation: str) -> None:
        """Пропускает вызов, только если локальный перечень ролей и матрица RBAC согласны.

        Расхождение трактуется как отказ: в журнал пишется ``ACCESS_DENIED``.
        """
        permission = _OPERATION_PERMISSIONS[operation]
        security = SecurityService(session)
        if actor.role.code in allowed and security.check_permission(actor, permission):
            return
        security.refuse(actor, permission, operation=operation)

    @staticmethod
    def parse_accuracy_modulus(accuracy_class: str) -> float | None:
        """Модуль первого числа класса точности.

        «0.1» и «±1.5%» дают 0.1 и 1.5. Запись вида «±5·10^-7» даёт 5·10⁻⁷.
        Меньший модуль — более высокий класс. Неразобранная строка — None,
        и такой паспорт годится в замену только при той же модели.
        """
        text = (accuracy_class or "").strip()
        if not text:
            return None
        scientific = _SCIENTIFIC_ACCURACY.search(text)
        if scientific is not None:
            base = float(scientific.group(1).replace(",", "."))
            exponent = int(scientific.group(2))
            return abs(base * (10.0 ** exponent))
        match = _FIRST_NUMBER.search(text)
        if match is None:
            return None
        return abs(float(match.group(0).replace(",", ".")))

    @staticmethod
    def evaluate_traffic_light(
        instrument: Instrument,
        reference_date: date | None = None,
    ) -> dict[str, object]:
        """Цвет светофора метролога по паспорту СИ.

        Порядок фиксирован: ремонт / отправка на поверку / брак, затем
        просрочка строго раньше опорной даты, затем 0..30 суток включительно,
        затем текущий календарный квартал или горизонт 90 суток, иначе норма.
        Статус «На длительном хранении» отдельным цветом не красится:
        такой прибор идёт по дате следующей поверки. Пустая дата — ошибка
        данных, а не зелёный цвет.
        """
        reference = _require_date(reference_date or date.today(), "опорная дата")
        status = instrument.status
        if status in UNAVAILABLE_STATUSES:
            code = "GRAY_UNAVAILABLE"
            next_date = _as_date(instrument.next_verification_date)
        else:
            next_date = _require_date(instrument.next_verification_date, "дата следующей поверки")
            days = (next_date - reference).days
            if next_date < reference:
                code = "RED"
            elif 0 <= days <= YELLOW_THRESHOLD_DAYS:
                code = "YELLOW"
            else:
                quarter_start, quarter_end = _quarter_bounds(reference)
                in_quarter = quarter_start <= next_date <= quarter_end
                if in_quarter or days <= BLUE_HORIZON_DAYS:
                    code = "BLUE"
                else:
                    code = "GREEN"
        style = TRAFFIC_LIGHTS[code]
        days_remaining = None if next_date is None else (next_date - reference).days
        return {
            "code": code,
            "color": style["color"],
            "label": style["label"],
            "days_remaining": days_remaining,
        }

    @staticmethod
    def calculate_next_verification_date(
        last_date: date,
        base_mpe_months: int,
        operation_mode: str,
        model_multiplier: float = 2.0,
    ) -> date:
        """Дата следующей поверки по базовому МПИ и режиму образца ВВСТ.

        Пример високосного года (СТБ 8003, шаг месяцами, не сутками):
        2024-02-29 + 12 месяцев при k=1 даёт 2025-02-28;
        при длительном хранении и множителе 2.0 — 24 месяца и 2026-02-28.
        """
        verified_on = _require_date(last_date, "дата последней поверки")
        if base_mpe_months <= 0:
            raise ValueError("Базовый межповерочный интервал должен быть положительным (СТБ 8003).")
        coefficient = _mode_coefficient(operation_mode, model_multiplier)
        months = int(round(base_mpe_months * coefficient))
        if months <= 0:
            raise ValueError("Расчётный межповерочный интервал получился нулевым.")
        return verified_on + relativedelta(months=months)

    def evaluate_equipment_combat_readiness(
        self,
        equipment_id: int,
        reference_date: date | None = None,
        current_user: User | None = None,
    ) -> dict[str, object]:
        """Боеготовность образца по бортовым СИ и комплектам КПА.

        Прибор с заполненным replaced_by_instrument_id в блокирующий список
        не входит: замена уже стоит на образце. Просрочка и статусы
        «В ремонте», «Отправлен на поверку», «Забракован» без замены
        делают образец небоеготовым (ГОСТ В).
        """

        def _op(session: Session) -> dict[str, object]:
            equipment = MilitaryEquipmentRepository(session).require(equipment_id)
            if current_user is not None:
                actor = self._actor(session, current_user)
                SecurityService(session).require_permission(
                    actor,
                    "read_equipment",
                    equipment.unit_id,
                    operation="evaluate_equipment_combat_readiness",
                )
            instruments = InstrumentRepository(session).list_combat_instruments((equipment_id,))
            return self._readiness(equipment, instruments, reference_date or date.today())

        return self._call(_op, write=False)  # type: ignore[return-value]

    def _readiness(
        self,
        equipment: MilitaryEquipment,
        instruments: list[Instrument],
        reference: date,
    ) -> dict[str, object]:
        blocking: list[dict[str, object]] = []
        for instrument in instruments:
            if instrument.equipment_id != equipment.id:
                continue
            if instrument.placement_type not in COMBAT_PLACEMENT_TYPES:
                continue
            if instrument.replaced_by_instrument_id is not None:
                continue
            light = self.evaluate_traffic_light(instrument, reference)
            reason = _blocking_reason(instrument, str(light["code"]))
            if reason is None:
                continue
            blocking.append(
                {
                    "instrument_id": instrument.id,
                    "serial_number": instrument.serial_number,
                    "status": instrument.status,
                    "placement_type": instrument.placement_type,
                    "traffic_light": light["code"],
                    "reason": reason,
                }
            )
        ready = len(blocking) == 0
        return {
            "equipment_id": equipment.id,
            "name": equipment.name,
            "serial_or_chassis_number": equipment.serial_or_chassis_number,
            "is_combat_ready": ready,
            "readiness_label": (
                "Метрологически обеспечен / Боеготов"
                if ready
                else "Не боеготов: метрологическое обеспечение нарушено"
            ),
            "blocking_instruments": blocking,
        }

    def get_dashboard_summary(
        self,
        unit_id: int | None = None,
        measurement_type_id: int | None = None,
        reference_date: date | None = None,
        current_user: User | None = None,
    ) -> dict[str, object]:
        """Сводка светофора, K_ТГ, парка ВВСТ, видов измерений и каналов поверки.

        unit_id ограничивает подразделение и всех потомков. measurement_type_id
        ограничивает паспорта СИ и оставляет в парке только те образцы ВВСТ,
        на которых такой вид измерений есть. Боеготовность этих образцов
        считается по всем их бортовым СИ и КПА, а не по одному виду:
        скрытый просроченный прибор не должен делать образец боеготовым.
        K_ТГ = (GREEN + BLUE + YELLOW) / все СИ выборки. Серые и красные
        в числитель не входят. Канал поверки — орган модели, не факт журнала.
        """

        def _op(session: Session) -> dict[str, object]:
            scoped_unit_id = self._scope_dashboard_unit(session, unit_id, current_user)
            return self._dashboard(session, scoped_unit_id, measurement_type_id, reference_date or date.today())

        return self._call(_op, write=False)  # type: ignore[return-value]

    def _scope_dashboard_unit(
        self,
        session: Session,
        unit_id: int | None,
        current_user: User | None,
    ) -> int | None:
        """Ограничивает сводку поддеревом командира подразделения.

        Без ``current_user`` выборка остаётся прежней: так шаги 2 и 6
        читают всю часть. Чужое подразделение для роли UNIT_OFFICER
        фиксируется в журнале как ``ACCESS_DENIED``.
        """
        if current_user is None:
            return unit_id
        actor = self._actor(session, current_user)
        security = SecurityService(session)
        if actor.role.code != "UNIT_OFFICER":
            security.require_permission(actor, "read_dashboard", unit_id, operation="get_dashboard_summary")
            return unit_id
        if actor.unit_id is None or not security.check_permission(actor, "read_dashboard", actor.unit_id):
            security.refuse(actor, "read_dashboard", unit_id, operation="get_dashboard_summary")
        if actor.unit_id is None:
            raise PermissionError("У командира подразделения не указано подразделение.")
        subtree = set(UnitRepository(session).subtree_ids(int(actor.unit_id)))
        if unit_id is None:
            return actor.unit_id
        if unit_id not in subtree:
            security.refuse(actor, "read_dashboard", unit_id, operation="get_dashboard_summary")
        return unit_id

    def _dashboard(
        self,
        session: Session,
        unit_id: int | None,
        measurement_type_id: int | None,
        reference: date,
    ) -> dict[str, object]:
        unit_ids = None if unit_id is None else UnitRepository(session).subtree_ids(unit_id)
        if measurement_type_id is not None:
            MeasurementTypeRepository(session).require(measurement_type_id)
        instruments = InstrumentRepository(session).list_filtered(
            unit_ids=unit_ids,
            measurement_type_id=measurement_type_id,
        )
        colors = {code: 0 for code in TRAFFIC_LIGHTS}
        type_counts: dict[int, dict[str, object]] = {}
        organs = {name: 0 for name in VERIFICATION_ORGANS}
        for instrument in instruments:
            code = str(self.evaluate_traffic_light(instrument, reference)["code"])
            colors[code] = colors.get(code, 0) + 1
            measurement_type = instrument.model.measurement_type
            bucket = type_counts.get(measurement_type.id)
            if bucket is None:
                bucket = {
                    "id": measurement_type.id,
                    "code": measurement_type.code,
                    "name": measurement_type.name,
                    "count": 0,
                }
                type_counts[measurement_type.id] = bucket
            bucket["count"] = int(bucket["count"]) + 1
            organ = instrument.model.default_verification_organ
            organs[organ] = organs.get(organ, 0) + 1

        equipment = MilitaryEquipmentRepository(session).list_filtered(unit_ids)
        if measurement_type_id is not None:
            allowed = set(
                InstrumentRepository(session).equipment_ids_with_measurement_type(
                    measurement_type_id,
                    unit_ids,
                )
            )
            equipment = [item for item in equipment if item.id in allowed]
        combat = InstrumentRepository(session).list_combat_instruments([item.id for item in equipment])
        grouped: dict[int, list[Instrument]] = {}
        for instrument in combat:
            if instrument.equipment_id is None:
                continue
            grouped.setdefault(instrument.equipment_id, []).append(instrument)
        ready = 0
        for item in equipment:
            if self._readiness(item, grouped.get(item.id, []), reference)["is_combat_ready"]:
                ready += 1

        total = len(instruments)
        numerator = colors["GREEN"] + colors["BLUE"] + colors["YELLOW"]
        return {
            "reference_date": reference.isoformat(),
            "unit_id": unit_id,
            "measurement_type_id": measurement_type_id,
            "total_instruments": total,
            "RED": colors["RED"],
            "YELLOW": colors["YELLOW"],
            "BLUE": colors["BLUE"],
            "GREEN": colors["GREEN"],
            "GRAY_UNAVAILABLE": colors["GRAY_UNAVAILABLE"],
            "k_tg_numerator": numerator,
            "k_tg_denominator": total,
            "k_tg": (numerator / total) if total else 0.0,
            "equipment_total": len(equipment),
            "equipment_combat_ready": ready,
            "equipment_not_combat_ready": len(equipment) - ready,
            "by_measurement_type": sorted(type_counts.values(), key=lambda item: str(item["code"])),
            "by_verification_organ": organs,
        }

    def change_equipment_operation_mode(
        self,
        equipment_id: int,
        new_mode: str,
        current_user: User,
        reason: str = "",
        reference_date: date | None = None,
    ) -> dict[str, object]:
        """Переводит образец ВВСТ в другой режим и пересчитывает МПИ встроенных СИ.

        Пересчёт касается мест «Бортовое СИ», «Комплект КПА» и «ЗИП-О».
        Новая дата всегда считается от даты последней поверки с новым k,
        а не от остатка суток на день перевода: так же устроен контрольный
        пример 29 февраля. ЗИП-Г, обменный фонд и лаборатория от режима
        образца не зависят. Событие пишется в maintenance_logs и audit_logs
        одной транзакцией. Режим меняет только начальник метрологической службы.
        """

        def _op(session: Session) -> dict[str, object]:
            actor = self._actor(session, current_user)
            self._require_role(session, actor, MODE_CHANGE_ROLES, "change_equipment_operation_mode")
            today = reference_date or date.today()
            equipment = MilitaryEquipmentRepository(session).require(equipment_id)
            if new_mode not in OPERATION_MODE_COEFFICIENTS:
                raise ValueError(f"Неизвестный режим эксплуатации ВВСТ: {new_mode}.")
            old_mode = equipment.operation_mode
            if new_mode == old_mode:
                raise ValueError("Образец ВВСТ уже находится в выбранном режиме эксплуатации.")
            basis = (reason or "").strip()
            instruments = InstrumentRepository(session).list_for_mode_recalculation(
                equipment.id,
                MODE_RECALC_PLACEMENT_TYPES,
            )
            changes: list[dict[str, object]] = []
            maintenance = MaintenanceLogRepository(session)
            for instrument in instruments:
                old_next = _require_date(instrument.next_verification_date, "дата следующей поверки")
                last_date = _require_date(instrument.last_verification_date, "дата последней поверки")
                multiplier = float(instrument.model.storage_mpe_multiplier)
                new_next = self.calculate_next_verification_date(
                    last_date,
                    instrument.model.base_mpe_months,
                    new_mode,
                    multiplier,
                )
                old_status = instrument.status
                new_status = _status_after_mode_change(old_mode, new_mode, old_status, new_next, today)
                coefficient = _mode_coefficient(new_mode, multiplier)
                months = int(round(instrument.model.base_mpe_months * coefficient))
                instrument.next_verification_date = new_next
                instrument.status = new_status
                instrument.updated_at = _utc_now()
                description = _mode_change_description(
                    equipment,
                    instrument,
                    old_mode,
                    new_mode,
                    old_next,
                    new_next,
                    old_status,
                    new_status,
                    coefficient,
                    months,
                    last_date,
                    basis,
                )
                log = maintenance.add(
                    MaintenanceLog(
                        instrument_id=instrument.id,
                        event_type=EVENT_MODE,
                        event_date=today,
                        from_unit_id=instrument.unit_id,
                        to_unit_id=instrument.unit_id,
                        from_equipment_id=equipment.id,
                        to_equipment_id=equipment.id,
                        description=description,
                        performed_by_user_id=actor.id,
                    )
                )
                changes.append(
                    {
                        "instrument_id": instrument.id,
                        "serial_number": instrument.serial_number,
                        "placement_type": instrument.placement_type,
                        "old_status": old_status,
                        "new_status": new_status,
                        "old_next_verification_date": old_next.isoformat(),
                        "new_next_verification_date": new_next.isoformat(),
                        "coefficient": coefficient,
                        "months": months,
                        "maintenance_log_id": log.id,
                    }
                )
            old_changed_at = equipment.mode_changed_at
            equipment.operation_mode = new_mode
            equipment.mode_changed_at = today
            log_audit_event(
                session,
                actor,
                "MODE_CHANGE",
                "military_equipment",
                str(equipment.id),
                {
                    "operation_mode": old_mode,
                    "mode_changed_at": old_changed_at,
                },
                {
                    "operation_mode": new_mode,
                    "mode_changed_at": today,
                    "reason": basis,
                    "instruments": changes,
                },
            )
            session.flush()
            return {
                "equipment_id": equipment.id,
                "name": equipment.name,
                "serial_or_chassis_number": equipment.serial_or_chassis_number,
                "old_mode": old_mode,
                "new_mode": new_mode,
                "mode_changed_at": today.isoformat(),
                "instruments": changes,
            }

        return self._call(_op, write=True)  # type: ignore[return-value]

    def record_verification(
        self,
        instrument_id: int,
        verification_date: date,
        result: str,
        certificate_number: str,
        verification_organ: str,
        current_user: User,
        notes: str = "",
        negative_status: str = STATUS_REPAIR,
        next_verification_date: date | None = None,
        reference_date: date | None = None,
    ) -> Instrument:
        """Регистрирует поверку и обновляет карточку СИ (СТБ 8003).

        Дата проведения не может быть в будущем и не может быть раньше
        предыдущей поверки этого экземпляра. Дату следующей поверки метод
        снаружи не назначает: при результате «Годен» она считается формулой
        МПИ с учётом текущего режима образца ВВСТ. Переданное значение
        допускается только как контроль — раньше или вровень с датой
        проведения оно отклоняется, а расхождение с формулой тоже
        отклоняется. При «Негоден (брак)» next_verification_date карточки
        не затирается, статус становится «В ремонте» либо «Забракован».
        Поверку проводят начальник МС и поверитель.
        """

        def _op(session: Session) -> Instrument:
            actor = self._actor(session, current_user)
            self._require_role(session, actor, VERIFICATION_ROLES, "record_verification")
            today = reference_date or date.today()
            performed_on = _require_date(verification_date, "дата поверки")
            if performed_on > today:
                raise ValueError("Дата поверки не может быть в будущем.")
            if result not in VERIFICATION_RESULTS:
                raise ValueError(f"Недопустимый результат поверки: {result}.")
            if verification_organ not in VERIFICATION_ORGANS:
                raise ValueError(f"Недопустимый орган поверки: {verification_organ}.")
            certificate = (certificate_number or "").strip()
            if not certificate:
                raise ValueError("Номер свидетельства или поверительного клейма обязателен.")
            supplied_next = None if next_verification_date is None else _require_date(
                next_verification_date,
                "дата следующей поверки",
            )
            if supplied_next is not None and supplied_next <= performed_on:
                raise ValueError(
                    "Дата следующей поверки должна быть позже даты проведения поверки."
                )
            instrument = InstrumentRepository(session).require(instrument_id)
            previous = _require_date(instrument.last_verification_date, "дата предыдущей поверки")
            if performed_on < previous:
                raise ValueError("Дата поверки раньше предыдущей поверки этого средства измерений.")
            preserved_next = _require_date(instrument.next_verification_date, "дата следующей поверки")
            if result == RESULT_FAIL:
                if negative_status not in NEGATIVE_VERIFICATION_STATUSES:
                    raise ValueError(
                        "Для отрицательной поверки статус — «В ремонте» или «Забракован»."
                    )
                scheduled = preserved_next
                new_status = negative_status
            else:
                mode = (
                    instrument.equipment.operation_mode
                    if instrument.equipment is not None
                    else MODE_OPERATION
                )
                scheduled = self.calculate_next_verification_date(
                    performed_on,
                    instrument.model.base_mpe_months,
                    mode,
                    float(instrument.model.storage_mpe_multiplier),
                )
                if scheduled <= performed_on:
                    raise ValueError(
                        "Дата следующей поверки должна быть позже даты проведения поверки."
                    )
                if supplied_next is not None and supplied_next != scheduled:
                    raise ValueError(
                        "Дата следующей поверки рассчитывается по базовому МПИ и режиму ВВСТ "
                        f"и равна {scheduled.isoformat()}."
                    )
                new_status = _status_after_positive_verification(mode if instrument.equipment is not None else None)
            old_state = {
                "status": instrument.status,
                "last_verification_date": previous,
                "next_verification_date": preserved_next,
            }
            instrument.last_verification_date = performed_on
            instrument.status = new_status
            instrument.updated_at = _utc_now()
            if result == RESULT_PASS:
                instrument.next_verification_date = scheduled
            try:
                log = VerificationLogRepository(session).add(
                    VerificationLog(
                        instrument_id=instrument.id,
                        verification_date=performed_on,
                        next_verification_date=scheduled if result == RESULT_PASS else preserved_next,
                        result=result,
                        certificate_or_stamp_number=certificate,
                        verification_organ=verification_organ,
                        performed_by_user_id=actor.id,
                        notes=(notes or "").strip(),
                        created_at=_utc_now(),
                    )
                )
            except IntegrityError as exc:
                session.rollback()
                raise ValueError(
                    "Поверка с таким номером свидетельства и датой для этого СИ уже зарегистрирована."
                ) from exc
            log_audit_event(
                session,
                actor,
                "UPDATE",
                "instruments",
                str(instrument.id),
                old_state,
                {
                    "status": instrument.status,
                    "last_verification_date": instrument.last_verification_date,
                    "next_verification_date": instrument.next_verification_date,
                    "result": result,
                    "certificate_or_stamp_number": certificate,
                    "verification_organ": verification_organ,
                    "verification_log_id": log.id,
                },
            )
            session.flush()
            return instrument

        return self._call(_op, write=True)  # type: ignore[return-value]

    def find_zip_replacements(
        self,
        instrument_id: int,
        reference_date: date | None = None,
    ) -> list[Instrument]:
        """Свободные поверенные аналоги обменного фонда / склада ЗИП.

        Подходит та же модель. Иначе — тот же вид измерений и класс точности
        не хуже: из строки берётся первое число, меньший модуль лучше.
        Неразобранный класс заменяет только ту же модель. Срок МПИ кандидата
        ещё не истёк (дата следующей поверки строго позже опорной).
        """

        def _op(session: Session) -> list[Instrument]:
            return self._find_replacements(session, instrument_id, reference_date or date.today())

        return self._call(_op, write=False)  # type: ignore[return-value]

    def find_replacement_candidates(
        self,
        instrument_id: int,
        reference_date: date | None = None,
    ) -> list[Instrument]:
        """То же, что find_zip_replacements: кандидаты горячей замены."""
        return self.find_zip_replacements(instrument_id, reference_date)

    def _find_replacements(self, session: Session, instrument_id: int, on_date: date) -> list[Instrument]:
        faulty = InstrumentRepository(session).require(instrument_id)
        pool = InstrumentRepository(session).list_free_exchange_fund(on_date)
        suitable = [
            candidate
            for candidate in pool
            if candidate.id != faulty.id and _replacement_fits(faulty, candidate)
        ]
        suitable.sort(key=lambda candidate: _replacement_sort_key(faulty, candidate))
        return suitable

    def perform_hot_swap(
        self,
        faulty_instrument_id: int,
        replacement_instrument_id: int,
        target_status: str,
        reason: str,
        current_user: User,
        reference_date: date | None = None,
    ) -> dict[str, object]:
        """Атомарно меняет неисправное СИ на аналог из обменного фонда.

        Снятие с применения — это статус «Отправлен на поверку» или
        «В ремонте» и ссылка replaced_by_instrument_id. equipment_id
        снятого СИ не обнуляется: иначе просроченный бортовой прибор
        перестал бы влиять на боеготовность, если замена не встала.
        Аналог получает подразделение, образец ВВСТ и место установки
        снятого. Оба события пишутся в maintenance_logs, операция — в audit_logs.
        """

        def _op(session: Session) -> dict[str, object]:
            actor = self._actor(session, current_user)
            self._require_role(session, actor, HOT_SWAP_ROLES, "perform_hot_swap")
            if target_status not in HOT_SWAP_TARGET_STATUSES:
                raise ValueError(
                    "При горячей замене снимаемое СИ переводится в статус "
                    "«Отправлен на поверку» или «В ремонте»."
                )
            if faulty_instrument_id == replacement_instrument_id:
                raise ValueError("Нельзя заменить средство измерений им же самим.")
            today = reference_date or date.today()
            faulty = InstrumentRepository(session).require(faulty_instrument_id)
            if faulty.equipment_id is None or faulty.equipment is None:
                raise ValueError("Горячая замена выполняется для СИ, закреплённого за образцом ВВСТ.")
            if faulty.replaced_by_instrument_id is not None:
                raise ValueError("Для этого СИ замена из обменного фонда уже проведена.")
            candidates = self._find_replacements(session, faulty.id, today)
            replacement = next((item for item in candidates if item.id == replacement_instrument_id), None)
            if replacement is None:
                raise ValueError(
                    "Выбранное СИ не является свободным поверенным аналогом обменного фонда с неистёкшим МПИ."
                )
            equipment = faulty.equipment
            previous_unit_id = replacement.unit_id
            previous_placement = replacement.placement_type
            old_faulty_status = faulty.status
            basis = (reason or "").strip() or (
                "Восстановление метрологической боеготовности образца ВВСТ из обменного фонда."
            )
            faulty.status = target_status
            faulty.replaced_by_instrument_id = replacement.id
            faulty.updated_at = _utc_now()
            replacement.unit_id = equipment.unit_id
            replacement.equipment_id = equipment.id
            replacement.placement_type = faulty.placement_type
            replacement.updated_at = _utc_now()
            session.flush()
            removed = (
                f"СИ зав. № {faulty.serial_number} снято с применения на образце "
                f"«{equipment.name}» (шасси {equipment.serial_or_chassis_number}) "
                f"и переведено в статус «{target_status}». Взамен установлено СИ "
                f"зав. № {replacement.serial_number} из обменного фонда. "
                f"Паспорт снятого СИ остаётся привязан к образцу "
                f"(replaced_by_instrument_id), чтобы отсутствие замены не скрывало "
                f"потерю боеготовности. Основание: {basis}"
            )
            installed = (
                f"СИ зав. № {replacement.serial_number} передано из обменного фонда "
                f"(место «{previous_placement}») на образец «{equipment.name}» "
                f"(шасси {equipment.serial_or_chassis_number}) вместо СИ "
                f"зав. № {faulty.serial_number}. Место установки: «{replacement.placement_type}». "
                f"Основание: {basis}"
            )
            maintenance = MaintenanceLogRepository(session)
            faulty_log = maintenance.add(
                MaintenanceLog(
                    instrument_id=faulty.id,
                    event_type=EVENT_HOT_SWAP,
                    event_date=today,
                    from_unit_id=faulty.unit_id,
                    to_unit_id=equipment.unit_id,
                    from_equipment_id=equipment.id,
                    to_equipment_id=equipment.id,
                    replacement_instrument_id=replacement.id,
                    description=removed,
                    performed_by_user_id=actor.id,
                )
            )
            replacement_log = maintenance.add(
                MaintenanceLog(
                    instrument_id=replacement.id,
                    event_type=EVENT_HOT_SWAP,
                    event_date=today,
                    from_unit_id=previous_unit_id,
                    to_unit_id=equipment.unit_id,
                    from_equipment_id=None,
                    to_equipment_id=equipment.id,
                    replacement_instrument_id=faulty.id,
                    description=installed,
                    performed_by_user_id=actor.id,
                )
            )
            log_audit_event(
                session,
                actor,
                "HOT_SWAP",
                "instruments",
                str(faulty.id),
                {
                    "faulty_instrument_id": faulty.id,
                    "faulty_serial_number": faulty.serial_number,
                    "status": old_faulty_status,
                    "equipment_id": equipment.id,
                },
                {
                    "replacement_instrument_id": replacement.id,
                    "replacement_serial_number": replacement.serial_number,
                    "equipment_id": equipment.id,
                    "placement_type": replacement.placement_type,
                    "unit_id": replacement.unit_id,
                    "maintenance_log_ids": [faulty_log.id, replacement_log.id],
                },
            )
            session.flush()
            readiness = self._readiness(
                equipment,
                InstrumentRepository(session).list_combat_instruments((equipment.id,)),
                today,
            )
            return {
                "faulty_instrument_id": faulty.id,
                "faulty_serial_number": faulty.serial_number,
                "faulty_equipment_id": faulty.equipment_id,
                "faulty_status": faulty.status,
                "replaced_by_instrument_id": faulty.replaced_by_instrument_id,
                "replacement_instrument_id": replacement.id,
                "replacement_serial_number": replacement.serial_number,
                "replacement_equipment_id": replacement.equipment_id,
                "replacement_unit_id": replacement.unit_id,
                "replacement_placement_type": replacement.placement_type,
                "equipment_id": equipment.id,
                "serial_or_chassis_number": equipment.serial_or_chassis_number,
                "maintenance_log_ids": [faulty_log.id, replacement_log.id],
                "is_combat_ready": readiness["is_combat_ready"],
                "blocking_instruments": readiness["blocking_instruments"],
            }

        return self._call(_op, write=True)  # type: ignore[return-value]

    def change_instrument_status(
        self,
        instrument_id: int,
        new_status: str,
        current_user: User,
        reason: str = "",
        reference_date: date | None = None,
    ) -> Instrument:
        """Переводит СИ в статус «В ремонте» или «Исправен» вне журнала поверки.

        Право есть у начальника МС и поверителя. Событие пишется в
        ``maintenance_logs`` («Отправка в ремонт» или «Возврат из ремонта»)
        и в ``audit_logs``. Командир подразделения получает отказ.
        """
        allowed = {
            STATUS_REPAIR: "Отправка в ремонт",
            STATUS_SERVICEABLE: "Возврат из ремонта",
        }

        def _op(session: Session) -> Instrument:
            actor = self._actor(session, current_user)
            self._require_role(session, actor, REPAIR_STATUS_ROLES, "change_instrument_status")
            if new_status not in allowed:
                raise ValueError("Вне поверки статус меняется только на «В ремонте» или «Исправен».")
            instrument = InstrumentRepository(session).require(instrument_id)
            if instrument.status == new_status:
                raise ValueError("Средство измерений уже находится в выбранном статусе.")
            today = reference_date or date.today()
            basis = (reason or "").strip() or "Изменение технического состояния по данным метрологической службы."
            old_status = instrument.status
            instrument.status = new_status
            instrument.updated_at = _utc_now()
            log = MaintenanceLogRepository(session).add(
                MaintenanceLog(
                    instrument_id=instrument.id,
                    event_type=allowed[new_status],
                    event_date=today,
                    from_unit_id=instrument.unit_id,
                    to_unit_id=instrument.unit_id,
                    from_equipment_id=instrument.equipment_id,
                    to_equipment_id=instrument.equipment_id,
                    description=(
                        f"СИ зав. № {instrument.serial_number}: статус «{old_status}» заменён на "
                        f"«{new_status}». Основание: {basis}"
                    ),
                    performed_by_user_id=actor.id,
                )
            )
            log_audit_event(
                session,
                actor,
                "UPDATE",
                "instruments",
                str(instrument.id),
                {"status": old_status},
                {"status": new_status, "maintenance_log_id": log.id, "reason": basis},
            )
            session.flush()
            return instrument

        return self._call(_op, write=True)  # type: ignore[return-value]

    def write_off_instrument(
        self,
        instrument_id: int,
        current_user: User,
        reason: str = "",
        reference_date: date | None = None,
    ) -> Instrument:
        """Мягкое списание: статус «Забракован» и событие «Списание», без DELETE."""
        return self._retire(
            instrument_id,
            current_user,
            reason,
            audit_action="UPDATE",
            operation="write_off_instrument",
            reference_date=reference_date,
        )

    def soft_delete_instrument(
        self,
        instrument_id: int,
        current_user: User,
        reason: str = "",
        reference_date: date | None = None,
    ) -> Instrument:
        """Мягкое удаление паспорта: статус «Забракован», аудит DELETE, история сохраняется."""
        return self._retire(
            instrument_id,
            current_user,
            reason,
            audit_action="DELETE",
            operation="soft_delete_instrument",
            reference_date=reference_date,
        )

    def _retire(
        self,
        instrument_id: int,
        current_user: User,
        reason: str,
        *,
        audit_action: str,
        operation: str,
        reference_date: date | None,
    ) -> Instrument:
        def _op(session: Session) -> Instrument:
            actor = self._actor(session, current_user)
            self._require_role(session, actor, WRITE_OFF_ROLES, operation)
            today = reference_date or date.today()
            instrument = InstrumentRepository(session).require(instrument_id)
            if instrument.status == STATUS_REJECTED:
                raise ValueError("Паспорт уже выведен из эксплуатации (статус «Забракован»).")
            basis = (reason or "").strip() or "Списание по решению метрологической службы части."
            old_status = instrument.status
            instrument.status = STATUS_REJECTED
            instrument.updated_at = _utc_now()
            log = MaintenanceLogRepository(session).add(
                MaintenanceLog(
                    instrument_id=instrument.id,
                    event_type=EVENT_WRITE_OFF,
                    event_date=today,
                    from_unit_id=instrument.unit_id,
                    to_unit_id=instrument.unit_id,
                    from_equipment_id=instrument.equipment_id,
                    to_equipment_id=instrument.equipment_id,
                    description=(
                        f"СИ зав. № {instrument.serial_number} переведено в статус «Забракован» "
                        f"без удаления истории поверки и ремонта. Основание: {basis}"
                    ),
                    performed_by_user_id=actor.id,
                )
            )
            log_audit_event(
                session,
                actor,
                audit_action,
                "instruments",
                str(instrument.id),
                {"status": old_status},
                {"status": instrument.status, "maintenance_log_id": log.id, "reason": basis},
            )
            session.flush()
            return instrument

        return self._call(_op, write=True)  # type: ignore[return-value]

    def list_registry_catalog(self, current_user: User) -> dict[str, object]:
        """Справочники и образцы ВВСТ для иерархического реестра (с учётом RBAC)."""

        def _op(session: Session) -> dict[str, object]:
            actor = self._actor(session, current_user)
            security = SecurityService(session)
            visible = security.visible_unit_ids(actor)
            units = UnitRepository(session).list_all()
            if visible is not None:
                allowed_units = set(visible)
                units = [item for item in units if item.id in allowed_units]
            equipment = MilitaryEquipmentRepository(session).list_filtered(visible)
            reference = date.today()
            readiness: dict[int, dict[str, object]] = {}
            for item in equipment:
                combat = InstrumentRepository(session).list_combat_instruments((item.id,))
                readiness[item.id] = self._readiness(item, combat, reference)
            models = InstrumentModelRepository(session).list_all()
            measurement_types = MeasurementTypeRepository(session).list_all()
            return {
                "units": units,
                "equipment": equipment,
                "equipment_readiness": readiness,
                "models": models,
                "measurement_types": measurement_types,
                "visible_unit_ids": visible,
            }

        return self._call(_op, write=False)  # type: ignore[return-value]

    def list_instruments(
        self,
        current_user: User,
        *,
        unit_ids: Sequence[int] | None = None,
        equipment_id: int | None = None,
        placement_type: str | None = None,
        measurement_type_id: int | None = None,
        traffic_code: str | None = None,
        status: str | None = None,
        verification_organ: str | None = None,
        search_text: str | None = None,
        reference_date: date | None = None,
    ) -> list[Instrument]:
        """Паспорта СИ с фильтрами и проверкой видимости по подразделению."""

        def _op(session: Session) -> list[Instrument]:
            actor = self._actor(session, current_user)
            security = SecurityService(session)
            visible = security.visible_unit_ids(actor)
            scoped = unit_ids
            if visible is not None:
                allowed = set(visible)
                if scoped is None:
                    scoped = list(allowed)
                else:
                    scoped = [uid for uid in scoped if uid in allowed]
                    if not scoped:
                        return []
            equipment_ids = (equipment_id,) if equipment_id is not None else None
            placement_types = (placement_type,) if placement_type else None
            instruments = InstrumentRepository(session).list_filtered(
                unit_ids=scoped,
                equipment_ids=equipment_ids,
                placement_types=placement_types,
                measurement_type_id=measurement_type_id,
            )
            reference = reference_date or date.today()
            query = (search_text or "").strip().lower()
            filtered: list[Instrument] = []
            for instrument in instruments:
                if status and instrument.status != status:
                    continue
                if verification_organ and instrument.model.default_verification_organ != verification_organ:
                    continue
                code = str(self.evaluate_traffic_light(instrument, reference)["code"])
                if traffic_code and code != traffic_code:
                    continue
                if query:
                    haystack = " ".join(
                        [
                            instrument.serial_number,
                            instrument.inventory_number,
                            instrument.model.index_code,
                            instrument.model.name,
                        ]
                    ).lower()
                    if query not in haystack:
                        continue
                filtered.append(instrument)
            return filtered

        return self._call(_op, write=False)  # type: ignore[return-value]

    def get_instrument_detail(self, instrument_id: int, current_user: User) -> dict[str, object]:
        """Карточка СИ с историей поверок и обслуживания."""

        def _op(session: Session) -> dict[str, object]:
            actor = self._actor(session, current_user)
            instrument = InstrumentRepository(session).require(instrument_id)
            SecurityService(session).require_permission(
                actor,
                PERM_READ_INSTRUMENTS,
                instrument.unit_id,
                operation="get_instrument_detail",
            )
            verifications = VerificationLogRepository(session).list_for_instrument(instrument_id)
            maintenance = MaintenanceLogRepository(session).list_for_instrument(instrument_id)
            light = self.evaluate_traffic_light(instrument)
            return {
                "instrument": instrument,
                "verifications": verifications,
                "maintenance": maintenance,
                "traffic_light": light,
            }

        return self._call(_op, write=False)  # type: ignore[return-value]

    def create_instrument(
        self,
        model_id: int,
        unit_id: int,
        placement_type: str,
        serial_number: str,
        inventory_number: str,
        manufacture_year: int,
        value_category: int,
        last_verification_date: date,
        current_user: User,
        equipment_id: int | None = None,
        status: str = STATUS_SERVICEABLE,
        reference_date: date | None = None,
    ) -> Instrument:
        """Регистрирует новый экземпляр СИ. Доступно начальнику МС (ведение паспорта)."""

        def _op(session: Session) -> Instrument:
            actor = self._actor(session, current_user)
            SecurityService(session).require_permission(
                actor,
                PERM_WRITE_PASSPORT,
                unit_id,
                operation="create_instrument",
            )
            serial = (serial_number or "").strip()
            inventory = (inventory_number or "").strip()
            if not serial:
                raise ValueError("Заводской номер обязателен.")
            if not inventory:
                raise ValueError("Инвентарный номер обязателен.")
            if placement_type not in PLACEMENT_TYPES:
                raise ValueError(f"Недопустимое место установки: {placement_type}.")
            if status not in INSTRUMENT_STATUSES:
                raise ValueError(f"Недопустимый статус: {status}.")
            if value_category < 1 or value_category > 5:
                raise ValueError("Категория ценности должна быть от 1 до 5.")
            UnitRepository(session).require(unit_id)
            model = InstrumentModelRepository(session).list_by_ids((model_id,))
            if not model:
                raise ValueError(f"Тип СИ с идентификатором {model_id} не найден.")
            model_item = model[0]
            equipment = None
            if equipment_id is not None:
                equipment = MilitaryEquipmentRepository(session).require(equipment_id)
                if equipment.unit_id != unit_id:
                    raise ValueError("Подразделение СИ должно совпадать с подразделением образца ВВСТ.")
            performed_on = _require_date(last_verification_date, "дата последней поверки")
            today = reference_date or date.today()
            if performed_on > today:
                raise ValueError("Дата последней поверки не может быть в будущем.")
            mode = equipment.operation_mode if equipment is not None else MODE_OPERATION
            next_date = self.calculate_next_verification_date(
                performed_on,
                model_item.base_mpe_months,
                mode,
                float(model_item.storage_mpe_multiplier),
            )
            created = InstrumentRepository(session).add(
                Instrument(
                    model_id=model_item.id,
                    unit_id=unit_id,
                    equipment_id=equipment_id,
                    placement_type=placement_type,
                    serial_number=serial,
                    inventory_number=inventory,
                    manufacture_year=manufacture_year,
                    value_category=value_category,
                    status=status,
                    last_verification_date=performed_on,
                    next_verification_date=next_date,
                    updated_at=_utc_now(),
                )
            )
            log_audit_event(
                session,
                actor,
                "CREATE",
                "instruments",
                str(created.id),
                None,
                {
                    "serial_number": serial,
                    "model_index": model_item.index_code,
                    "unit_id": unit_id,
                    "equipment_id": equipment_id,
                    "placement_type": placement_type,
                },
            )
            session.flush()
            return created

        return self._call(_op, write=True)  # type: ignore[return-value]

    def update_instrument_passport(
        self,
        instrument_id: int,
        current_user: User,
        *,
        inventory_number: str | None = None,
        placement_type: str | None = None,
        notes_status: str | None = None,
    ) -> Instrument:
        """Частичное редактирование паспорта (инвентарный номер, место установки)."""

        def _op(session: Session) -> Instrument:
            actor = self._actor(session, current_user)
            instrument = InstrumentRepository(session).require(instrument_id)
            SecurityService(session).require_permission(
                actor,
                PERM_WRITE_PASSPORT,
                instrument.unit_id,
                operation="update_instrument_passport",
            )
            old: dict[str, object] = {
                "inventory_number": instrument.inventory_number,
                "placement_type": instrument.placement_type,
            }
            if inventory_number is not None:
                inventory = inventory_number.strip()
                if not inventory:
                    raise ValueError("Инвентарный номер не может быть пустым.")
                instrument.inventory_number = inventory
            if placement_type is not None:
                if placement_type not in PLACEMENT_TYPES:
                    raise ValueError(f"Недопустимое место установки: {placement_type}.")
                instrument.placement_type = placement_type
            if notes_status is not None and notes_status in INSTRUMENT_STATUSES:
                instrument.status = notes_status
            instrument.updated_at = _utc_now()
            log_audit_event(
                session,
                actor,
                "UPDATE",
                "instruments",
                str(instrument.id),
                old,
                {
                    "inventory_number": instrument.inventory_number,
                    "placement_type": instrument.placement_type,
                    "status": instrument.status,
                },
            )
            session.flush()
            return instrument

        return self._call(_op, write=True)  # type: ignore[return-value]


def _blocking_reason(instrument: Instrument, code: str) -> str | None:
    if code == "GRAY_UNAVAILABLE":
        return f"Не в строю: статус «{instrument.status}»"
    if code == "RED":
        return "МПИ истёк (эксплуатация запрещена)"
    return None


def _status_after_positive_verification(operation_mode: str | None) -> str:
    """Статус годного СИ по режиму образца. Склад и лаборатория — «Исправен»."""
    if operation_mode == MODE_STORAGE:
        return STATUS_STORAGE
    if operation_mode == MODE_DUTY:
        return STATUS_DUTY
    return STATUS_SERVICEABLE


def _status_after_mode_change(
    old_mode: str,
    new_mode: str,
    old_status: str,
    next_date: date,
    today: date,
) -> str:
    """Выравнивает статус исправного СИ под новый режим образца ВВСТ.

    Ремонт, брак и отправка на поверку статус не меняют: дата МПИ при этом
    уже пересчитана, чтобы после возврата интервал соответствовал режиму.
    Снятие с длительного хранения при next_verification_date <= сегодня
    ставит «Ожидает поверки» (внеочередная поверка по ГОСТ В).
    """
    if old_status not in OPERATIONAL_STATUSES:
        return old_status
    leaves_storage = old_mode == MODE_STORAGE and new_mode != MODE_STORAGE
    if leaves_storage and next_date <= today:
        return STATUS_AWAITING
    if new_mode == MODE_STORAGE:
        return STATUS_STORAGE
    if next_date <= today:
        return old_status
    if new_mode == MODE_DUTY:
        return STATUS_DUTY
    return STATUS_SERVICEABLE


def _mode_change_description(
    equipment: MilitaryEquipment,
    instrument: Instrument,
    old_mode: str,
    new_mode: str,
    old_next: date,
    new_next: date,
    old_status: str,
    new_status: str,
    coefficient: float,
    months: int,
    last_date: date,
    basis: str,
) -> str:
    coefficient_text = str(int(coefficient)) if float(coefficient).is_integer() else f"{coefficient:.2f}"
    text = (
        f"Образец ВВСТ «{equipment.name}» (шасси {equipment.serial_or_chassis_number}) "
        f"переведён из режима «{old_mode}» в режим «{new_mode}». "
        f"СИ зав. № {instrument.serial_number}: дата следующей поверки пересчитана "
        f"с {old_next.isoformat()} на {new_next.isoformat()} "
        f"(k={coefficient_text}, {months} мес. от даты последней поверки {last_date.isoformat()}) "
        f"по ГОСТ В / СТБ 8003. Статус: «{old_status}» → «{new_status}»."
    )
    if basis:
        text = f"{text} Основание: {basis}"
    return text


def _replacement_fits(faulty: Instrument, candidate: Instrument) -> bool:
    if candidate.placement_type != EXCHANGE_FUND_PLACEMENT or candidate.status != EXCHANGE_FUND_STATUS:
        return False
    if candidate.model_id == faulty.model_id:
        return True
    if candidate.model.measurement_type_id != faulty.model.measurement_type_id:
        return False
    faulty_accuracy = MetrologyService.parse_accuracy_modulus(faulty.model.accuracy_class)
    candidate_accuracy = MetrologyService.parse_accuracy_modulus(candidate.model.accuracy_class)
    if faulty_accuracy is None or candidate_accuracy is None:
        return False
    return candidate_accuracy <= faulty_accuracy


def _replacement_sort_key(faulty: Instrument, candidate: Instrument) -> tuple[object, ...]:
    same_model = 0 if candidate.model_id == faulty.model_id else 1
    modulus = MetrologyService.parse_accuracy_modulus(candidate.model.accuracy_class)
    modulus_key = modulus if modulus is not None else 10**9
    return (same_model, modulus_key, -candidate.next_verification_date.toordinal(), candidate.serial_number)
