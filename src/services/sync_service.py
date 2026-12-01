"""Автономный обмен данными АИС «Метролог-ВС» контейнером ``.msync``.

Контур воинской части не имеет доступа в Интернет: подразделение и
метрологическая служба передают дельту на учтённом носителе. Полезная
нагрузка сжимается ``zlib``, ключ AES-256-GCM выводится из парольной фразы
через PBKDF2-HMAC-SHA256 (соль 16 байт). Открытый заголовок входит в
дополнительные аутентифицированные данные GCM, поэтому порча любого байта
файла или неверная фраза обрывают импорт.

Подпись стандарта в заголовке — «СТБ 34.101.31 / AES-256-GCM»: адаптер
фиксирует привязку к СТБ 34.101.31. Операционный алгоритм — AES-256-GCM
библиотеки ``cryptography``, а не отдельная реализация belt. В контейнер
не входят ``users``, ``roles`` и ``audit_logs``. Экземпляр СИ ищется по паре
«индекс модели + заводской номер» (ГОСТ В, учёт СИВН), а не по голому номеру.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import uuid
import zlib
from base64 import b64decode, b64encode
from datetime import date, datetime, timezone
from pathlib import Path

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC
from sqlalchemy.orm import Session

from src.config import (
    INSTRUMENT_STATUSES,
    MAINTENANCE_EVENT_TYPES,
    MILITARY_UNIT_NAME,
    OPERATION_MODE_COEFFICIENTS,
    PBKDF2_HASH_LENGTH,
    PBKDF2_ITERATIONS,
    PLACEMENT_TYPES,
    VERIFICATION_ORGANS,
    VERIFICATION_RESULTS,
)
from src.dal.database import SessionLocal
from src.dal.models import (
    Instrument,
    InstrumentModel,
    MaintenanceLog,
    MeasurementType,
    MilitaryEquipment,
    Unit,
    User,
    VerificationLog,
)
from src.dal.repositories import (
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
    PERM_EXPORT_SYNC,
    PERM_IMPORT_SYNC,
    ROLE_OFFICER,
    SecurityService,
    log_audit_event,
)

SYNC_STANDARD = "СТБ 34.101.31 / AES-256-GCM"
SYNC_SALT_BYTES = 16
SYNC_NONCE_BYTES = 12
INTEGRITY_MESSAGE = (
    "Нарушена криптографическая целостность контейнера синхронизации "
    "или неверный ключ шифрования!"
)
_ENVELOPE_KEYS = frozenset(
    {
        "container",
        "version",
        "standard",
        "header",
        "kdf",
        "salt",
        "nonce",
        "ciphertext",
        "payload_sha256",
    }
)


def _canonical(payload: object) -> str:
    """Канонический JSON: порядок ключей фиксирован, пробелов нет."""
    return json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _aware(moment: datetime) -> datetime:
    if moment.tzinfo is None:
        return moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc)


def _coerce_since(value: datetime | date | None) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return _aware(value)
    if isinstance(value, date):
        return datetime(value.year, value.month, value.day, tzinfo=timezone.utc)
    raise TypeError("Метка since_timestamp должна быть датой или датой со временем.")


def _in_delta(moment: date | datetime | None, since: datetime | None) -> bool:
    """Запись попадает в дельту, если её метка не раньше ``since``. Пустая метка сохраняется."""
    if since is None or moment is None:
        return True
    if isinstance(moment, datetime):
        return _aware(moment) >= since
    return moment >= since.date()


def _date_text(value: date | datetime | None) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date().isoformat()
    return value.isoformat()


def _parse_date(value: object, field_name: str) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str) and value:
        try:
            return date.fromisoformat(value[:10])
        except ValueError as exc:
            raise ValueError(f"Поле «{field_name}» контейнера не является датой.") from exc
    raise ValueError(f"Поле «{field_name}» контейнера не является датой.")


def _require_mapping(value: object, field_name: str) -> dict[str, object]:
    if not isinstance(value, dict):
        raise ValueError(f"Поле «{field_name}» контейнера должно быть объектом.")
    return value


def _text(value: object, field_name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"Поле «{field_name}» контейнера не заполнено.")
    return value.strip()


def _optional_text(value: object) -> str | None:
    if value is None:
        return None
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def _derive_key(passphrase: str, salt: bytes, iterations: int) -> bytes:
    kdf = PBKDF2HMAC(
        algorithm=hashes.SHA256(),
        length=PBKDF2_HASH_LENGTH,
        salt=salt,
        iterations=iterations,
    )
    return kdf.derive(passphrase.encode("utf-8"))


def _aad_material(envelope: dict[str, object]) -> dict[str, object]:
    return {
        "container": envelope["container"],
        "version": envelope["version"],
        "standard": envelope["standard"],
        "header": envelope["header"],
        "kdf": envelope["kdf"],
        "salt": envelope["salt"],
        "nonce": envelope["nonce"],
        "payload_sha256": envelope["payload_sha256"],
    }


def _integrity_error(exc: Exception) -> ValueError:
    """Собирает отказ целостности, не раскрывая, какая именно проверка сработала."""
    error = ValueError(INTEGRITY_MESSAGE)
    error.__cause__ = exc
    return error


class SyncService:
    """Экспорт и импорт зашифрованного контейнера ``.msync``."""

    def __init__(self, session: Session | None = None) -> None:
        self._external_session = session

    def _call(self, operation, *, write: bool):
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

    def export_sync_container(
        self,
        unit_id: int | None,
        output_path: str | Path | datetime | date | None,
        passphrase: str | None = None,
        current_user: User | None = None,
        since_timestamp: datetime | date | None = None,
    ) -> dict[str, object]:
        """Выгружает дельту СИ, поверок и ремонтов в контейнер ``.msync``.

        Канонический порядок аргументов: подразделение, путь, парольная фраза,
        учётная запись, необязательная метка ``since_timestamp``. Вызов
        ``(unit_id, since_timestamp, путь, фраза, пользователь)`` тоже принимается,
        если вторым аргументом передана дата. ``unit_id=None`` для начальника МС —
        вся часть. Командир подразделения выгружает только своё поддерево.

        Ключ — PBKDF2-HMAC-SHA256, шифр — AES-256-GCM (маркировка СТБ 34.101.31).
        """
        output_path, passphrase, current_user, since_timestamp = _normalize_export_call(
            output_path,
            passphrase,
            current_user,
            since_timestamp,
        )
        if not isinstance(passphrase, str) or passphrase == "":
            raise ValueError("Парольная фраза контейнера синхронизации не задана.")
        if not isinstance(current_user, User):
            raise PermissionError("Экспорт контейнера доступен только аутентифицированному пользователю.")
        since = _coerce_since(since_timestamp)
        destination = Path(output_path)

        def _op(session: Session) -> dict[str, object]:
            actor = UserRepository(session).get_with_role(current_user.id)
            if actor is None:
                raise PermissionError("Учётная запись не найдена.")
            scoped_units = self._export_scope(session, actor, unit_id)
            payload, header = self._build_payload(session, actor, scoped_units, since, unit_id)
            envelope = _seal(payload, header, passphrase)
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes((_canonical(envelope) + "\n").encode("utf-8"))
            log_audit_event(
                session,
                actor,
                "EXPORT_SYNC",
                "sync_container",
                str(header["package_id"]),
                None,
                {
                    "path": str(destination),
                    "unit_id": unit_id,
                    "records_count": header["records_count"],
                    "payload_sha256": envelope["payload_sha256"],
                    "since_timestamp": None if since is None else since.strftime("%Y-%m-%dT%H:%M:%SZ"),
                },
            )
            session.flush()
            return {
                "path": str(destination),
                "package_id": header["package_id"],
                "records_count": header["records_count"],
                "payload_sha256": envelope["payload_sha256"],
                "unit_id": unit_id,
                "since_timestamp": None if since is None else since.strftime("%Y-%m-%dT%H:%M:%SZ"),
                "instruments": len(payload["instruments"]),
                "verifications": len(payload["verification_logs"]),
                "maintenance": len(payload["maintenance_logs"]),
            }

        return self._call(_op, write=True)

    def import_sync_container(
        self,
        container_path: str | Path,
        passphrase: str,
        current_user: User,
    ) -> dict[str, object]:
        """Расшифровывает контейнер и идемпотентно вливает его одной транзакцией.

        Импорт разрешён только начальнику метрологической службы. Неверный пароль
        или изменение хотя бы одного байта файла дают ``ValueError`` с текстом
        о нарушении криптографической целостности. Неизвестный логин поверителя
        заменяется учётной записью, которая выполняет импорт. Повторный ввоз
        той же поверки не создаёт вторую строку.
        """
        if not isinstance(passphrase, str) or passphrase == "":
            raise ValueError("Парольная фраза контейнера синхронизации не задана.")
        source = Path(container_path)

        def _op(session: Session) -> dict[str, object]:
            security = SecurityService(session)
            actor = security.require_permission(
                current_user,
                PERM_IMPORT_SYNC,
                operation="import_sync_container",
            )
            payload = _open_container(source, passphrase)
            stats = self._apply(session, payload, actor)
            log_audit_event(
                session,
                actor,
                "IMPORT_SYNC",
                "sync_container",
                str(payload.get("package_id") or source.name),
                None,
                stats,
            )
            session.flush()
            stats["package_id"] = payload.get("package_id")
            return stats

        return self._call(_op, write=True)

    def _export_scope(self, session: Session, actor: User, unit_id: int | None) -> list[int] | None:
        security = SecurityService(session)
        if actor.role is not None and actor.role.code == ROLE_OFFICER:
            if actor.unit_id is None:
                security.refuse(actor, PERM_EXPORT_SYNC, unit_id, operation="export_sync_container")
            target = int(actor.unit_id if unit_id is None else unit_id)
            security.require_permission(actor, PERM_EXPORT_SYNC, target, operation="export_sync_container")
            return UnitRepository(session).subtree_ids(target)
        security.require_permission(actor, PERM_EXPORT_SYNC, unit_id, operation="export_sync_container")
        if unit_id is None:
            return None
        return UnitRepository(session).subtree_ids(int(unit_id))

    def _build_payload(
        self,
        session: Session,
        actor: User,
        unit_ids: list[int] | None,
        since: datetime | None,
        requested_unit_id: int | None,
    ) -> tuple[dict[str, object], dict[str, object]]:
        units_by_id = {unit.id: unit for unit in UnitRepository(session).list_all()}
        instruments = InstrumentRepository(session).list_for_sync(unit_ids)
        instrument_ids = [item.id for item in instruments]
        verifications = VerificationLogRepository(session).list_for_instruments(instrument_ids)
        maintenance = MaintenanceLogRepository(session).list_for_instruments(instrument_ids)
        if since is not None:
            verifications = [row for row in verifications if _in_delta(row.created_at, since)]
            maintenance = [row for row in maintenance if _in_delta(row.event_date, since)]
            changed = {item.id for item in instruments if _in_delta(item.updated_at, since)}
            changed.update(row.instrument_id for row in verifications)
            changed.update(row.instrument_id for row in maintenance)
            instruments = [item for item in instruments if item.id in changed]
        instruments = _referenced_instruments(session, instruments, maintenance)
        if since is None:
            equipment = MilitaryEquipmentRepository(session).list_filtered(unit_ids)
        else:
            equipment = []
        equipment_by_id = {item.id: item for item in equipment}
        for instrument in instruments:
            if instrument.equipment is not None:
                equipment_by_id.setdefault(instrument.equipment.id, instrument.equipment)
        for row in maintenance:
            if row.from_equipment is not None:
                equipment_by_id.setdefault(row.from_equipment.id, row.from_equipment)
            if row.to_equipment is not None:
                equipment_by_id.setdefault(row.to_equipment.id, row.to_equipment)

        needed_units: set[int] = set(unit_ids or [])
        if unit_ids is None:
            needed_units.update(units_by_id)
        for item in equipment_by_id.values():
            needed_units.add(item.unit_id)
        for instrument in instruments:
            needed_units.add(instrument.unit_id)
        for row in maintenance:
            if row.from_unit_id is not None:
                needed_units.add(row.from_unit_id)
            if row.to_unit_id is not None:
                needed_units.add(row.to_unit_id)
        units = UnitRepository(session).with_ancestors(sorted(needed_units))
        models = _models_of(instruments)
        measurement_types = _measurement_types_of(models)
        created_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        package_id = str(uuid.uuid4())
        records_count = len(instruments) + len(verifications) + len(maintenance)
        unit_name = MILITARY_UNIT_NAME
        if requested_unit_id is not None and requested_unit_id in units_by_id:
            unit_name = units_by_id[requested_unit_id].name
        elif actor.role is not None and actor.role.code == ROLE_OFFICER and actor.unit is not None:
            unit_name = actor.unit.name
        payload: dict[str, object] = {
            "format": "msync-1",
            "standard": SYNC_STANDARD,
            "package_id": package_id,
            "created_at": created_at,
            "sender_username": actor.username,
            "sender_rank": actor.military_rank,
            "unit_name": unit_name,
            "records_count": records_count,
            "since_timestamp": None if since is None else since.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "units": [_unit_row(unit, units_by_id) for unit in units],
            "measurement_types": [_measurement_row(item) for item in measurement_types],
            "instrument_models": [_model_row(item) for item in models],
            "military_equipment": [
                _equipment_row(item, units_by_id) for item in sorted(equipment_by_id.values(), key=lambda row: row.id)
            ],
            "instruments": [_instrument_row(item) for item in instruments],
            "verification_logs": [_verification_row(item) for item in verifications],
            "maintenance_logs": [_maintenance_row(item) for item in maintenance],
        }
        header = {
            "package_id": package_id,
            "created_at": created_at,
            "sender_username": actor.username,
            "sender_rank": actor.military_rank,
            "unit_name": unit_name,
            "records_count": records_count,
        }
        return payload, header

    def _apply(self, session: Session, payload: dict[str, object], actor: User) -> dict[str, object]:
        self._apply_measurement_types(session, _as_list(payload.get("measurement_types"), "measurement_types"))
        self._apply_models(session, _as_list(payload.get("instrument_models"), "instrument_models"))
        self._apply_units(session, _as_list(payload.get("units"), "units"))
        self._apply_equipment(session, _as_list(payload.get("military_equipment"), "military_equipment"))
        added, updated = self._apply_instruments(session, _as_list(payload.get("instruments"), "instruments"))
        verifications_added, verifications_skipped = self._apply_verifications(
            session,
            _as_list(payload.get("verification_logs"), "verification_logs"),
            actor,
        )
        maintenance_added, maintenance_skipped = self._apply_maintenance(
            session,
            _as_list(payload.get("maintenance_logs"), "maintenance_logs"),
            actor,
        )
        return {
            "instruments_added": added,
            "instruments_updated": updated,
            "verifications_added": verifications_added,
            "verifications_skipped": verifications_skipped,
            "maintenance_added": maintenance_added,
            "maintenance_skipped": maintenance_skipped,
            "sender_username": payload.get("sender_username"),
        }

    def _apply_measurement_types(self, session: Session, rows: list[object]) -> None:
        repository = MeasurementTypeRepository(session)
        for raw in rows:
            row = _require_mapping(raw, "measurement_types")
            code = _text(row.get("code"), "measurement_types.code")
            name = _text(row.get("name"), "measurement_types.name")
            existing = repository.get_by_code(code)
            if existing is None:
                repository.add(MeasurementType(code=code, name=name))
            else:
                existing.name = name

    def _apply_models(self, session: Session, rows: list[object]) -> None:
        types = MeasurementTypeRepository(session)
        models = InstrumentModelRepository(session)
        for raw in rows:
            row = _require_mapping(raw, "instrument_models")
            index_code = _text(row.get("index_code"), "instrument_models.index_code")
            type_code = _text(row.get("measurement_type_code"), "instrument_models.measurement_type_code")
            measurement_type = types.get_by_code(type_code)
            if measurement_type is None:
                raise ValueError(f"В контейнере нет вида измерений «{type_code}» для модели {index_code}.")
            organ = _text(row.get("default_verification_organ"), "default_verification_organ")
            if organ not in VERIFICATION_ORGANS:
                raise ValueError(f"Недопустимый орган поверки модели {index_code}: {organ}.")
            base_months = row.get("base_mpe_months")
            if not isinstance(base_months, int) or isinstance(base_months, bool) or base_months <= 0:
                raise ValueError(f"Базовый МПИ модели {index_code} должен быть положительным целым.")
            multiplier = row.get("storage_mpe_multiplier", 2.0)
            if not isinstance(multiplier, (int, float)) or isinstance(multiplier, bool) or float(multiplier) <= 0:
                raise ValueError(f"Множитель хранения модели {index_code} должен быть положительным.")
            fields = {
                "name": _text(row.get("name"), "instrument_models.name"),
                "measurement_type_id": measurement_type.id,
                "accuracy_class": _text(row.get("accuracy_class"), "accuracy_class"),
                "measurement_range": _text(row.get("measurement_range"), "measurement_range"),
                "base_mpe_months": base_months,
                "storage_mpe_multiplier": float(multiplier),
                "default_verification_organ": organ,
            }
            existing = models.get_by_index_code(index_code)
            if existing is None:
                models.add(InstrumentModel(index_code=index_code, **fields))
            else:
                for name, value in fields.items():
                    setattr(existing, name, value)

    def _apply_units(self, session: Session, rows: list[object]) -> None:
        repository = UnitRepository(session)
        pending = [_require_mapping(raw, "units") for raw in rows]
        by_code = {_text(row.get("code"), "units.code"): row for row in pending}
        ordered = _topological_units(by_code)
        for code in ordered:
            row = by_code[code]
            name = _text(row.get("name"), "units.name")
            parent_code = _optional_text(row.get("parent_code"))
            parent_id = None
            if parent_code is not None:
                parent = repository.get_by_code(parent_code)
                if parent is None:
                    raise ValueError(
                        f"Подразделение «{code}» ссылается на отсутствующий узел «{parent_code}»."
                    )
                parent_id = parent.id
            existing = repository.get_by_code(code)
            if existing is None:
                repository.add(Unit(code=code, name=name, parent_unit_id=parent_id))
            else:
                existing.name = name
                existing.parent_unit_id = parent_id

    def _apply_equipment(self, session: Session, rows: list[object]) -> None:
        units = UnitRepository(session)
        equipment = MilitaryEquipmentRepository(session)
        for raw in rows:
            row = _require_mapping(raw, "military_equipment")
            chassis = _text(row.get("serial_or_chassis_number"), "serial_or_chassis_number")
            mode = _text(row.get("operation_mode"), "operation_mode")
            if mode not in OPERATION_MODE_COEFFICIENTS:
                raise ValueError(f"Недопустимый режим эксплуатации образца {chassis}: {mode}.")
            unit = units.get_by_code(_text(row.get("unit_code"), "military_equipment.unit_code"))
            if unit is None:
                raise ValueError(f"Для образца {chassis} в базе нет подразделения контейнера.")
            fields = {
                "name": _text(row.get("name"), "military_equipment.name"),
                "index_code": _text(row.get("index_code"), "military_equipment.index_code"),
                "unit_id": unit.id,
                "operation_mode": mode,
                "mode_changed_at": _parse_date(row.get("mode_changed_at"), "mode_changed_at"),
                "notes": row.get("notes") if isinstance(row.get("notes"), str) else "",
            }
            existing = equipment.get_by_chassis(chassis)
            if existing is None:
                equipment.add(MilitaryEquipment(serial_or_chassis_number=chassis, **fields))
            else:
                for name, value in fields.items():
                    setattr(existing, name, value)

    def _apply_instruments(self, session: Session, rows: list[object]) -> tuple[int, int]:
        repository = InstrumentRepository(session)
        parsed: list[dict[str, object]] = []
        added = 0
        updated = 0
        for raw in rows:
            row = _require_mapping(raw, "instruments")
            index_code = _text(row.get("model_index_code"), "model_index_code")
            serial_number = _text(row.get("serial_number"), "serial_number")
            model = InstrumentModelRepository(session).get_by_index_code(index_code)
            if model is None:
                raise ValueError(f"Нет модели «{index_code}» для СИ зав. № {serial_number}.")
            unit = UnitRepository(session).get_by_code(_text(row.get("unit_code"), "instruments.unit_code"))
            if unit is None:
                raise ValueError(f"Нет подразделения для СИ зав. № {serial_number}.")
            chassis = _optional_text(row.get("equipment_chassis"))
            equipment = None
            if chassis is not None:
                equipment = MilitaryEquipmentRepository(session).get_by_chassis(chassis)
                if equipment is None:
                    raise ValueError(f"Нет образца ВВСТ «{chassis}» для СИ зав. № {serial_number}.")
            placement = _text(row.get("placement_type"), "placement_type")
            status = _text(row.get("status"), "status")
            if placement not in PLACEMENT_TYPES:
                raise ValueError(f"Недопустимое место установки СИ зав. № {serial_number}.")
            if status not in INSTRUMENT_STATUSES:
                raise ValueError(f"Недопустимый статус СИ зав. № {serial_number}.")
            category = row.get("value_category")
            year = row.get("manufacture_year")
            if not isinstance(category, int) or isinstance(category, bool) or not 1 <= category <= 5:
                raise ValueError(f"Категория ценности СИ зав. № {serial_number} должна быть от 1 до 5.")
            if not isinstance(year, int) or isinstance(year, bool) or year < 1900:
                raise ValueError(f"Год выпуска СИ зав. № {serial_number} не заполнен.")
            unit_id = equipment.unit_id if equipment is not None else unit.id
            fields = {
                "model_id": model.id,
                "unit_id": unit_id,
                "equipment_id": None if equipment is None else equipment.id,
                "placement_type": placement,
                "inventory_number": _text(row.get("inventory_number"), "inventory_number"),
                "manufacture_year": year,
                "value_category": category,
                "status": status,
                "last_verification_date": _parse_date(row.get("last_verification_date"), "last_verification_date"),
                "next_verification_date": _parse_date(row.get("next_verification_date"), "next_verification_date"),
                "updated_at": datetime.now(timezone.utc),
            }
            existing = repository.get_by_natural_key(index_code, serial_number)
            if existing is None:
                existing = repository.add(Instrument(serial_number=serial_number, replaced_by_instrument_id=None, **fields))
                added += 1
            else:
                for name, value in fields.items():
                    setattr(existing, name, value)
                updated += 1
            parsed.append({"row": row, "instrument": existing, "index_code": index_code, "serial_number": serial_number})
        session.flush()
        for item in parsed:
            row = item["row"]
            instrument = item["instrument"]
            assert isinstance(row, dict)
            assert isinstance(instrument, Instrument)
            reference = row.get("replaced_by")
            if reference is None:
                instrument.replaced_by_instrument_id = None
                continue
            link = _require_mapping(reference, "replaced_by")
            linked = repository.get_by_natural_key(
                _text(link.get("model_index_code"), "replaced_by.model_index_code"),
                _text(link.get("serial_number"), "replaced_by.serial_number"),
            )
            if linked is None:
                raise ValueError(
                    f"Замена для СИ зав. № {item['serial_number']} отсутствует в базе и в контейнере."
                )
            instrument.replaced_by_instrument_id = linked.id
        session.flush()
        return added, updated

    def _apply_verifications(
        self,
        session: Session,
        rows: list[object],
        actor: User,
    ) -> tuple[int, int]:
        repository = VerificationLogRepository(session)
        instruments = InstrumentRepository(session)
        users = UserRepository(session)
        added = 0
        skipped = 0
        for raw in rows:
            row = _require_mapping(raw, "verification_logs")
            instrument = instruments.get_by_natural_key(
                _text(row.get("model_index_code"), "verification_logs.model_index_code"),
                _text(row.get("serial_number"), "verification_logs.serial_number"),
            )
            if instrument is None:
                raise ValueError("Поверка ссылается на СИ, которого нет в базе после вливания паспортов.")
            performed_on = _parse_date(row.get("verification_date"), "verification_date")
            certificate = _text(row.get("certificate_or_stamp_number"), "certificate_or_stamp_number")
            if repository.find_natural(instrument.id, certificate, performed_on) is not None:
                skipped += 1
                continue
            result = _text(row.get("result"), "result")
            organ = _text(row.get("verification_organ"), "verification_organ")
            if result not in VERIFICATION_RESULTS:
                raise ValueError(f"Недопустимый результат поверки: {result}.")
            if organ not in VERIFICATION_ORGANS:
                raise ValueError(f"Недопустимый орган поверки: {organ}.")
            username = _optional_text(row.get("performed_by_username"))
            performer = users.get_by_username(username) if username else None
            repository.add(
                VerificationLog(
                    instrument_id=instrument.id,
                    verification_date=performed_on,
                    next_verification_date=_parse_date(row.get("next_verification_date"), "next_verification_date"),
                    result=result,
                    certificate_or_stamp_number=certificate,
                    verification_organ=organ,
                    performed_by_user_id=actor.id if performer is None else performer.id,
                    notes=row.get("notes") if isinstance(row.get("notes"), str) else "",
                    created_at=datetime.now(timezone.utc),
                )
            )
            added += 1
        return added, skipped

    def _apply_maintenance(
        self,
        session: Session,
        rows: list[object],
        actor: User,
    ) -> tuple[int, int]:
        repository = MaintenanceLogRepository(session)
        instruments = InstrumentRepository(session)
        units = UnitRepository(session)
        equipment = MilitaryEquipmentRepository(session)
        users = UserRepository(session)
        added = 0
        skipped = 0
        for raw in rows:
            row = _require_mapping(raw, "maintenance_logs")
            instrument = instruments.get_by_natural_key(
                _text(row.get("model_index_code"), "maintenance_logs.model_index_code"),
                _text(row.get("serial_number"), "maintenance_logs.serial_number"),
            )
            if instrument is None:
                raise ValueError("Событие ремонта ссылается на СИ, которого нет в базе.")
            event_type = _text(row.get("event_type"), "event_type")
            if event_type not in MAINTENANCE_EVENT_TYPES:
                raise ValueError(f"Недопустимый тип события обслуживания: {event_type}.")
            event_date = _parse_date(row.get("event_date"), "event_date")
            description = row.get("description") if isinstance(row.get("description"), str) else ""
            if repository.find_natural(instrument.id, event_type, event_date, description) is not None:
                skipped += 1
                continue
            replacement = row.get("replacement")
            replacement_id = None
            if replacement is not None:
                link = _require_mapping(replacement, "replacement")
                linked = instruments.get_by_natural_key(
                    _text(link.get("model_index_code"), "replacement.model_index_code"),
                    _text(link.get("serial_number"), "replacement.serial_number"),
                )
                if linked is None:
                    raise ValueError("Событие ссылается на СИ замены, которого нет в базе.")
                replacement_id = linked.id
            username = _optional_text(row.get("performed_by_username"))
            performer = users.get_by_username(username) if username else None
            repository.add(
                MaintenanceLog(
                    instrument_id=instrument.id,
                    event_type=event_type,
                    event_date=event_date,
                    from_unit_id=_unit_id(units, row.get("from_unit_code")),
                    to_unit_id=_unit_id(units, row.get("to_unit_code")),
                    from_equipment_id=_equipment_id(equipment, row.get("from_equipment_chassis")),
                    to_equipment_id=_equipment_id(equipment, row.get("to_equipment_chassis")),
                    replacement_instrument_id=replacement_id,
                    description=description,
                    performed_by_user_id=actor.id if performer is None else performer.id,
                )
            )
            added += 1
        return added, skipped


def _normalize_export_call(
    output_path: str | Path | datetime | date | None,
    passphrase: str | None,
    current_user: User | None,
    since_timestamp: datetime | date | None,
) -> tuple[str | Path, str, User, datetime | date | None]:
    """Принимает порядок промпта и порядок с меткой дельты вторым аргументом."""
    if isinstance(output_path, (datetime, date)):
        if not isinstance(passphrase, (str, Path)):
            raise TypeError("После метки since_timestamp ожидается путь контейнера.")
        if not isinstance(current_user, str):
            raise TypeError("После пути контейнера ожидается парольная фраза.")
        if not isinstance(since_timestamp, User):
            raise TypeError("Последним аргументом экспорта ожидается учётная запись.")
        return passphrase, current_user, since_timestamp, output_path
    if not isinstance(output_path, (str, Path)):
        raise TypeError("Путь контейнера .msync должен быть строкой или путём.")
    if not isinstance(passphrase, str):
        raise TypeError("Парольная фраза контейнера должна быть строкой.")
    if not isinstance(current_user, User):
        raise PermissionError("Экспорт контейнера доступен только аутентифицированному пользователю.")
    return output_path, passphrase, current_user, since_timestamp


def _seal(payload: dict[str, object], header: dict[str, object], passphrase: str) -> dict[str, object]:
    payload_bytes = _canonical(payload).encode("utf-8")
    payload_sha256 = hashlib.sha256(payload_bytes).hexdigest()
    salt = secrets.token_bytes(SYNC_SALT_BYTES)
    nonce = secrets.token_bytes(SYNC_NONCE_BYTES)
    envelope: dict[str, object] = {
        "container": "msync",
        "version": 1,
        "standard": SYNC_STANDARD,
        "header": header,
        "kdf": {
            "name": "PBKDF2-HMAC-SHA256",
            "iterations": PBKDF2_ITERATIONS,
            "length": PBKDF2_HASH_LENGTH,
            "salt_bytes": SYNC_SALT_BYTES,
        },
        "salt": b64encode(salt).decode("ascii"),
        "nonce": b64encode(nonce).decode("ascii"),
        "ciphertext": "",
        "payload_sha256": payload_sha256,
    }
    aad = _canonical(_aad_material(envelope)).encode("utf-8")
    compressed = zlib.compress(payload_bytes, level=9)
    ciphertext = AESGCM(_derive_key(passphrase, salt, PBKDF2_ITERATIONS)).encrypt(nonce, compressed, aad)
    envelope["ciphertext"] = b64encode(ciphertext).decode("ascii")
    return envelope


def _open_container(path: Path, passphrase: str) -> dict[str, object]:
    if not path.is_file():
        raise ValueError(INTEGRITY_MESSAGE)
    try:
        raw = path.read_bytes()
        text = raw.decode("utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise _integrity_error(exc) from exc
    if not text.endswith("\n"):
        raise ValueError(INTEGRITY_MESSAGE)
    body = text[:-1]
    try:
        parsed = json.loads(body)
    except json.JSONDecodeError as exc:
        raise _integrity_error(exc) from exc
    if not isinstance(parsed, dict) or _canonical(parsed) != body or set(parsed) != _ENVELOPE_KEYS:
        raise ValueError(INTEGRITY_MESSAGE)
    try:
        payload_bytes = _decrypt_payload(parsed, passphrase)
        payload = json.loads(payload_bytes.decode("utf-8"))
    except (ValueError, UnicodeDecodeError, json.JSONDecodeError, zlib.error) as exc:
        if str(exc) == INTEGRITY_MESSAGE:
            raise
        raise _integrity_error(exc) from exc
    if not isinstance(payload, dict):
        raise ValueError(INTEGRITY_MESSAGE)
    header = parsed.get("header")
    if not isinstance(header, dict) or header.get("package_id") != payload.get("package_id"):
        raise ValueError(INTEGRITY_MESSAGE)
    if payload.get("standard") != SYNC_STANDARD:
        raise ValueError(INTEGRITY_MESSAGE)
    return payload


def _decrypt_payload(envelope: dict[str, object], passphrase: str) -> bytes:
    try:
        kdf = _require_mapping(envelope.get("kdf"), "kdf")
        iterations = kdf.get("iterations")
        length = kdf.get("length")
        if iterations != PBKDF2_ITERATIONS or length != PBKDF2_HASH_LENGTH:
            raise ValueError(INTEGRITY_MESSAGE)
        if envelope.get("container") != "msync" or envelope.get("version") != 1:
            raise ValueError(INTEGRITY_MESSAGE)
        if envelope.get("standard") != SYNC_STANDARD:
            raise ValueError(INTEGRITY_MESSAGE)
        salt = b64decode(str(envelope.get("salt")), validate=True)
        nonce = b64decode(str(envelope.get("nonce")), validate=True)
        ciphertext = b64decode(str(envelope.get("ciphertext")), validate=True)
        if len(salt) != SYNC_SALT_BYTES or len(nonce) != SYNC_NONCE_BYTES or not ciphertext:
            raise ValueError(INTEGRITY_MESSAGE)
        aad = _canonical(_aad_material(envelope)).encode("utf-8")
        compressed = AESGCM(_derive_key(passphrase, salt, PBKDF2_ITERATIONS)).decrypt(nonce, ciphertext, aad)
        payload_bytes = zlib.decompress(compressed)
    except (InvalidTag, ValueError, TypeError, zlib.error) as exc:
        raise _integrity_error(exc) from exc
    expected = str(envelope.get("payload_sha256") or "")
    actual = hashlib.sha256(payload_bytes).hexdigest()
    if len(expected) != len(actual) or not hmac.compare_digest(actual, expected):
        raise ValueError(INTEGRITY_MESSAGE)
    return payload_bytes


def _referenced_instruments(
    session: Session,
    instruments: list[Instrument],
    maintenance: list[MaintenanceLog],
) -> list[Instrument]:
    """Добавляет паспорта, на которые ссылаются замена и события, если их нет в выборке."""
    by_id = {item.id: item for item in instruments}
    missing: list[int] = []
    for instrument in instruments:
        if instrument.replaced_by is not None and instrument.replaced_by.id not in by_id:
            missing.append(instrument.replaced_by.id)
    for row in maintenance:
        if row.replacement_instrument is not None and row.replacement_instrument.id not in by_id:
            missing.append(row.replacement_instrument.id)
    repository = InstrumentRepository(session)
    for instrument_id in missing:
        if instrument_id in by_id:
            continue
        linked = repository.get(instrument_id)
        if linked is not None:
            by_id[linked.id] = linked
    return sorted(by_id.values(), key=lambda item: item.id)


def _models_of(instruments: list[Instrument]) -> list[InstrumentModel]:
    by_id: dict[int, InstrumentModel] = {}
    for instrument in instruments:
        by_id[instrument.model.id] = instrument.model
    return [by_id[key] for key in sorted(by_id)]


def _measurement_types_of(models: list[InstrumentModel]) -> list[MeasurementType]:
    by_id: dict[int, MeasurementType] = {}
    for model in models:
        by_id[model.measurement_type.id] = model.measurement_type
    return [by_id[key] for key in sorted(by_id)]


def _unit_row(unit: Unit, units_by_id: dict[int, Unit]) -> dict[str, object]:
    parent = units_by_id.get(unit.parent_unit_id) if unit.parent_unit_id is not None else None
    return {
        "code": unit.code,
        "name": unit.name,
        "parent_code": None if parent is None else parent.code,
    }


def _measurement_row(item: MeasurementType) -> dict[str, object]:
    return {"code": item.code, "name": item.name}


def _model_row(item: InstrumentModel) -> dict[str, object]:
    return {
        "index_code": item.index_code,
        "name": item.name,
        "measurement_type_code": item.measurement_type.code,
        "accuracy_class": item.accuracy_class,
        "measurement_range": item.measurement_range,
        "base_mpe_months": item.base_mpe_months,
        "storage_mpe_multiplier": item.storage_mpe_multiplier,
        "default_verification_organ": item.default_verification_organ,
    }


def _equipment_row(item: MilitaryEquipment, units_by_id: dict[int, Unit]) -> dict[str, object]:
    unit = units_by_id.get(item.unit_id)
    if unit is None:
        raise ValueError(f"Образец ВВСТ «{item.serial_or_chassis_number}» не привязан к подразделению.")
    return {
        "serial_or_chassis_number": item.serial_or_chassis_number,
        "name": item.name,
        "index_code": item.index_code,
        "unit_code": unit.code,
        "operation_mode": item.operation_mode,
        "mode_changed_at": _date_text(item.mode_changed_at),
        "notes": item.notes or "",
    }


def _instrument_row(item: Instrument) -> dict[str, object]:
    replaced = None
    if item.replaced_by is not None and item.replaced_by.model is not None:
        replaced = {
            "model_index_code": item.replaced_by.model.index_code,
            "serial_number": item.replaced_by.serial_number,
        }
    chassis = None
    if item.equipment is not None:
        chassis = item.equipment.serial_or_chassis_number
    return {
        "model_index_code": item.model.index_code,
        "serial_number": item.serial_number,
        "unit_code": item.unit.code,
        "equipment_chassis": chassis,
        "placement_type": item.placement_type,
        "inventory_number": item.inventory_number,
        "manufacture_year": item.manufacture_year,
        "value_category": item.value_category,
        "status": item.status,
        "last_verification_date": _date_text(item.last_verification_date),
        "next_verification_date": _date_text(item.next_verification_date),
        "replaced_by": replaced,
    }


def _verification_row(item: VerificationLog) -> dict[str, object]:
    return {
        "model_index_code": item.instrument.model.index_code,
        "serial_number": item.instrument.serial_number,
        "verification_date": _date_text(item.verification_date),
        "next_verification_date": _date_text(item.next_verification_date),
        "result": item.result,
        "certificate_or_stamp_number": item.certificate_or_stamp_number,
        "verification_organ": item.verification_organ,
        "performed_by_username": item.performed_by.username,
        "notes": item.notes or "",
    }


def _maintenance_row(item: MaintenanceLog) -> dict[str, object]:
    replacement = None
    if item.replacement_instrument is not None and item.replacement_instrument.model is not None:
        replacement = {
            "model_index_code": item.replacement_instrument.model.index_code,
            "serial_number": item.replacement_instrument.serial_number,
        }
    return {
        "model_index_code": item.instrument.model.index_code,
        "serial_number": item.instrument.serial_number,
        "event_type": item.event_type,
        "event_date": _date_text(item.event_date),
        "from_unit_code": None if item.from_unit is None else item.from_unit.code,
        "to_unit_code": None if item.to_unit is None else item.to_unit.code,
        "from_equipment_chassis": None if item.from_equipment is None else item.from_equipment.serial_or_chassis_number,
        "to_equipment_chassis": None if item.to_equipment is None else item.to_equipment.serial_or_chassis_number,
        "replacement": replacement,
        "description": item.description or "",
        "performed_by_username": item.performed_by.username,
    }


def _as_list(value: object, field_name: str) -> list[object]:
    if value is None:
        return []
    if not isinstance(value, list):
        raise ValueError(f"Поле «{field_name}» контейнера должно быть списком.")
    return value


def _topological_units(by_code: dict[str, dict[str, object]]) -> list[str]:
    ordered: list[str] = []
    visiting: set[str] = set()
    visited: set[str] = set()

    def walk(code: str) -> None:
        if code in visited:
            return
        if code in visiting:
            raise ValueError("В контейнере цикл дерева подразделений.")
        visiting.add(code)
        parent_code = _optional_text(by_code[code].get("parent_code"))
        if parent_code is not None and parent_code in by_code:
            walk(parent_code)
        visiting.remove(code)
        visited.add(code)
        ordered.append(code)

    for code in sorted(by_code):
        walk(code)
    return ordered


def _unit_id(repository: UnitRepository, code: object) -> int | None:
    text = _optional_text(code)
    if text is None:
        return None
    unit = repository.get_by_code(text)
    if unit is None:
        raise ValueError(f"В базе нет подразделения «{text}», указанного в событии обслуживания.")
    return unit.id


def _equipment_id(repository: MilitaryEquipmentRepository, chassis: object) -> int | None:
    text = _optional_text(chassis)
    if text is None:
        return None
    equipment = repository.get_by_chassis(text)
    if equipment is None:
        raise ValueError(f"В базе нет образца ВВСТ «{text}», указанного в событии обслуживания.")
    return equipment.id
