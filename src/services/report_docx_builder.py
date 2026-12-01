"""Программная сборка регламентных .docx (python-docx, ГОСТ В).

Структура совпадает с шаблонами ``templates/``, но таблицы заполняются кодом:
это надёжнее, чем ``{%tr %}`` при дроблении XML в Word.
"""

from __future__ import annotations

import io
from pathlib import Path
from typing import Any, Sequence

from docx import Document
from docx.enum.section import WD_ORIENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt
from docx.shared import Mm


def _font(run, *, size: float = 12, bold: bool = False) -> None:
    run.font.name = "Times New Roman"
    run.font.size = Pt(size)
    run.font.bold = bold
    r_pr = run._element.get_or_add_rPr()
    r_fonts = r_pr.get_or_add_rFonts()
    for tag in ("ascii", "hAnsi", "eastAsia", "cs"):
        r_fonts.set(qn(f"w:{tag}"), "Times New Roman")


def _border(cell) -> None:
    tc_pr = cell._tc.get_or_add_tcPr()
    borders = OxmlElement("w:tcBorders")
    for edge in ("top", "left", "bottom", "right"):
        el = OxmlElement(f"w:{edge}")
        el.set(qn("w:val"), "single")
        el.set(qn("w:sz"), "4")
        el.set(qn("w:color"), "000000")
        borders.append(el)
    tc_pr.append(borders)


def _landscape(doc: Document) -> None:
    section = doc.sections[0]
    section.orientation = WD_ORIENT.LANDSCAPE
    section.page_width, section.page_height = section.page_height, section.page_width
    section.left_margin = Cm(2)
    section.right_margin = Cm(1.5)


def _approval(doc: Document, ctx: dict[str, str]) -> None:
    table = doc.add_table(rows=1, cols=1)
    cell = table.rows[0].cells[0]
    for idx, line in enumerate(
        (
            "УТВЕРЖДАЮ",
            f"Командир {ctx['military_unit_label']}",
            f"{ctx['commander_rank']} ____________ {ctx['commander_name']}",
            f"«___» _______________ {ctx['approval_year']} г.",
        )
    ):
        p = cell.paragraphs[0] if idx == 0 else cell.add_paragraph()
        p.alignment = WD_ALIGN_PARAGRAPH.RIGHT
        r = p.add_run(line)
        _font(r)
        _border(cell)
    doc.add_paragraph()


def _signature(doc: Document, ctx: dict[str, str]) -> None:
    doc.add_paragraph()
    p = doc.add_paragraph()
    r = p.add_run(
        f"Начальник метрологической службы {ctx['military_unit_label']} "
        f"{ctx['chief_rank']} _________ {ctx['chief_name']}"
    )
    _font(r)
    p2 = doc.add_paragraph()
    r2 = p2.add_run(f"Дата формирования: {ctx['generated_on']}")
    _font(r2)


def _fill_table(doc: Document, headers: Sequence[str], rows: Sequence[Sequence[str]], *, font_size: float = 10) -> None:
    table = doc.add_table(rows=1, cols=len(headers))
    for col, title in enumerate(headers):
        cell = table.rows[0].cells[col]
        p = cell.paragraphs[0]
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        r = p.add_run(title)
        _font(r, size=font_size, bold=True)
        _border(cell)
    for row in rows:
        cells = table.add_row().cells
        for col, value in enumerate(row):
            p = cells[col].paragraphs[0]
            r = p.add_run(str(value))
            _font(r, size=font_size)
            _border(cells[col])


def save_annual_plan(
    path: Path,
    ctx: dict[str, Any],
    headers: Sequence[str],
    rows: Sequence[dict[str, str]],
) -> None:
    doc = Document()
    _landscape(doc)
    _approval(doc, ctx)
    p = doc.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    r = p.add_run("ПЛАН-ГРАФИК")
    _font(r, size=14, bold=True)
    p2 = doc.add_paragraph()
    p2.alignment = WD_ALIGN_PARAGRAPH.CENTER
    r2 = p2.add_run(
        f"представления средств измерений военного назначения на поверку на {ctx['plan_year']} год"
    )
    _font(r2, size=12, bold=True)
    doc.add_paragraph()
    body = [
        [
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
        for row in rows
    ]
    _fill_table(doc, headers, body)
    doc.add_paragraph()
    p3 = doc.add_paragraph()
    _font(p3.add_run(f"Итого по месяцам: {ctx['month_summary']}"), size=12)
    p4 = doc.add_paragraph()
    _font(p4.add_run(f"Итого по органам поверки: {ctx['organ_summary']}"), size=12)
    _signature(doc, ctx)
    doc.save(path)


def save_ppl_request(path: Path, ctx: dict[str, Any], rows: Sequence[dict[str, str]]) -> None:
    doc = Document()
    _approval(doc, ctx)
    for text, bold, size in (
        ("ЗАЯВКА", True, 14),
        ("на командирование расчёта выездной подвижной поверочной лаборатории (ППЛ)", True, 12),
    ):
        p = doc.add_paragraph()
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        _font(p.add_run(text), size=size, bold=bold)
    doc.add_paragraph()
    _font(doc.add_paragraph().add_run(f"Горизонт планирования: {ctx['horizon_days']} сут."), size=12)
    _font(
        doc.add_paragraph().add_run(
            "Начальнику базы измерительной техники Министерства обороны Республики Беларусь"
        ),
        size=12,
    )
    headers = ["№", "Вид измерений", "Подразделение", "Тип СИ", "Зав. №", "Дата поверки", "Статус"]
    body = [
        [
            r["num"],
            r["measurement_type"],
            r["unit_name"],
            r["model_name"],
            r["serial_number"],
            r["next_verification"],
            r["traffic_note"],
        ]
        for r in rows
    ]
    _fill_table(doc, headers, body)
    _font(doc.add_paragraph().add_run(f"Всего приборов: {ctx['total_count']}"), size=12, bold=True)
    _signature(doc, ctx)
    doc.save(path)


def save_unit_extract(path: Path, ctx: dict[str, Any], rows: Sequence[dict[str, str]]) -> None:
    doc = Document()
    _landscape(doc)
    _approval(doc, ctx)
    for line, bold in (
        ("ВЫПИСКА", True),
        ("из книги (журнала) учёта технического состояния средств измерений", True),
        (f"Подразделение: {ctx['unit_name']} ({ctx['unit_code']})", False),
    ):
        p = doc.add_paragraph()
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        _font(p.add_run(line), size=12 if not bold else 14, bold=bold)
    headers = [
        "№",
        "Образец ВВСТ",
        "СИ (тип / индекс)",
        "Зав. №",
        "Кат.",
        "Год",
        "Свидетельство",
        "Статус",
        "Дата поверки",
        "Боеготовность ВВСТ",
    ]
    body = [
        [
            r["num"],
            r["equipment"],
            r["instrument"],
            r["serial_number"],
            r["category"],
            r["manufacture_year"],
            r["certificate"],
            r["status"],
            r["next_verification"],
            r["combat_ready"],
        ]
        for r in rows
    ]
    _fill_table(doc, headers, body)
    _signature(doc, ctx)
    doc.save(path)


def save_writeoff_act(path: Path, ctx: dict[str, Any]) -> None:
    doc = Document()
    _approval(doc, ctx)
    for line, bold in (
        (f"АКТ № {ctx['act_number']}", True),
        ("технического состояния средства измерений (на списание)", True),
    ):
        p = doc.add_paragraph()
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        _font(p.add_run(line), size=14 if bold else 12, bold=bold)
    doc.add_paragraph()
    for label, key in (
        ("Наименование:", "instrument_name"),
        ("Индекс типа СИ:", "index_code"),
        ("Заводской номер:", "serial_number"),
        ("Инвентарный номер:", "inventory_number"),
        ("Год выпуска:", "manufacture_year"),
        ("Место установки / ВВСТ:", "placement"),
        ("Текущий статус:", "status"),
    ):
        p = doc.add_paragraph()
        _font(p.add_run(f"{label} "), bold=True)
        _font(p.add_run(str(ctx[key])))
    doc.add_paragraph()
    _font(doc.add_paragraph().add_run("Журнал поверок:"), bold=True)
    _fill_table(
        doc,
        ["Дата", "Результат", "Орган", "Свидетельство", "Примечание"],
        [
            [r["date"], r["result"], r["organ"], r["certificate"], r["notes"]]
            for r in ctx["verification_rows"]
        ],
    )
    doc.add_paragraph()
    _font(doc.add_paragraph().add_run("История отказов и ремонта:"), bold=True)
    _fill_table(
        doc,
        ["Дата", "Событие", "Описание", "Исполнитель"],
        [
            [r["date"], r["event_type"], r["description"], r["performer"]]
            for r in ctx["maintenance_rows"]
        ],
    )
    doc.add_paragraph()
    _font(doc.add_paragraph().add_run("Состав комиссии:"), bold=True)
    _fill_table(doc, ["Член комиссии"], [[r["member"]] for r in ctx["commission_rows"]])
    doc.add_paragraph()
    _font(doc.add_paragraph().add_run("Заключение комиссии:"), bold=True)
    _font(doc.add_paragraph().add_run(ctx["commission_conclusion"]))
    _signature(doc, ctx)
    doc.save(path)


def save_summary_report(
    path: Path,
    ctx: dict[str, Any],
    *,
    chart_png: bytes | None,
) -> None:
    doc = Document()
    _landscape(doc)
    _approval(doc, ctx)
    for line, bold in (
        ("СВОДНЫЙ ОТЧЁТ", True),
        (f"о состоянии метрологического обеспечения {ctx['military_unit_label']}", True),
    ):
        p = doc.add_paragraph()
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        _font(p.add_run(line), size=14 if bold else 12, bold=bold)
    doc.add_paragraph()
    _font(
        doc.add_paragraph().add_run(
            "Таблица 1. Обеспеченность и техническое состояние СИ по видам измерений"
        ),
        bold=True,
    )
    h1 = [
        "Вид измерений",
        "Всего",
        "Исправны и поверены",
        "На длительном хранении",
        "≤ 30 сут.",
        "МПИ истёк",
        "В ремонте и браке",
        "K_ТГ, %",
    ]
    _fill_table(
        doc,
        h1,
        [
            [
                r["name"],
                r["total"],
                r["serviceable"],
                r["storage"],
                r["yellow"],
                r["red"],
                r["gray"],
                r["k_tg_pct"],
            ]
            for r in ctx["table1_rows"]
        ],
    )
    doc.add_paragraph()
    _font(
        doc.add_paragraph().add_run(
            "Таблица 2. Состояние метрологического обеспечения по подразделениям"
        ),
        bold=True,
    )
    h2 = [
        "Подразделение",
        "СИ всего",
        "K_ТГ, %",
        "ВВСТ всего",
        "Боеготовы",
        "Не боеготовы",
    ]
    _fill_table(
        doc,
        h2,
        [
            [
                r["unit_name"],
                r["instruments"],
                r["k_tg_pct"],
                r["equipment_total"],
                r["equipment_ready"],
                r["equipment_not_ready"],
            ]
            for r in ctx["table2_rows"]
        ],
    )
    doc.add_paragraph()
    _font(doc.add_paragraph().add_run("Таблица 3. Распределение объёмов поверки по органам"), bold=True)
    _fill_table(
        doc,
        ["Орган поверки", "Количество СИ", "Доля, %"],
        [[r["organ"], r["count"], r["pct"]] for r in ctx["table3_rows"]],
    )
    if chart_png:
        doc.add_paragraph()
        stream = io.BytesIO(chart_png)
        doc.add_picture(stream, width=Mm(140))
    _signature(doc, ctx)
    doc.save(path)