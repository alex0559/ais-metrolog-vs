"""Семь проверок ядра АИС: светофор, МПИ, боеготовность, RBAC, журнал, контейнер.

Тесты вызывают только сервисы. Границы сверены с IMPLEMENTATION_PLAN §3.3–3.4
(ГОСТ В, СТБ 8003, хэш-цепочка и AES-256-GCM по СТБ 34.101.31).
"""

from __future__ import annotations

from datetime import date, timedelta

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError, OperationalError

from src.dal.models import AuditLog, MaintenanceLog
from src.services.metrology_service import MetrologyService
from src.services.security_service import SecurityService, log_audit_event
from src.services.sync_service import SyncService
from tests.conftest import Laboratory

_DRIVER_ERRORS = (OperationalError, IntegrityError)


def test_traffic_light_boundaries(lab: Laboratory) -> None:
    """Границы светофора на одном паспорте и отказ при пустой дате МПИ."""
    reference = lab.reference
    instrument = lab.make_instrument(
        status="Исправен",
        next_verification_date=reference,
        placement_type="Лаборатория",
        equipment=None,
    )
    expected = (
        (reference - timedelta(days=1), "RED"),
        (reference, "YELLOW"),
        (reference + timedelta(days=30), "YELLOW"),
        (reference + timedelta(days=45), "BLUE"),
        (reference + timedelta(days=180), "GREEN"),
    )
    for next_date, code in expected:
        instrument.next_verification_date = next_date
        light = MetrologyService.evaluate_traffic_light(instrument, reference_date=reference)
        assert light["code"] == code

    instrument.status = "В ремонте"
    instrument.next_verification_date = reference + timedelta(days=180)
    repair = MetrologyService.evaluate_traffic_light(instrument, reference_date=reference)
    assert repair["code"] == "GRAY_UNAVAILABLE"

    instrument.status = "Исправен"
    instrument.next_verification_date = None
    with pytest.raises(ValueError):
        MetrologyService.evaluate_traffic_light(instrument, reference_date=reference)


def test_dynamic_mpe_and_leap_year(lab: Laboratory) -> None:
    """Високосный шаг МПИ и внеочередная поверка при снятии с длительного хранения."""
    service = MetrologyService(lab.session)
    leap = date(2024, 2, 29)
    assert service.calculate_next_verification_date(
        leap,
        base_mpe_months=12,
        operation_mode="Эксплуатация",
    ) == date(2025, 2, 28)
    assert service.calculate_next_verification_date(
        leap,
        base_mpe_months=12,
        operation_mode="Длительное хранение (НЗ)",
        model_multiplier=2.0,
    ) == date(2026, 2, 28)

    reference = lab.reference
    equipment = lab.make_equipment(operation_mode="Длительное хранение (НЗ)")
    last_verification = date(2025, 6, 1)
    stored_next = date(2027, 6, 1)
    instrument = lab.make_instrument(
        equipment=equipment,
        placement_type="Бортовое СИ",
        status="На длительном хранении",
        last_verification_date=last_verification,
        next_verification_date=stored_next,
    )
    assert instrument.next_verification_date > reference

    service.change_equipment_operation_mode(
        equipment.id,
        "Эксплуатация",
        lab.users["CHIEF_METROLOGIST"],
        reason="Снятие с неприкосновенного запаса для проверки МПИ.",
        reference_date=reference,
    )
    lab.session.refresh(instrument)
    assert instrument.next_verification_date <= reference
    assert instrument.status == "Ожидает поверки"


def test_combat_readiness_and_hot_swap(lab: Laboratory) -> None:
    """Просроченное бортовое СИ снимает боеготовность; замена со склада её возвращает."""
    reference = lab.reference
    service = MetrologyService(lab.session)
    equipment = lab.make_equipment(operation_mode="Эксплуатация")
    faulty = lab.make_instrument(
        equipment=equipment,
        placement_type="Бортовое СИ",
        status="Исправен",
        next_verification_date=reference - timedelta(days=1),
    )
    replacement = lab.make_instrument(
        placement_type="Обменный фонд (Склад)",
        equipment=None,
        status="Исправен",
        next_verification_date=reference + timedelta(days=200),
        serial_number="ЗИП-В7-38-0001",
    )
    before = service.evaluate_equipment_combat_readiness(equipment.id, reference_date=reference)
    assert before["is_combat_ready"] is False
    candidates = service.find_replacement_candidates(faulty.id, reference_date=reference)
    assert candidates
    assert any(item.id == replacement.id for item in candidates)

    service.perform_hot_swap(
        faulty.id,
        replacement.id,
        target_status="Отправлен на поверку",
        reason="Восстановление боеготовности из обменного фонда.",
        current_user=lab.users["CHIEF_METROLOGIST"],
        reference_date=reference,
    )
    after = service.evaluate_equipment_combat_readiness(equipment.id, reference_date=reference)
    assert after["is_combat_ready"] is True

    logs = list(
        lab.session.scalars(
            select(MaintenanceLog).where(MaintenanceLog.event_type == "Горячая замена из ЗИП")
        ).all()
    )
    touched = {row.instrument_id for row in logs}
    assert faulty.id in touched
    assert replacement.id in touched
    lab.session.refresh(faulty)
    assert faulty.equipment_id is not None
    assert faulty.equipment_id == equipment.id


def test_invalid_verification_dates_rejected(lab: Laboratory) -> None:
    """Дата поверки в будущем и дата раньше предыдущей поверки отклоняются."""
    reference = lab.reference
    instrument = lab.make_instrument(
        placement_type="Лаборатория",
        equipment=None,
        status="Исправен",
        last_verification_date=date(2026, 3, 1),
        next_verification_date=date(2027, 3, 1),
    )
    service = MetrologyService(lab.session)
    chief = lab.users["CHIEF_METROLOGIST"]
    with pytest.raises(ValueError, match="будущем"):
        service.record_verification(
            instrument.id,
            verification_date=reference + timedelta(days=1),
            result="Годен",
            certificate_number="СВ-БУДУЩЕЕ",
            verification_organ="Лаборатория части",
            current_user=chief,
            reference_date=reference,
        )
    with pytest.raises(ValueError, match="раньше предыдущей"):
        service.record_verification(
            instrument.id,
            verification_date=date(2026, 2, 28),
            result="Годен",
            certificate_number="СВ-РАНЬШЕ",
            verification_organ="Лаборатория части",
            current_user=chief,
            reference_date=reference,
        )


def test_rbac_restrictions(lab: Laboratory) -> None:
    """Командир подразделения не поверяет и не списывает СИ; отказ пишется в журнал."""
    instrument = lab.make_instrument(placement_type="Лаборатория", equipment=None)
    service = MetrologyService(lab.session)
    officer = lab.users["UNIT_OFFICER"]
    assert officer.unit_id is not None
    with pytest.raises(PermissionError):
        service.record_verification(
            instrument.id,
            verification_date=lab.reference,
            result="Годен",
            certificate_number="СВ-ОТКАЗ",
            verification_organ="Лаборатория части",
            current_user=officer,
            reference_date=lab.reference,
        )
    with pytest.raises(PermissionError):
        service.write_off_instrument(
            instrument.id,
            officer,
            reason="Попытка списания командиром подразделения.",
            reference_date=lab.reference,
        )
    denied = lab.session.scalar(
        select(func.count()).select_from(AuditLog).where(AuditLog.action == "ACCESS_DENIED")
    )
    assert denied is not None and denied >= 1


def test_audit_log_immutability_and_hash_chain(lab: Laboratory) -> None:
    """ORM и сырой SQL не меняют журнал; честная хэш-цепочка остаётся целой."""
    entry = log_audit_event(
        lab.session,
        lab.users["CHIEF_METROLOGIST"],
        "CREATE",
        "instruments",
        "probe",
        None,
        {"event": "проверка неизменяемости журнала"},
    )
    lab.session.commit()
    entry_id = entry.id
    stored_hash = entry.integrity_hash

    entry.username_snapshot = "tamper"
    with pytest.raises(PermissionError):
        lab.session.flush()
    lab.session.rollback()

    with pytest.raises(_DRIVER_ERRORS):
        lab.session.execute(
            text("UPDATE audit_logs SET username_snapshot = 'tamper' WHERE id = :id"),
            {"id": entry_id},
        )
    lab.session.rollback()

    with pytest.raises(_DRIVER_ERRORS):
        lab.session.execute(text("DELETE FROM audit_logs WHERE id = :id"), {"id": entry_id})
    lab.session.rollback()

    kept = lab.session.get(AuditLog, entry_id)
    assert kept is not None
    assert kept.integrity_hash == stored_hash
    assert kept.username_snapshot != "tamper"
    valid, _message = SecurityService().verify_audit_log_chain()
    assert valid is True


def test_encrypted_sync_container_tamper_detection(lab: Laboratory, tmp_path) -> None:
    """Порча байта контейнера .msync и чужая парольная фраза дают ValueError."""
    lab.make_instrument(placement_type="Лаборатория", equipment=None)
    lab.session.commit()
    container = tmp_path / "exchange.msync"
    passphrase = "Sync-Test-2026!"
    sync = SyncService(lab.session)
    chief = lab.users["CHIEF_METROLOGIST"]
    sync.export_sync_container(None, container, passphrase, chief)

    with pytest.raises(ValueError, match="криптографическ"):
        sync.import_sync_container(container, "другая-фраза", chief)

    payload = bytearray(container.read_bytes())
    flipped = False
    for index in range(len(payload) - 2, 0, -1):
        if payload[index] not in (10, 13):
            payload[index] ^= 0x01
            flipped = True
            break
    assert flipped
    container.write_bytes(payload)
    with pytest.raises(ValueError, match="криптографическ"):
        sync.import_sync_container(container, passphrase, chief)
