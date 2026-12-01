"""Идемпотентное наполнение демонстрационной базы АИС «Метролог-ВС».

Состав соответствует канону IMPLEMENTATION_PLAN.md: 4 роли, 6 подразделений,
10 образцов ВВСТ, 12 моделей СИ, 45 экземпляров и история поверок.
Пароли хэшируются PBKDF2-HMAC-SHA256 с маркировкой СТБ 34.101.31.
Запуск: ``python scripts/seed.py`` или ``python -m scripts.seed``.
"""

from __future__ import annotations

import json
import sys
from collections import Counter
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from dateutil.relativedelta import relativedelta
from sqlalchemy import or_
from sqlalchemy.exc import DatabaseError, IntegrityError, OperationalError

from src.config import (
    COMBAT_PLACEMENT_TYPES,
    DEMO_PASSWORD,
    HASH_ALGORITHM_LABEL,
    OPERATION_MODE_COEFFICIENTS,
    UNAVAILABLE_STATUSES,
)
from src.dal.database import SessionLocal, engine, reset_db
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
from src.services.security_service import build_audit_integrity_hash, hash_password, verify_password

BLOCKING_CHASSIS = frozenset({"77310", "33012"})
EXPECTED_GROUPS = {
    "red": 6,
    "yellow": 8,
    "blue": 10,
    "green": 12,
    "storage": 4,
    "zip": 3,
    "lab": 2,
}

ROLES: tuple[tuple[str, str, str], ...] = (
    (
        "CHIEF_METROLOGIST",
        "Начальник метрологической службы части",
        "Полный метрологический доступ по всем подразделениям воинской части.",
    ),
    (
        "VERIFIER",
        "Инженер-метролог лаборатории",
        "Поверка СИ, горячая замена из обменного фонда и формирование заявок.",
    ),
    (
        "UNIT_OFFICER",
        "Ответственный за метрологическое обеспечение подразделения",
        "Чтение СИ и ВВСТ своего подразделения и дочерних узлов.",
    ),
    (
        "SECURITY_ADMIN",
        "Администратор информационной безопасности",
        "Учётные записи, журнал аудита и резервное копирование.",
    ),
)

UNITS: tuple[tuple[str, str, str | None], ...] = (
    ("VU-54321-HQ", "Управление в/ч 54321", None),
    ("VU-54321-ZRD-1", "1-й зенитный ракетный дивизион", "VU-54321-HQ"),
    ("VU-54321-RTB-2", "2-й радиотехнический батальон", "VU-54321-HQ"),
    ("VU-54321-SIGNAL", "Рота связи", "VU-54321-HQ"),
    ("VU-54321-ZIP", "Склад ЗИП", "VU-54321-HQ"),
    ("VU-54321-LAB", "Метрологическая лаборатория части", "VU-54321-HQ"),
)

USERS: tuple[tuple[str, str, str, str, str | None], ...] = (
    ("admin_ms", "Ковалёв А.В.", "майор", "CHIEF_METROLOGIST", "VU-54321-HQ"),
    ("verifier_lab", "Петров И.С.", "ст. лейтенант", "VERIFIER", "VU-54321-LAB"),
    ("commander_1div", "Сидоров Д.Н.", "капитан", "UNIT_OFFICER", "VU-54321-ZRD-1"),
    ("sec_officer", "Морозов В.К.", "капитан", "SECURITY_ADMIN", None),
)

EQUIPMENT: tuple[tuple[str, str, str, str, str, str], ...] = (
    (
        "КШМ Р-142НМР",
        "Р-142НМР",
        "48102",
        "Эксплуатация",
        "VU-54321-SIGNAL",
        "Командно-штабная машина роты связи, текущая эксплуатация.",
    ),
    (
        "Радиостанция средней мощности Р-168-100КАЕ",
        "Р-168-100КАЕ",
        "19204",
        "Эксплуатация",
        "VU-54321-SIGNAL",
        "Радиостанция средней мощности, текущая эксплуатация.",
    ),
    (
        "РЛС кругового обзора П-18БМ",
        "П-18БМ",
        "77310",
        "Эксплуатация",
        "VU-54321-RTB-2",
        "Демонстрационный небоеготовый образец: просрочены бортовые СИ и КПА.",
    ),
    (
        "Станция разведки и целеуказания 9С18М1",
        "9С18М1",
        "55109",
        "Эксплуатация",
        "VU-54321-ZRD-1",
        "Станция разведки и целеуказания, текущая эксплуатация.",
    ),
    (
        "Самоходная огневая установка 9А310М1",
        "9А310М1",
        "33012",
        "Боевое дежурство",
        "VU-54321-ZRD-1",
        "Демонстрационный небоеготовый образец на боевом дежурстве.",
    ),
    (
        "Пункт управления 9С470М1",
        "9С470М1",
        "27440",
        "Боевое дежурство",
        "VU-54321-ZRD-1",
        "Пункт управления зенитного ракетного дивизиона, боевое дежурство.",
    ),
    (
        "Радиостанция Р-161А2М",
        "Р-161А2М",
        "40817",
        "Эксплуатация",
        "VU-54321-RTB-2",
        "Радиостанция радиотехнического батальона, текущая эксплуатация.",
    ),
    (
        "Электростанция ЭСД-30-ВС",
        "ЭСД-30-ВС",
        "91533",
        "Эксплуатация",
        "VU-54321-HQ",
        "Электростанция управления части, текущая эксплуатация.",
    ),
    (
        "Комплексная аппаратная связи П-260Т",
        "П-260Т",
        "88421",
        "Длительное хранение (НЗ)",
        "VU-54321-SIGNAL",
        "Аппаратная связи на длительном хранении, МПИ СИ увеличен коэффициентом 2.0.",
    ),
    (
        "Подвижная ремонтная мастерская МТО-АТ",
        "МТО-АТ",
        "61905",
        "Длительное хранение (НЗ)",
        "VU-54321-ZRD-1",
        "Мастерская технического обслуживания на длительном хранении (НЗ).",
    ),
)

MEASUREMENT_TYPES: tuple[tuple[str, str], ...] = (
    ("ELM", "Электрические и магнитные величины"),
    ("RADIO", "Радиоэлектронные измерения"),
    ("PRESS", "Измерения давления и вакуума"),
    ("TIME", "Измерения времени и частоты"),
    ("ION", "Ионизирующие излучения и дозиметрия"),
    ("GEOM", "Геометрические и механические величины"),
)

# name, index, type, accuracy, range, base MPI months, organ
MODELS: tuple[tuple[str, str, str, str, str, int, str], ...] = (
    ("Вольтметр универсальный В7-38", "В7-38", "ELM", "0.1", "0...1000 В", 12, "Лаборатория части"),
    ("Вольтметр В7-40/1", "В7-40/1", "ELM", "0.1", "0...300 В", 12, "Лаборатория части"),
    ("Осциллограф универсальный С1-65А", "С1-65А", "RADIO", "±3%", "0...50 МГц", 12, "Выездная ППЛ"),
    ("Осциллограф С1-114/1", "С1-114/1", "RADIO", "±3%", "0...100 МГц", 12, "Выездная ППЛ"),
    ("Генератор сигналов высокочастотный Г4-151", "Г4-151", "RADIO", "±1.5%", "0,1...50 МГц", 24, "БИТ МО РБ"),
    ("Частотомер электронно-счётный Ч3-63/1", "Ч3-63/1", "TIME", "±5·10^-7", "0,1 Гц...200 МГц", 12, "БелГИМ"),
    ("Измеритель мощности М3-51", "М3-51", "RADIO", "±4%", "1 мкВт...1 Вт", 12, "Выездная ППЛ"),
    ("Анализатор спектра С4-60", "С4-60", "RADIO", "±5%", "0,01...110 МГц", 12, "БИТ МО РБ"),
    ("Манометр образцовый МО-1227", "МО-1227", "PRESS", "0.15", "0...1,6 МПа", 12, "БелГИМ"),
    ("Манометр технический МП-4У", "МП-4У", "PRESS", "1.5", "0...1,0 МПа", 12, "Лаборатория части"),
    ("Мегаомметр М4100/4", "М4100/4", "ELM", "±1.0%", "0...1000 МОм", 24, "Лаборатория части"),
    ("Измеритель мощности дозы ДП-5В", "ДП-5В", "ION", "±30%", "0,05 мР/ч...200 Р/ч", 12, "БИТ МО РБ"),
)

# model, chassis, unit, placement, status, day offset from today, group
INSTRUMENTS: tuple[tuple[str, str | None, str | None, str, str, int, str], ...] = (
    ("В7-38", "77310", None, "Бортовое СИ", "Исправен", -10, "red"),
    ("С1-65А", "77310", None, "Комплект КПА", "Исправен", -25, "red"),
    ("М4100/4", "77310", None, "Бортовое СИ", "Исправен", -45, "red"),
    ("В7-40/1", "33012", None, "Бортовое СИ", "На боевом дежурстве", -5, "red"),
    ("Ч3-63/1", "33012", None, "Бортовое СИ", "На боевом дежурстве", -60, "red"),
    ("МП-4У", "33012", None, "Комплект КПА", "На боевом дежурстве", -18, "red"),
    ("В7-38", "48102", None, "Бортовое СИ", "Исправен", 3, "yellow"),
    ("С1-65А", "19204", None, "Комплект КПА", "Исправен", 7, "yellow"),
    ("Г4-151", "55109", None, "Бортовое СИ", "Исправен", 12, "yellow"),
    ("Ч3-63/1", "27440", None, "Бортовое СИ", "На боевом дежурстве", 16, "yellow"),
    ("М3-51", "40817", None, "Комплект КПА", "Исправен", 20, "yellow"),
    ("МО-1227", "91533", None, "Бортовое СИ", "Исправен", 23, "yellow"),
    ("В7-40/1", "48102", None, "Комплект КПА", "Исправен", 26, "yellow"),
    ("С1-114/1", "55109", None, "Комплект КПА", "Исправен", 28, "yellow"),
    ("С4-60", "48102", None, "Бортовое СИ", "Исправен", 31, "blue"),
    ("МП-4У", "19204", None, "Бортовое СИ", "Исправен", 35, "blue"),
    ("М4100/4", "55109", None, "Комплект КПА", "Исправен", 40, "blue"),
    ("ДП-5В", "27440", None, "Комплект КПА", "На боевом дежурстве", 45, "blue"),
    ("В7-38", "40817", None, "Бортовое СИ", "Исправен", 50, "blue"),
    ("С1-65А", "91533", None, "Комплект КПА", "Исправен", 55, "blue"),
    ("Г4-151", "48102", None, "Комплект КПА", "Исправен", 60, "blue"),
    ("Ч3-63/1", "19204", None, "Бортовое СИ", "Исправен", 65, "blue"),
    ("М3-51", "55109", None, "Бортовое СИ", "Исправен", 70, "blue"),
    ("С4-60", "27440", None, "Бортовое СИ", "На боевом дежурстве", 75, "blue"),
    ("МО-1227", "40817", None, "Бортовое СИ", "Исправен", 100, "green"),
    ("МП-4У", "91533", None, "Бортовое СИ", "Исправен", 120, "green"),
    ("М4100/4", "48102", None, "Бортовое СИ", "Исправен", 140, "green"),
    ("ДП-5В", "19204", None, "Комплект КПА", "Исправен", 160, "green"),
    ("В7-40/1", "55109", None, "Бортовое СИ", "Исправен", 180, "green"),
    ("С1-114/1", "27440", None, "Бортовое СИ", "На боевом дежурстве", 200, "green"),
    ("Г4-151", "40817", None, "Комплект КПА", "Исправен", 220, "green"),
    ("Ч3-63/1", "91533", None, "Комплект КПА", "Исправен", 250, "green"),
    ("М3-51", "48102", None, "Комплект КПА", "Исправен", 280, "green"),
    ("С4-60", "19204", None, "Бортовое СИ", "Исправен", 300, "green"),
    ("В7-38", "55109", None, "Комплект КПА", "Исправен", 320, "green"),
    ("С1-65А", "40817", None, "Комплект КПА", "Исправен", 350, "green"),
    ("С1-114/1", "88421", None, "Бортовое СИ", "На длительном хранении", 160, "storage"),
    ("М4100/4", "88421", None, "Комплект КПА", "На длительном хранении", 240, "storage"),
    ("МО-1227", "61905", None, "Бортовое СИ", "На длительном хранении", 180, "storage"),
    ("В7-40/1", "61905", None, "Комплект КПА", "На длительном хранении", 300, "storage"),
    ("В7-38", None, "VU-54321-ZIP", "Обменный фонд (Склад)", "Исправен", 200, "zip"),
    ("С1-65А", None, "VU-54321-ZIP", "Обменный фонд (Склад)", "Исправен", 180, "zip"),
    ("МП-4У", None, "VU-54321-ZIP", "Обменный фонд (Склад)", "Исправен", 220, "zip"),
    ("С4-60", None, "VU-54321-LAB", "Лаборатория", "В ремонте", 40, "lab"),
    ("ДП-5В", None, "VU-54321-LAB", "Лаборатория", "Забракован", -15, "lab"),
)


def _configure_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except (OSError, ValueError):
                return


def _months_for(model: InstrumentModel, equipment: MilitaryEquipment | None) -> int:
    """Срок в месяцах: k режима, для НЗ — множитель модели, без повторного умножения на 2."""
    if equipment is None or equipment.operation_mode != "Длительное хранение (НЗ)":
        coefficient = 1.0 if equipment is None else OPERATION_MODE_COEFFICIENTS[equipment.operation_mode]
    else:
        coefficient = float(model.storage_mpe_multiplier)
    return int(round(model.base_mpe_months * coefficient))


def _next_serial(counters: dict[str, int], index_code: str) -> str:
    counters[index_code] = counters.get(index_code, 0) + 1
    return f"{index_code.replace('/', '-')}-{counters[index_code]:04d}"


def _populate(session: object) -> None:
    today = date.today()
    group_counts = Counter(item[6] for item in INSTRUMENTS)
    if dict(group_counts) != EXPECTED_GROUPS:
        raise RuntimeError(f"Состав СИ не сходится с каноном: {dict(group_counts)}")

    roles = {
        code: Role(code=code, name=name, description=description)
        for code, name, description in ROLES
    }
    session.add_all(roles.values())
    session.flush()

    units: dict[str, Unit] = {}
    for code, name, parent_code in UNITS:
        unit = Unit(code=code, name=name, parent_unit_id=None if parent_code is None else units[parent_code].id)
        session.add(unit)
        session.flush()
        units[code] = unit

    users: dict[str, User] = {}
    for username, full_name, rank, role_code, unit_code in USERS:
        password_hash, salt = hash_password(DEMO_PASSWORD)
        user = User(
            username=username,
            full_name=full_name,
            military_rank=rank,
            password_hash=password_hash,
            salt=salt,
            hash_algorithm=HASH_ALGORITHM_LABEL,
            role_id=roles[role_code].id,
            unit_id=None if unit_code is None else units[unit_code].id,
            is_active=True,
            created_at=datetime.now(timezone.utc),
        )
        session.add(user)
        session.flush()
        users[username] = user

    equipment_by_chassis: dict[str, MilitaryEquipment] = {}
    for name, index_code, chassis, mode, unit_code, notes in EQUIPMENT:
        days_in_mode = 400 if mode == "Длительное хранение (НЗ)" else 90
        item = MilitaryEquipment(
            unit_id=units[unit_code].id,
            name=name,
            index_code=index_code,
            serial_or_chassis_number=chassis,
            operation_mode=mode,
            mode_changed_at=today - timedelta(days=days_in_mode),
            notes=notes,
        )
        session.add(item)
        session.flush()
        equipment_by_chassis[chassis] = item

    measurement_types = {
        code: MeasurementType(code=code, name=name) for code, name in MEASUREMENT_TYPES
    }
    session.add_all(measurement_types.values())
    session.flush()

    models: dict[str, InstrumentModel] = {}
    for name, index_code, type_code, accuracy, measure_range, months, organ in MODELS:
        model = InstrumentModel(
            name=name,
            index_code=index_code,
            measurement_type_id=measurement_types[type_code].id,
            accuracy_class=accuracy,
            measurement_range=measure_range,
            base_mpe_months=months,
            storage_mpe_multiplier=2.0,
            default_verification_organ=organ,
        )
        session.add(model)
        session.flush()
        models[index_code] = model

    serial_counters: dict[str, int] = {}
    created: list[tuple[Instrument, str]] = []
    verifier = users["verifier_lab"]
    chief = users["admin_ms"]
    for number, (index_code, chassis, unit_code, placement, status, day_offset, group) in enumerate(
        INSTRUMENTS, start=1
    ):
        model = models[index_code]
        equipment = None if chassis is None else equipment_by_chassis[chassis]
        unit_id = equipment.unit_id if equipment is not None else units[str(unit_code)].id
        next_date = today + timedelta(days=day_offset)
        months = _months_for(model, equipment)
        last_date = next_date - relativedelta(months=months)
        instrument = Instrument(
            model_id=model.id,
            unit_id=unit_id,
            equipment_id=None if equipment is None else equipment.id,
            placement_type=placement,
            serial_number=_next_serial(serial_counters, index_code),
            inventory_number=f"ИНВ-54321-{number:04d}",
            manufacture_year=2012 + (number % 11),
            value_category=(number % 5) + 1,
            status=status,
            last_verification_date=last_date,
            next_verification_date=next_date,
            updated_at=datetime.now(timezone.utc),
        )
        session.add(instrument)
        session.flush()
        result = "Негоден (брак)" if status == "Забракован" else "Годен"
        note = (
            "Поверка по СТБ 8003: прибор признан негодным (брак), эксплуатация запрещена."
            if result != "Годен"
            else "Поверка по СТБ 8003: прибор годен к применению по назначению."
        )
        session.add(
            VerificationLog(
                instrument_id=instrument.id,
                verification_date=last_date,
                next_verification_date=next_date,
                result=result,
                certificate_or_stamp_number=f"СП-{last_date.year}-{number:04d}",
                verification_organ=model.default_verification_organ,
                performed_by_user_id=verifier.id,
                notes=note,
                created_at=datetime.combine(last_date, time(9, 0), tzinfo=timezone.utc),
            )
        )
        created.append((instrument, group))

    for instrument, group in created:
        if group == "storage" and instrument.equipment_id is not None:
            equipment = session.get(MilitaryEquipment, instrument.equipment_id)
            session.add(
                MaintenanceLog(
                    instrument_id=instrument.id,
                    event_type="Перевод режима ВВСТ",
                    event_date=equipment.mode_changed_at if equipment is not None else today,
                    from_unit_id=instrument.unit_id,
                    to_unit_id=instrument.unit_id,
                    from_equipment_id=instrument.equipment_id,
                    to_equipment_id=instrument.equipment_id,
                    description=(
                        "Образец ВВСТ переведён на длительное хранение (НЗ). "
                        "Межповерочный интервал пересчитан с коэффициентом 2.0 по ГОСТ В."
                    ),
                    performed_by_user_id=chief.id,
                )
            )
        if group == "lab" and instrument.status == "В ремонте":
            session.add(
                MaintenanceLog(
                    instrument_id=instrument.id,
                    event_type="Отказ/Дефект",
                    event_date=today - timedelta(days=20),
                    to_unit_id=instrument.unit_id,
                    description="Выявлен отказ канала вертикального отклонения. К дальнейшей эксплуатации не допущен.",
                    performed_by_user_id=verifier.id,
                )
            )
            session.add(
                MaintenanceLog(
                    instrument_id=instrument.id,
                    event_type="Отправка в ремонт",
                    event_date=today - timedelta(days=18),
                    from_unit_id=instrument.unit_id,
                    to_unit_id=instrument.unit_id,
                    description="Прибор передан в метрологическую лабораторию части для ремонта.",
                    performed_by_user_id=verifier.id,
                )
            )
        if group == "lab" and instrument.status == "Забракован":
            session.add(
                MaintenanceLog(
                    instrument_id=instrument.id,
                    event_type="Отказ/Дефект",
                    event_date=today - timedelta(days=40),
                    to_unit_id=instrument.unit_id,
                    description="Нестабильность измерительного тракта, погрешность вне допуска паспорта СИ.",
                    performed_by_user_id=verifier.id,
                )
            )
            session.add(
                MaintenanceLog(
                    instrument_id=instrument.id,
                    event_type="Списание",
                    event_date=today - timedelta(days=10),
                    from_unit_id=instrument.unit_id,
                    to_unit_id=instrument.unit_id,
                    description="Комиссия части подготовила акт: прибор подлежит списанию и восполнению из ЗИП.",
                    performed_by_user_id=chief.id,
                )
            )

    green = next(instrument for instrument, group in created if group == "green")
    session.add(
        MaintenanceLog(
            instrument_id=green.id,
            event_type="Отправка в ремонт",
            event_date=today - timedelta(days=500),
            from_unit_id=green.unit_id,
            to_unit_id=units["VU-54321-LAB"].id,
            from_equipment_id=green.equipment_id,
            description="Плановый ремонт после отказа индикации. Историческая запись до действующей поверки.",
            performed_by_user_id=verifier.id,
        )
    )
    session.add(
        MaintenanceLog(
            instrument_id=green.id,
            event_type="Возврат из ремонта",
            event_date=today - timedelta(days=470),
            from_unit_id=units["VU-54321-LAB"].id,
            to_unit_id=green.unit_id,
            to_equipment_id=green.equipment_id,
            description="Ремонт завершён, прибор возвращён на образец ВВСТ и допущен к последующей поверке.",
            performed_by_user_id=verifier.id,
        )
    )

    audit_timestamp = datetime.now(timezone.utc)
    new_values = json.dumps(
        {"event": "первичное наполнение", "username": chief.username},
        ensure_ascii=False,
    )
    session.add(
        AuditLog(
            user_id=chief.id,
            username_snapshot=chief.username,
            timestamp=audit_timestamp,
            action="LOGIN",
            table_name="users",
            record_id=str(chief.id),
            old_values_json=None,
            new_values_json=new_values,
            integrity_hash=build_audit_integrity_hash(
                "",
                audit_timestamp,
                chief.username,
                "LOGIN",
                "users",
                str(chief.id),
                None,
                new_values,
            ),
        )
    )
    session.commit()


def _expect_orm_block(session: object, mutator: object) -> None:
    row = session.query(AuditLog).one()
    mutator(row)
    try:
        session.commit()
    except PermissionError:
        session.rollback()
        return
    except Exception as exc:
        session.rollback()
        nested = exc.__cause__ or getattr(exc, "orig", None)
        if isinstance(nested, PermissionError) or "запрещены политикой ИБ" in str(exc):
            return
        raise
    raise RuntimeError("ORM пропустил изменение audit_logs.")


def _expect_sql_block(statement: str) -> None:
    with engine.connect() as connection:
        transaction = connection.begin()
        try:
            connection.exec_driver_sql(statement)
        except (IntegrityError, OperationalError, DatabaseError) as exc:
            transaction.rollback()
            message = str(exc).lower()
            if "immutable" not in message and "audit logs" not in message:
                raise RuntimeError(f"Триггер ответил неожиданной ошибкой: {exc}") from exc
            return
        transaction.rollback()
    raise RuntimeError(f"Сырой SQL не был остановлен триггером: {statement}")


def _verify() -> None:
    today = date.today()
    session = SessionLocal()
    try:
        counts = {
            "users": session.query(User).count(),
            "units": session.query(Unit).count(),
            "equipment": session.query(MilitaryEquipment).count(),
            "models": session.query(InstrumentModel).count(),
            "instruments": session.query(Instrument).count(),
            "verifications": session.query(VerificationLog).count(),
        }
        expected = {"users": 4, "units": 6, "equipment": 10, "models": 12, "instruments": 45}
        for key, value in expected.items():
            if counts[key] != value:
                raise RuntimeError(f"{key}: ожидалось {value}, в базе {counts[key]}")
        if counts["verifications"] < 45:
            raise RuntimeError("История поверок не создана для всех СИ.")

        ppl_models = (
            session.query(InstrumentModel)
            .filter(InstrumentModel.default_verification_organ == "Выездная ППЛ")
            .count()
        )
        if ppl_models < 3:
            raise RuntimeError("В справочнике меньше трёх моделей с органом «Выездная ППЛ».")

        for user in session.query(User).all():
            if not verify_password(DEMO_PASSWORD, user.password_hash, user.salt):
                raise RuntimeError(f"Пароль демонстрационной учётной записи {user.username} не проверяется.")
            if verify_password("wrong-password", user.password_hash, user.salt):
                raise RuntimeError(f"Хэш пароля {user.username} принимает постороннюю строку.")

        blocking = {
            chassis
            for (chassis,) in session.query(MilitaryEquipment.serial_or_chassis_number)
            .join(Instrument, Instrument.equipment_id == MilitaryEquipment.id)
            .filter(
                Instrument.placement_type.in_(COMBAT_PLACEMENT_TYPES),
                Instrument.replaced_by_instrument_id.is_(None),
                or_(
                    Instrument.next_verification_date < today,
                    Instrument.status.in_(UNAVAILABLE_STATUSES),
                ),
            )
            .distinct()
        }
        if blocking != BLOCKING_CHASSIS:
            raise RuntimeError(
                "Просроченные бортовые СИ должны быть только у шасси 77310 и 33012, "
                f"получено: {sorted(blocking)}"
            )

        audit = session.query(AuditLog).one()
        original_hash = audit.integrity_hash
        original_action = audit.action
        recomputed = build_audit_integrity_hash(
            "",
            audit.timestamp,
            audit.username_snapshot,
            audit.action,
            audit.table_name,
            audit.record_id,
            audit.old_values_json,
            audit.new_values_json,
        )
        if recomputed != original_hash:
            raise RuntimeError("Хэш-цепочка стартовой записи audit_logs не сходится.")

        _expect_orm_block(session, lambda row: setattr(row, "action", "UPDATE"))
        _expect_orm_block(session, lambda row: session.delete(row))
        _expect_sql_block("UPDATE audit_logs SET action = 'UPDATE'")
        _expect_sql_block("DELETE FROM audit_logs")

        session.expire_all()
        stored = session.query(AuditLog).one()
        if stored.action != original_action or stored.integrity_hash != original_hash:
            raise RuntimeError("После отклонённых изменений строка audit_logs была испорчена.")
        if session.query(AuditLog).count() != 1:
            raise RuntimeError("Число записей audit_logs изменилось.")

        print("Наполнение выполнено.")
        print(
            "Пользователи: {users}; подразделения: {units}; ВВСТ: {equipment}; "
            "модели СИ: {models}; экземпляры СИ: {instruments}; поверки: {verifications}.".format(**counts)
        )
        print("Небоеготовые шасси по прямому запросу: 77310 (П-18БМ), 33012 (9А310М1).")
        print("Журнал audit_logs: ORM и SQL-триггер отклонили UPDATE и DELETE, строка сохранена.")
        print(f"Файл базы: {engine.url.database}")
    finally:
        session.close()


def main() -> None:
    """Пересоздаёт схему и заполняет демонстрационные данные воинской части 54321."""
    _configure_stdio()
    reset_db()
    session = SessionLocal()
    try:
        _populate(session)
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()
    _verify()


if __name__ == "__main__":
    main()
