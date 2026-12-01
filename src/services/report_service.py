"""Генерация регламентной и отчётной документации метрологической службы (ГОСТ В, СТБ 8003).

Форматы: docxtpl (``.docx``) и openpyxl (``.xlsx``). Шаблоны Word создаются
``template_builder`` при отсутствии. Доступ — по матрице RBAC SecurityService.
"""

from __future__ import annotations

import io
import re
from collections import Counter
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

from docx import Document
from matplotlib.figure import Figure
from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from sqlalchemy.orm import Session

from src.config import (
    CHIEF_METROLOGIST_NAME,
    CHIEF_METROLOGIST_RANK,
    COMMANDER_NAME,
    COMMANDER_RANK,
    MILITARY_UNIT_NAME,
    MILITARY_UNIT_NUMBER,
    REPORTS_OUTPUT_DIR,
    VERIFICATION_ORGANS,
)
from src.dal.database import SessionLocal
from src.dal.models import Instrument, User
from src.dal.repositories import (
    InstrumentRepository,
    MaintenanceLogRepository,
    MilitaryEquipmentRepository,
    UnitRepository,
    UserRepository,
    VerificationLogRepository,
)
from src.services.metrology_service import MetrologyService, TRAFFIC_LIGHTS
from src.services.security_service import (
    PERM_REPORTS,
    PERM_UNIT_EXTRACT,
    PERM_WRITE_OFF,
    SecurityService,
    log_audit_event,
)
from src.services.report_docx_builder import (
    save_annual_plan,
    save_ppl_request,
    save_summary_report,
    save_unit_extract,
    save_writeoff_act,
)
from src.services.template_builder import ensure_templates

MONTHS_RU: tuple[str, ...] = (
    "январь",
    "февраль",
    "март",
    "апрель",
    "май",
    "июнь",
    "июль",
    "август",
    "сентябрь",
    "октябрь",
    "ноябрь",
    "декабрь",
)

PPL_ORGAN = "Выездная ППЛ"
STATUS_STORAGE = "На длительном хранении"

_THIN = Side(style="thin", color="000000")
_CELL_BORDER = Border(left=_THIN, right=_THIN, top=_THIN, bottom=_THIN)
_HEADER_FILL = PatternFill("solid", fgColor="D9E1F2")
_TRAFFIC_FILLS: dict[str, PatternFill] = {
    code: PatternFill("solid", fgColor=style["color"].lstrip("#"))
    for code, style in TRAFFIC_LIGHTS.items()
}


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _fmt_date(value: date | None) -> str:
    if value is None:
        return "—"
    return value.strftime("%d.%m.%Y")


def _month_quarter_label(value: date) -> str:
    month = MONTHS_RU[value.month - 1]
    quarter = (value.month - 1) // 3 + 1
    return f"{month} / {quarter} кв."


def _approval_context(reference: date | None = None) -> dict[str, str]:
    ref = reference or date.today()
    return {
        "military_unit_label": MILITARY_UNIT_NAME,
        "military_unit_number": MILITARY_UNIT_NUMBER,
        "commander_rank": COMMANDER_RANK,
        "commander_name": COMMANDER_NAME,
        "chief_rank": CHIEF_METROLOGIST_RANK,
        "chief_name": CHIEF_METROLOGIST_NAME,
        "approval_year": str(ref.year),
        "generated_on": _fmt_date(ref),
    }


def _resolve_output_dir(output_dir: Path | str | None) -> Path:
    if output_dir is None:
        path = REPORTS_OUTPUT_DIR
    else:
        path = Path(output_dir)
    path.mkdir(parents=True, exist_ok=True)
    return path


def _latest_certificate(session: Session, instrument_id: int) -> str:
    logs = VerificationLogRepository(session).list_for_instrument(instrument_id)
    if not logs:
        return "—"
    latest = max(logs, key=lambda item: (item.verification_date, item.id))
    return latest.certificate_or_stamp_number


def _placement_label(instrument: Instrument) -> str:
    unit_name = instrument.unit.name if instrument.unit else "—"
    if instrument.equipment is not None:
        eq = instrument.equipment
        return (
            f"{unit_name}; {eq.name} (шасси {eq.serial_or_chassis_number}), "
            f"{instrument.placement_type}"
        )
    return f"{unit_name}; {instrument.placement_type}"


def _mpi_mode_label(instrument: Instrument) -> str:
    model = instrument.model
    base = model.base_mpe_months
    if instrument.equipment is not None:
        mode = instrument.equipment.operation_mode
        if mode == "Длительное хранение (НЗ)":
            k = model.storage_mpe_multiplier
            months = round(base * k)
            return f"{months} мес. / {mode}"
        return f"{base} мес. / {mode}"
    return f"{base} мес."


def _excel_style_header(ws, row: int, ncol: int) -> None:
    for col in range(1, ncol + 1):
        cell = ws.cell(row=row, column=col)
        cell.font = Font(name="Times New Roman", bold=True, size=10)
        cell.fill = _HEADER_FILL
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        cell.border = _CELL_BORDER


def _excel_style_body(
    ws,
    row: int,
    ncol: int,
    *,
    traffic_code: str | None = None,
) -> None:
    fill = _TRAFFIC_FILLS.get(traffic_code or "", PatternFill())
    use_fill = traffic_code in _TRAFFIC_FILLS
    for col in range(1, ncol + 1):
        cell = ws.cell(row=row, column=col)
        cell.font = Font(name="Times New Roman", size=10)
        cell.alignment = Alignment(vertical="top", wrap_text=True)
        cell.border = _CELL_BORDER
        if use_fill:
            cell.fill = fill


def _excel_autofit(ws, ncol: int, *, max_width: int = 48) -> None:
    for col in range(1, ncol + 1):
        letter = get_column_letter(col)
        max_len = 8
        for row in ws.iter_rows(min_col=col, max_col=col):
            for cell in row:
                if cell.value is not None:
                    max_len = max(max_len, min(max_width, len(str(cell.value)) + 2))
        ws.column_dimensions[letter].width = max_len


def _traffic_bucket_table1(code: str, status: str) -> str:
    """Классификация строки для таблицы 1 сводного отчёта (без двойного счёта)."""
    if code == "GRAY_UNAVAILABLE":
        return "gray"
    if code == "RED":
        return "red"
    if code == "YELLOW":
        return "yellow"
    if status == STATUS_STORAGE and code in {"BLUE", "GREEN"}:
        return "storage"
    if code in {"BLUE", "GREEN"}:
        return "serviceable"
    return "other"


def _summary_chart_png(instruments: list[Instrument], reference: date) -> bytes:
    """Столбчатая диаграмма распределения светофора (matplotlib без pyplot)."""
    counts = {code: 0 for code in TRAFFIC_LIGHTS}
    metro = MetrologyService()
    for instrument in instruments:
        code = str(metro.evaluate_traffic_light(instrument, reference)["code"])
        counts[code] = counts.get(code, 0) + 1
    labels = ["Серые", "Красные", "Жёлтые", "Синие", "Зелёные"]
    keys = ["GRAY_UNAVAILABLE", "RED", "YELLOW", "BLUE", "GREEN"]
    values = [counts[k] for k in keys]
    colors = [TRAFFIC_LIGHTS[k]["color"] for k in keys]
    figure = Figure(figsize=(6.4, 3.2), dpi=120)
    axis = figure.add_subplot(111)
    axis.bar(labels, values, color=colors, edgecolor="#333333")
    axis.set_title("Распределение СИ по светофору метролога", fontsize=10)
    axis.set_ylabel("Количество")
    figure.tight_layout()
    buffer = io.BytesIO()
    figure.savefig(buffer, format="png")
    buffer.seek(0)
    return buffer.getvalue()


class ReportService:
    """Формирование пяти уставных документов метрологической службы."""

    def __init__(self, session: Session | None = None, templates_dir: Path | None = None) -> None:
        self._external_session = session
        self.templates_dir = ensure_templates(templates_dir)

    def _call(self, operation, *, write: bool = True):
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

    def _actor(self, session: Session, user: User) -> User:
        if user is None or getattr(user, "id", None) is None:
            raise PermissionError("Операция доступна только аутентифицированному пользователю.")
        actor = UserRepository(session).get_with_role(int(user.id))
        if actor is None or not actor.is_active:
            raise PermissionError("Учётная запись не найдена или заблокирована.")
        return actor

    def _require_reports(self, session: Session, actor: User, unit_id: int | None, operation: str) -> None:
        security = SecurityService(session)
        security.require_permission(actor, PERM_REPORTS, unit_id, operation=operation)

    def _require_unit_extract(self, session: Session, actor: User, unit_id: int, operation: str) -> None:
        security = SecurityService(session)
        security.require_permission(actor, PERM_UNIT_EXTRACT, unit_id, operation=operation)

    def _require_write_off(self, session: Session, actor: User, unit_id: int, operation: str) -> None:
        security = SecurityService(session)
        security.require_permission(actor, PERM_WRITE_OFF, unit_id, operation=operation)

    def _log_report(
        self,
        session: Session,
        actor: User,
        report_kind: str,
        path: str,
        *,
        extra: dict[str, object] | None = None,
    ) -> None:
        payload: dict[str, object] = {"report_kind": report_kind, "path": path}
        if extra:
            payload.update(extra)
        log_audit_event(
            session,
            actor,
            "CREATE",
            "reports",
            report_kind,
            new_values=payload,
        )

    _SCHEDULE_HEADERS: tuple[str, ...] = (
        "№ п/п",
        "Наименование и тип (индекс) СИ",
        "Заводской номер",
        "Подразделение и образец ВВСТ",
        "Вид измерений",
        "МПИ (мес.) / Режим",
        "Дата последней поверки",
        "План (мес./кв.)",
        "Орган поверки",
        "Примечание (светофор)",
    )

    def _select_schedule_instruments(
        self,
        session: Session,
        year: int,
        unit_ids: list[int] | None,
        reference: date,
    ) -> list[Instrument]:
        instruments = InstrumentRepository(session).list_filtered(unit_ids=unit_ids)
        selected: list[Instrument] = []
        metro = MetrologyService()
        year_start = date(year, 1, 1)
        year_end = date(year, 12, 31)
        for instrument in instruments:
            nxt = instrument.next_verification_date
            code = str(metro.evaluate_traffic_light(instrument, reference)["code"])
            if code == "RED" or year_start <= nxt <= year_end:
                selected.append(instrument)
        selected.sort(key=lambda item: (item.next_verification_date, item.id))
        return selected

    def _schedule_rows(
        self,
        session: Session,
        instruments: list[Instrument],
        reference: date,
    ) -> list[dict[str, str]]:
        metro = MetrologyService()
        rows: list[dict[str, str]] = []
        for idx, instrument in enumerate(instruments, start=1):
            light = metro.evaluate_traffic_light(instrument, reference)
            model = instrument.model
            rows.append(
                {
                    "num": str(idx),
                    "instrument_name": f"{model.name} ({model.index_code})",
                    "serial_number": instrument.serial_number,
                    "placement": _placement_label(instrument),
                    "measurement_type": model.measurement_type.name,
                    "mpi_mode": _mpi_mode_label(instrument),
                    "last_verification": _fmt_date(instrument.last_verification_date),
                    "planned_period": _month_quarter_label(instrument.next_verification_date),
                    "verification_organ": model.default_verification_organ,
                    "traffic_note": f"{light['label']} ({light['code']})",
                    "_traffic_code": str(light["code"]),
                }
            )
        return rows

    def _write_schedule_xlsx(self, path: Path, rows: list[dict[str, str]], year: int) -> str:
        wb = Workbook()
        ws = wb.active
        ws.title = f"План {year}"
        headers = [
            "№ п/п",
            "Наименование и тип (индекс) СИ",
            "Заводской номер",
            "Подразделение и образец ВВСТ",
            "Вид измерений",
            "МПИ (мес.) / Режим",
            "Дата последней поверки",
            "План (мес./кв.)",
            "Орган поверки",
            "Примечание",
        ]
        ncol = len(headers)
        for col, title in enumerate(headers, start=1):
            ws.cell(row=1, column=col, value=title)
        _excel_style_header(ws, 1, ncol)
        ws.freeze_panes = "A2"
        for r_idx, row in enumerate(rows, start=2):
            values = [
                row["num"],
                row["instrument_name"],
                row["serial_number"],
                row["placement"],
                row["measurement_type"],
                row["mpi_mode"],
                row["last_verification"],
                row["planned_period"],
                row["verification_organ"],
                row["traffic_note"],
            ]
            for col, value in enumerate(values, start=1):
                ws.cell(row=r_idx, column=col, value=value)
            code = row.get("_traffic_code")
            _excel_style_body(ws, r_idx, ncol, traffic_code=str(code) if code else None)
        _excel_autofit(ws, ncol)
        wb.save(path)
        return str(path.resolve())

    def generate_annual_verification_plan(
        self,
        year: int,
        output_dir: Path | str | None = None,
        current_user: User | None = None,
        unit_id: int | None = None,
    ) -> tuple[str, str]:
        """План-график поверки на год: docx и xlsx с просроченными СИ."""

        def _op(session: Session) -> tuple[str, str]:
            actor = self._actor(session, current_user)  # type: ignore[arg-type]
            self._require_reports(session, actor, unit_id, "generate_annual_verification_plan")
            unit_ids = None if unit_id is None else UnitRepository(session).subtree_ids(unit_id)
            reference = date.today()
            instruments = self._select_schedule_instruments(session, year, unit_ids, reference)
            rows = self._schedule_rows(session, instruments, reference)
            public_rows = [{k: v for k, v in row.items() if not k.startswith("_")} for row in rows]
            month_counts = Counter(MONTHS_RU[item.next_verification_date.month - 1] for item in instruments)
            organ_counts = Counter(item.model.default_verification_organ for item in instruments)
            out_dir = _resolve_output_dir(output_dir)
            stem = f"План-график_поверки_на_{year}_год"
            docx_path = out_dir / f"{stem}.docx"
            xlsx_path = out_dir / f"{stem}.xlsx"
            month_summary = "; ".join(f"{m}: {c}" for m, c in sorted(month_counts.items())) or "—"
            organ_summary = "; ".join(f"{o}: {c}" for o, c in organ_counts.items()) or "—"
            context = {
                **_approval_context(reference),
                "plan_year": str(year),
                "rows": public_rows,
                "month_summary": month_summary,
                "organ_summary": organ_summary,
            }
            save_annual_plan(docx_path, context, self._SCHEDULE_HEADERS, public_rows)
            docx = str(docx_path.resolve())
            xlsx = self._write_schedule_xlsx(xlsx_path, rows, year)
            self._log_report(
                session,
                actor,
                "annual_verification_plan",
                docx,
                extra={"year": year, "unit_id": unit_id, "xlsx": xlsx},
            )
            return docx, xlsx

        return self._call(_op)  # type: ignore[return-value]

    def generate_annual_verification_schedule(
        self,
        year: int,
        unit_id: int | None = None,
        *,
        output_dir: Path | str | None = None,
        current_user: User | None = None,
    ) -> tuple[str, str]:
        """Совместимость с контрактом IMPLEMENTATION_PLAN (шаг 4)."""
        if current_user is None:
            raise PermissionError("Операция доступна только аутентифицированному пользователю.")
        return self.generate_annual_verification_plan(
            year,
            output_dir=output_dir or REPORTS_OUTPUT_DIR,
            current_user=current_user,
            unit_id=unit_id,
        )

    def generate_ppl_request(
        self,
        output_dir: Path | str | None = None,
        current_user: User | None = None,
        days_ahead: int = 60,
    ) -> str:
        """Заявка на выездную ППЛ: СИ с органом «Выездная ППЛ» в горизонте срока."""

        def _op(session: Session) -> str:
            actor = self._actor(session, current_user)  # type: ignore[arg-type]
            self._require_reports(session, actor, None, "generate_ppl_request")
            reference = date.today()
            horizon = reference.toordinal() + days_ahead
            instruments = InstrumentRepository(session).list_filtered()
            metro = MetrologyService()
            selected: list[Instrument] = []
            for instrument in instruments:
                if instrument.model.default_verification_organ != PPL_ORGAN:
                    continue
                nxt = instrument.next_verification_date
                if nxt.toordinal() <= horizon:
                    selected.append(instrument)
            selected.sort(
                key=lambda item: (
                    item.model.measurement_type.name,
                    item.unit.name,
                    item.next_verification_date,
                )
            )
            rows: list[dict[str, str]] = []
            for idx, instrument in enumerate(selected, start=1):
                light = metro.evaluate_traffic_light(instrument, reference)
                rows.append(
                    {
                        "num": str(idx),
                        "measurement_type": instrument.model.measurement_type.name,
                        "unit_name": instrument.unit.name,
                        "model_name": f"{instrument.model.name} ({instrument.model.index_code})",
                        "serial_number": instrument.serial_number,
                        "next_verification": _fmt_date(instrument.next_verification_date),
                        "traffic_note": str(light["label"]),
                    }
                )
            out_dir = _resolve_output_dir(output_dir)
            path = out_dir / f"Заявка_на_ППЛ_{reference.strftime('%Y%m%d')}.docx"
            context = {
                **_approval_context(reference),
                "horizon_days": str(days_ahead),
                "rows": rows,
                "total_count": str(len(rows)),
            }
            save_ppl_request(path, context, rows)
            docx = str(path.resolve())
            self._log_report(session, actor, "ppl_request", docx, extra={"days_ahead": days_ahead})
            return docx

        return self._call(_op)  # type: ignore[return-value]

    def generate_unit_journal_extract(
        self,
        unit_id: int,
        output_dir: Path | str | None = None,
        current_user: User | None = None,
    ) -> tuple[str, str]:
        """Выписка из журнала учёта СИ по подразделению и дочерним узлам."""

        def _op(session: Session) -> tuple[str, str]:
            actor = self._actor(session, current_user)  # type: ignore[arg-type]
            unit = UnitRepository(session).require(unit_id)
            self._require_unit_extract(session, actor, unit_id, "generate_unit_journal_extract")
            unit_ids = UnitRepository(session).subtree_ids(unit_id)
            reference = date.today()
            instruments = InstrumentRepository(session).list_filtered(unit_ids=unit_ids)
            equipment_repo = MilitaryEquipmentRepository(session)
            metro = MetrologyService(session)
            readiness_cache: dict[int, dict[str, object]] = {}
            rows: list[dict[str, str]] = []
            for idx, instrument in enumerate(instruments, start=1):
                eq_label = "—"
                combat_ready = "—"
                if instrument.equipment_id is not None:
                    eq = instrument.equipment or equipment_repo.get(instrument.equipment_id)
                    if eq is not None:
                        eq_label = f"{eq.name} ({eq.serial_or_chassis_number})"
                        if eq.id not in readiness_cache:
                            readiness_cache[eq.id] = metro.evaluate_equipment_combat_readiness(
                                eq.id,
                                reference,
                                current_user=None,
                            )
                        ready = readiness_cache[eq.id]["is_combat_ready"]
                        combat_ready = "Боеготов" if ready else "Не боеготов"
                rows.append(
                    {
                        "num": str(idx),
                        "equipment": eq_label,
                        "instrument": f"{instrument.model.name} ({instrument.model.index_code})",
                        "serial_number": instrument.serial_number,
                        "category": str(instrument.value_category),
                        "manufacture_year": str(instrument.manufacture_year),
                        "certificate": _latest_certificate(session, instrument.id),
                        "status": instrument.status,
                        "next_verification": _fmt_date(instrument.next_verification_date),
                        "combat_ready": combat_ready,
                    }
                )
            out_dir = _resolve_output_dir(output_dir)
            safe_code = unit.code.replace("/", "-")
            stem = f"Выписка_СИ_{safe_code}"
            docx_path = out_dir / f"{stem}.docx"
            xlsx_path = out_dir / f"{stem}.xlsx"
            context = {
                **_approval_context(reference),
                "unit_name": unit.name,
                "unit_code": unit.code,
                "rows": rows,
            }
            save_unit_extract(docx_path, context, rows)
            docx = str(docx_path.resolve())
            xlsx = self._write_extract_xlsx(xlsx_path, rows, unit.name)
            self._log_report(
                session,
                actor,
                "unit_journal_extract",
                docx,
                extra={"unit_id": unit_id, "xlsx": xlsx},
            )
            return docx, xlsx

        return self._call(_op)  # type: ignore[return-value]

    def _write_extract_xlsx(self, path: Path, rows: list[dict[str, str]], unit_name: str) -> str:
        wb = Workbook()
        ws = wb.active
        ws.title = "Выписка"
        ws.cell(row=1, column=1, value=f"Выписка СИ — {unit_name}")
        ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=10)
        headers = [
            "№",
            "Образец ВВСТ",
            "СИ",
            "Зав. №",
            "Кат.",
            "Год",
            "Свидетельство",
            "Статус",
            "Дата поверки",
            "Боеготовность",
        ]
        ncol = len(headers)
        for col, title in enumerate(headers, start=1):
            ws.cell(row=2, column=col, value=title)
        _excel_style_header(ws, 2, ncol)
        ws.freeze_panes = "A3"
        for r_idx, row in enumerate(rows, start=3):
            values = [
                row["num"],
                row["equipment"],
                row["instrument"],
                row["serial_number"],
                row["category"],
                row["manufacture_year"],
                row["certificate"],
                row["status"],
                row["next_verification"],
                row["combat_ready"],
            ]
            for col, value in enumerate(values, start=1):
                ws.cell(row=r_idx, column=col, value=value)
            _excel_style_body(ws, r_idx, ncol)
        _excel_autofit(ws, ncol)
        wb.save(path)
        return str(path.resolve())

    def generate_writeoff_act(
        self,
        instrument_id: int,
        output_dir: Path | str | None = None,
        current_user: User | None = None,
        commission_members: list[str] | None = None,
    ) -> str:
        """Акт технического состояния СИ на списание с историей поверок и ремонта."""

        def _op(session: Session) -> str:
            actor = self._actor(session, current_user)  # type: ignore[arg-type]
            instrument = InstrumentRepository(session).require(instrument_id)
            self._require_write_off(session, actor, instrument.unit_id, "generate_writeoff_act")
            model = instrument.model
            verifications = VerificationLogRepository(session).list_for_instrument(instrument_id)
            maintenance = MaintenanceLogRepository(session).list_for_instrument(instrument_id)
            members = commission_members or [
                f"{CHIEF_METROLOGIST_RANK} {CHIEF_METROLOGIST_NAME} (председатель)",
                f"{COMMANDER_RANK} {COMMANDER_NAME}",
            ]
            reference = date.today()
            out_dir = _resolve_output_dir(output_dir)
            path = out_dir / f"Акт_списания_{model.index_code}_{instrument.serial_number}.docx"
            context = {
                **_approval_context(reference),
                "act_number": f"{reference.year}-{instrument.id}",
                "instrument_name": model.name,
                "index_code": model.index_code,
                "serial_number": instrument.serial_number,
                "inventory_number": instrument.inventory_number,
                "manufacture_year": str(instrument.manufacture_year),
                "placement": _placement_label(instrument),
                "status": instrument.status,
                "verification_rows": [
                    {
                        "date": _fmt_date(item.verification_date),
                        "result": item.result,
                        "organ": item.verification_organ,
                        "certificate": item.certificate_or_stamp_number,
                        "notes": item.notes or "—",
                    }
                    for item in verifications
                ],
                "maintenance_rows": [
                    {
                        "date": _fmt_date(item.event_date),
                        "event_type": item.event_type,
                        "description": item.description,
                        "performer": item.performed_by.full_name if item.performed_by else "—",
                    }
                    for item in maintenance
                ],
                "commission_rows": [{"member": name} for name in members],
                "commission_conclusion": (
                    "Комиссия установила непригодность средства измерений к дальнейшей "
                    "эксплуатации. Рекомендовано списание и восполнение из запаса ЗИП "
                    "в соответствии с Инструкцией о метрологическом обеспечении ВС РБ."
                ),
            }
            save_writeoff_act(path, context)
            docx = str(path.resolve())
            self._log_report(
                session,
                actor,
                "writeoff_act",
                docx,
                extra={"instrument_id": instrument_id},
            )
            return docx

        return self._call(_op)  # type: ignore[return-value]

    def _build_summary_table1(
        self,
        instruments: list[Instrument],
        reference: date,
    ) -> list[dict[str, str]]:
        metro = MetrologyService()
        buckets: dict[int, dict[str, Any]] = {}
        for instrument in instruments:
            mt = instrument.model.measurement_type
            bucket = buckets.setdefault(
                mt.id,
                {
                    "name": mt.name,
                    "total": 0,
                    "serviceable": 0,
                    "storage": 0,
                    "yellow": 0,
                    "red": 0,
                    "gray": 0,
                    "k_num": 0,
                },
            )
            bucket["total"] += 1
            code = str(metro.evaluate_traffic_light(instrument, reference)["code"])
            kind = _traffic_bucket_table1(code, instrument.status)
            if kind == "gray":
                bucket["gray"] += 1
            elif kind == "red":
                bucket["red"] += 1
            elif kind == "yellow":
                bucket["yellow"] += 1
            elif kind == "storage":
                bucket["storage"] += 1
            elif kind == "serviceable":
                bucket["serviceable"] += 1
            if code in {"GREEN", "BLUE", "YELLOW"}:
                bucket["k_num"] += 1
        rows: list[dict[str, str]] = []
        for item in sorted(buckets.values(), key=lambda x: str(x["name"])):
            total = int(item["total"])
            pct = (100.0 * int(item["k_num"]) / total) if total else 0.0
            rows.append(
                {
                    "name": str(item["name"]),
                    "total": str(total),
                    "serviceable": str(item["serviceable"]),
                    "storage": str(item["storage"]),
                    "yellow": str(item["yellow"]),
                    "red": str(item["red"]),
                    "gray": str(item["gray"]),
                    "k_tg_pct": f"{pct:.1f}",
                }
            )
        return rows

    def _build_summary_table2(self, session: Session, reference: date) -> list[dict[str, str]]:
        metro = MetrologyService(session)
        units = UnitRepository(session).list_all()
        rows: list[dict[str, str]] = []
        for unit in units:
            unit_ids = UnitRepository(session).subtree_ids(unit.id)
            instruments = InstrumentRepository(session).list_filtered(unit_ids=unit_ids)
            if not instruments:
                continue
            colors = {code: 0 for code in TRAFFIC_LIGHTS}
            for instrument in instruments:
                code = str(metro.evaluate_traffic_light(instrument, reference)["code"])
                colors[code] = colors.get(code, 0) + 1
            numerator = colors["GREEN"] + colors["BLUE"] + colors["YELLOW"]
            total = len(instruments)
            equipment = MilitaryEquipmentRepository(session).list_filtered(unit_ids)
            ready = 0
            for eq in equipment:
                blockers = metro.evaluate_equipment_combat_readiness(eq.id, current_user=None)
                if blockers["is_combat_ready"]:
                    ready += 1
            rows.append(
                {
                    "unit_name": unit.name,
                    "instruments": str(total),
                    "k_tg_pct": f"{(100.0 * numerator / total) if total else 0.0:.1f}",
                    "equipment_total": str(len(equipment)),
                    "equipment_ready": str(ready),
                    "equipment_not_ready": str(len(equipment) - ready),
                }
            )
        return rows

    def _build_summary_table3(self, instruments: list[Instrument]) -> list[dict[str, str]]:
        counts = Counter(inst.model.default_verification_organ for inst in instruments)
        total = len(instruments) or 1
        rows: list[dict[str, str]] = []
        for organ in VERIFICATION_ORGANS:
            count = counts.get(organ, 0)
            rows.append(
                {
                    "organ": organ,
                    "count": str(count),
                    "pct": f"{(100.0 * count / total):.1f}",
                }
            )
        return rows

    def generate_summary_metrology_report(
        self,
        output_dir: Path | str | None = None,
        current_user: User | None = None,
    ) -> str:
        """Сводный отчёт МС: три таблицы и диаграмма светофора."""

        def _op(session: Session) -> str:
            actor = self._actor(session, current_user)  # type: ignore[arg-type]
            self._require_reports(session, actor, None, "generate_summary_metrology_report")
            reference = date.today()
            instruments = InstrumentRepository(session).list_filtered()
            table1 = self._build_summary_table1(instruments, reference)
            table2 = self._build_summary_table2(session, reference)
            table3 = self._build_summary_table3(instruments)
            chart_bytes = _summary_chart_png(instruments, reference)
            out_dir = _resolve_output_dir(output_dir)
            path = out_dir / f"Сводный_отчёт_МО_{reference.strftime('%Y%m%d')}.docx"
            context = {
                **_approval_context(reference),
                "table1_rows": table1,
                "table2_rows": table2,
                "table3_rows": table3,
            }
            save_summary_report(path, context, chart_png=chart_bytes)
            docx = str(path.resolve())
            self._log_report(session, actor, "summary_metrology_report", docx)
            return docx

        return self._call(_op)  # type: ignore[return-value]


def docx_has_unprocessed_tags(path: Path) -> list[str]:
    """Возвращает найденные фрагменты ``{{`` или ``{%`` в тексте docx."""
    document = Document(str(path))
    hits: list[str] = []
    pattern = re.compile(r"\{\{|\{%")
    for paragraph in document.paragraphs:
        if pattern.search(paragraph.text):
            hits.append(paragraph.text)
    for table in document.tables:
        for row in table.rows:
            for cell in row.cells:
                for paragraph in cell.paragraphs:
                    if pattern.search(paragraph.text):
                        hits.append(paragraph.text)
    return hits