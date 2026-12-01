#!/usr/bin/env python
"""Проверка модуля отчётности (шаг 4): генерация всех документов и валидация файлов."""

from __future__ import annotations

import shutil
import sys
from pathlib import Path

from docx import Document
from openpyxl import load_workbook

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.config import BASE_DIR
from src.dal.database import SessionLocal
from src.dal.models import Instrument
from src.dal.repositories import UnitRepository, UserRepository
from src.services.report_service import ReportService, docx_has_unprocessed_tags
from src.services.template_builder import TEMPLATES_DIR, ensure_templates
from sqlalchemy import select

OUTPUT_DIR = BASE_DIR / "output" / "test_reports"


def _check_file(path: Path) -> list[str]:
    errors: list[str] = []
    if not path.is_file():
        errors.append(f"Файл не создан: {path}")
        return errors
    if path.stat().st_size == 0:
        errors.append(f"Нулевой размер: {path}")
        return errors
    suffix = path.suffix.lower()
    if suffix == ".docx":
        try:
            Document(str(path))
        except Exception as exc:
            errors.append(f"docx не открывается ({path.name}): {exc}")
        tags = docx_has_unprocessed_tags(path)
        if tags:
            errors.append(f"Необработанные теги в {path.name}: {tags[:3]}")
    elif suffix == ".xlsx":
        try:
            book = load_workbook(path, read_only=True)
            book.close()
        except Exception as exc:
            errors.append(f"xlsx не открывается ({path.name}): {exc}")
    return errors


def _find_lab_instrument(session) -> int:
    stmt = select(Instrument).where(Instrument.status.in_(("В ремонте", "Забракован")))
    instrument = session.scalars(stmt).first()
    if instrument is None:
        raise RuntimeError("В базе нет лабораторного СИ в ремонте/браке для акта списания.")
    return instrument.id


def main() -> int:
    if OUTPUT_DIR.exists():
        shutil.rmtree(OUTPUT_DIR)
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    if TEMPLATES_DIR.exists():
        shutil.rmtree(TEMPLATES_DIR)
    ensure_templates(TEMPLATES_DIR)

    session = SessionLocal()
    try:
        admin = UserRepository(session).get_by_username("admin_ms")
        if admin is None:
            print("Пользователь admin_ms не найден. Выполните seed.")
            return 1
        zrd = UnitRepository(session).get_by_code("VU-54321-ZRD-1")
        if zrd is None:
            print("Подразделение VU-54321-ZRD-1 не найдено.")
            return 1
        instrument_id = _find_lab_instrument(session)
    finally:
        session.close()

    report = ReportService()
    created: list[Path] = []

    plan_docx, plan_xlsx = report.generate_annual_verification_plan(
        2027,
        output_dir=OUTPUT_DIR,
        current_user=admin,
    )
    created.extend([Path(plan_docx), Path(plan_xlsx)])

    ppl_docx = report.generate_ppl_request(
        output_dir=OUTPUT_DIR,
        current_user=admin,
        days_ahead=60,
    )
    created.append(Path(ppl_docx))

    extract_docx, extract_xlsx = report.generate_unit_journal_extract(
        zrd.id,
        output_dir=OUTPUT_DIR,
        current_user=admin,
    )
    created.extend([Path(extract_docx), Path(extract_xlsx)])

    act_docx = report.generate_writeoff_act(
        instrument_id,
        output_dir=OUTPUT_DIR,
        current_user=admin,
    )
    created.append(Path(act_docx))

    summary_docx = report.generate_summary_metrology_report(
        output_dir=OUTPUT_DIR,
        current_user=admin,
    )
    created.append(Path(summary_docx))

    errors: list[str] = []
    for path in created:
        errors.extend(_check_file(path))

    print("=== Шаг 4: проверка генерации отчётов ===")
    print(f"Каталог: {OUTPUT_DIR}")
    for path in created:
        size = path.stat().st_size if path.is_file() else 0
        print(f"  OK  {path.name}  ({size} байт)")
    if errors:
        print("\nОШИБКИ:")
        for item in errors:
            print(f"  - {item}")
        return 1
    print("\nВсе проверки пройдены.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())