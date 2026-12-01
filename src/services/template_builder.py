"""Автогенерация шаблонов регламентных документов для docxtpl.

Шаблоны создаются программно (python-docx) с Jinja2-тегами для docxtpl,
в том числе ``{%tr for row in rows %}`` … ``{%tr endfor %}`` для строк таблиц.
При первом обращении ReportService восстанавливает недостающие файлы в ``templates/``.
"""

from __future__ import annotations

from pathlib import Path

from docx import Document
from docx.enum.section import WD_ORIENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt

from src.config import BASE_DIR

TEMPLATES_DIR: Path = BASE_DIR / "templates"

TEMPLATE_ANNUAL_PLAN: str = "annual_verification_plan.docx"
TEMPLATE_PPL_REQUEST: str = "ppl_request.docx"
TEMPLATE_UNIT_EXTRACT: str = "unit_journal_extract.docx"
TEMPLATE_WRITEOFF_ACT: str = "writeoff_act.docx"
TEMPLATE_SUMMARY_REPORT: str = "summary_metrology_report.docx"

ALL_TEMPLATES: tuple[str, ...] = (
    TEMPLATE_ANNUAL_PLAN,
    TEMPLATE_PPL_REQUEST,
    TEMPLATE_UNIT_EXTRACT,
    TEMPLATE_WRITEOFF_ACT,
    TEMPLATE_SUMMARY_REPORT,
)


def _set_run_font(run, *, size_pt: float, bold: bool = False) -> None:
    run.font.name = "Times New Roman"
    run.font.size = Pt(size_pt)
    run.font.bold = bold
    r_pr = run._element.get_or_add_rPr()
    r_fonts = r_pr.get_or_add_rFonts()
    r_fonts.set(qn("w:ascii"), "Times New Roman")
    r_fonts.set(qn("w:hAnsi"), "Times New Roman")
    r_fonts.set(qn("w:eastAsia"), "Times New Roman")
    r_fonts.set(qn("w:cs"), "Times New Roman")


def _add_text(paragraph, text: str, *, size_pt: float = 12, bold: bool = False, align=None) -> None:
    if align is not None:
        paragraph.alignment = align
    run = paragraph.add_run(text)
    _set_run_font(run, size_pt=size_pt, bold=bold)


def _cell_borders(cell) -> None:
    tc = cell._tc
    tc_pr = tc.get_or_add_tcPr()
    borders = OxmlElement("w:tcBorders")
    for edge in ("top", "left", "bottom", "right"):
        el = OxmlElement(f"w:{edge}")
        el.set(qn("w:val"), "single")
        el.set(qn("w:sz"), "4")
        el.set(qn("w:space"), "0")
        el.set(qn("w:color"), "000000")
        borders.append(el)
    tc_pr.append(borders)


def _landscape(document: Document) -> None:
    section = document.sections[0]
    section.orientation = WD_ORIENT.LANDSCAPE
    section.page_width, section.page_height = section.page_height, section.page_width
    section.left_margin = Cm(2)
    section.right_margin = Cm(1.5)
    section.top_margin = Cm(1.5)
    section.bottom_margin = Cm(1.5)


def _approval_block(document: Document, *, landscape: bool) -> None:
    table = document.add_table(rows=1, cols=1)
    table.autofit = True
    cell = table.cell(0, 0)
    cell.vertical_alignment = 0
    for line in (
        "УТВЕРЖДАЮ",
        "Командир {{ military_unit_label }}",
        "{{ commander_rank }} ____________ {{ commander_name }}",
        "«___» _______________ {{ approval_year }} г.",
    ):
        p = cell.paragraphs[0] if line == "УТВЕРЖДАЮ" else cell.add_paragraph()
        p.alignment = WD_ALIGN_PARAGRAPH.RIGHT
        _add_text(p, line, size_pt=12)
    _cell_borders(cell)
    document.add_paragraph()


def _signature_block(document: Document) -> None:
    document.add_paragraph()
    p = document.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.LEFT
    _add_text(
        p,
        "Начальник метрологической службы {{ military_unit_label }} "
        "{{ chief_rank }} _________ {{ chief_name }}",
        size_pt=12,
    )
    p2 = document.add_paragraph()
    _add_text(p2, "Дата формирования: {{ generated_on }}", size_pt=12)


def _header_row(table, labels: list[str], *, size_pt: float = 10) -> None:
    row = table.rows[0]
    for idx, label in enumerate(labels):
        cell = row.cells[idx]
        p = cell.paragraphs[0]
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        _add_text(p, label, size_pt=size_pt, bold=True)
        _cell_borders(cell)


def _data_row_tags(table, fields: list[str], *, size_pt: float = 10) -> None:
    _data_row_tags_with_loop(table, fields, "rows", size_pt=size_pt)


def _set_paragraph_plain(paragraph, text: str, *, size_pt: float = 10) -> None:
    paragraph.text = text
    for run in paragraph.runs:
        _set_run_font(run, size_pt=size_pt)


def _set_cell_plain(cell, text: str, *, size_pt: float = 10) -> None:
    """Записывает Jinja-теги одной строкой — иначе Word дробит ``{%tr %}`` по run."""
    cell.text = text
    for paragraph in cell.paragraphs:
        for run in paragraph.runs:
            _set_run_font(run, size_pt=size_pt)


def _data_row_tags_with_loop(
    table,
    fields: list[str],
    loop_name: str,
    *,
    size_pt: float = 10,
) -> None:
    row = table.add_row()
    for idx, field in enumerate(fields):
        cell = row.cells[idx]
        if idx == 0:
            text = f"{{%tr for row in {loop_name} %}}"
        elif idx == len(fields) - 1:
            text = "{%tr endfor %}"
        else:
            text = f"{{{{ {field} }}}}"
        _set_cell_plain(cell, text, size_pt=size_pt)
        _cell_borders(cell)


def _build_annual_plan(path: Path) -> None:
    doc = Document()
    _landscape(doc)
    _approval_block(doc, landscape=True)
    p = doc.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    _add_text(p, "ПЛАН-ГРАФИК", size_pt=14, bold=True)
    p2 = doc.add_paragraph()
    p2.alignment = WD_ALIGN_PARAGRAPH.CENTER
    _add_text(
        p2,
        "представления средств измерений военного назначения на поверку на {{ plan_year }} год",
        size_pt=12,
        bold=True,
    )
    doc.add_paragraph()
    headers = [
        "",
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
        "",
    ]
    table = doc.add_table(rows=1, cols=len(headers))
    _header_row(table, headers)
    _data_row_tags(
        table,
        [
            "loop",
            "row.num",
            "row.instrument_name",
            "row.serial_number",
            "row.placement",
            "row.measurement_type",
            "row.mpi_mode",
            "row.last_verification",
            "row.planned_period",
            "row.verification_organ",
            "row.traffic_note",
        ],
    )
    doc.add_paragraph()
    _add_text(doc.add_paragraph(), "Итого по месяцам: {{ month_summary }}", size_pt=12)
    doc.add_paragraph()
    _add_text(doc.add_paragraph(), "Итого по органам поверки: {{ organ_summary }}", size_pt=12)
    _signature_block(doc)
    doc.save(path)


def _build_ppl_request(path: Path) -> None:
    doc = Document()
    _approval_block(doc, landscape=False)
    p = doc.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    _add_text(p, "ЗАЯВКА", size_pt=14, bold=True)
    p2 = doc.add_paragraph()
    p2.alignment = WD_ALIGN_PARAGRAPH.CENTER
    _add_text(
        p2,
        "на командирование расчёта выездной подвижной поверочной лаборатории (ППЛ)",
        size_pt=12,
        bold=True,
    )
    doc.add_paragraph()
    _add_text(doc.add_paragraph(), "Горизонт планирования: {{ horizon_days }} сут.", size_pt=12)
    _add_text(
        doc.add_paragraph(),
        "Начальнику базы измерительной техники Министерства обороны Республики Беларусь",
        size_pt=12,
    )
    doc.add_paragraph()
    headers = ["№", "Вид измерений", "Подразделение", "Тип СИ", "Зав. №", "Дата поверки", "Статус"]
    table = doc.add_table(rows=1, cols=len(headers))
    _header_row(table, headers)
    _data_row_tags(
        table,
        [
            "row.num",
            "row.measurement_type",
            "row.unit_name",
            "row.model_name",
            "row.serial_number",
            "row.next_verification",
            "row.traffic_note",
        ],
    )
    doc.add_paragraph()
    _add_text(doc.add_paragraph(), "Всего приборов: {{ total_count }}", size_pt=12, bold=True)
    _signature_block(doc)
    doc.save(path)


def _build_unit_extract(path: Path) -> None:
    doc = Document()
    _landscape(doc)
    _approval_block(doc, landscape=True)
    p = doc.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    _add_text(p, "ВЫПИСКА", size_pt=14, bold=True)
    p2 = doc.add_paragraph()
    p2.alignment = WD_ALIGN_PARAGRAPH.CENTER
    _add_text(
        p2,
        "из книги (журнала) учёта технического состояния средств измерений",
        size_pt=12,
        bold=True,
    )
    p3 = doc.add_paragraph()
    p3.alignment = WD_ALIGN_PARAGRAPH.CENTER
    _add_text(p3, "Подразделение: {{ unit_name }} ({{ unit_code }})", size_pt=12)
    doc.add_paragraph()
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
    table = doc.add_table(rows=1, cols=len(headers))
    _header_row(table, headers)
    _data_row_tags(
        table,
        [
            "row.num",
            "row.equipment",
            "row.instrument",
            "row.serial_number",
            "row.category",
            "row.manufacture_year",
            "row.certificate",
            "row.status",
            "row.next_verification",
            "row.combat_ready",
        ],
    )
    _signature_block(doc)
    doc.save(path)


def _build_writeoff_act(path: Path) -> None:
    doc = Document()
    _approval_block(doc, landscape=False)
    p = doc.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    _add_text(
        p,
        "АКТ № {{ act_number }}",
        size_pt=14,
        bold=True,
    )
    p2 = doc.add_paragraph()
    p2.alignment = WD_ALIGN_PARAGRAPH.CENTER
    _add_text(
        p2,
        "технического состояния средства измерений (на списание)",
        size_pt=12,
        bold=True,
    )
    doc.add_paragraph()
    for label, key in (
        ("Наименование:", "{{ instrument_name }}"),
        ("Индекс типа СИ:", "{{ index_code }}"),
        ("Заводской номер:", "{{ serial_number }}"),
        ("Инвентарный номер:", "{{ inventory_number }}"),
        ("Год выпуска:", "{{ manufacture_year }}"),
        ("Место установки / ВВСТ:", "{{ placement }}"),
        ("Текущий статус:", "{{ status }}"),
    ):
        para = doc.add_paragraph()
        _add_text(para, f"{label} ", size_pt=12, bold=True)
        _add_text(para, key, size_pt=12)
    doc.add_paragraph()
    _add_text(doc.add_paragraph(), "Журнал поверок:", size_pt=12, bold=True)
    vt = doc.add_table(rows=1, cols=5)
    _header_row(vt, ["Дата", "Результат", "Орган", "Свидетельство", "Примечание"])
    _data_row_tags_with_loop(
        vt,
        [
            "row.date",
            "row.result",
            "row.organ",
            "row.certificate",
            "row.notes",
        ],
        "verification_rows",
    )
    doc.add_paragraph()
    _add_text(doc.add_paragraph(), "История отказов и ремонта:", size_pt=12, bold=True)
    mt = doc.add_table(rows=1, cols=4)
    _header_row(mt, ["Дата", "Событие", "Описание", "Исполнитель"])
    _data_row_tags_with_loop(
        mt,
        [
            "row.date",
            "row.event_type",
            "row.description",
            "row.performer",
        ],
        "maintenance_rows",
    )
    doc.add_paragraph()
    _add_text(doc.add_paragraph(), "Состав комиссии:", size_pt=12, bold=True)
    ct = doc.add_table(rows=1, cols=1)
    _header_row(ct, ["Член комиссии"])
    _data_row_tags_with_loop(ct, ["row.member"], "commission_rows")
    doc.add_paragraph()
    _add_text(doc.add_paragraph(), "Заключение комиссии:", size_pt=12, bold=True)
    _add_text(doc.add_paragraph(), "{{ commission_conclusion }}", size_pt=12)
    _signature_block(doc)
    doc.save(path)


def _build_summary_report(path: Path) -> None:
    doc = Document()
    _landscape(doc)
    _approval_block(doc, landscape=True)
    p = doc.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    _add_text(
        p,
        "СВОДНЫЙ ОТЧЁТ",
        size_pt=14,
        bold=True,
    )
    p2 = doc.add_paragraph()
    p2.alignment = WD_ALIGN_PARAGRAPH.CENTER
    _add_text(
        p2,
        "о состоянии метрологического обеспечения {{ military_unit_label }}",
        size_pt=12,
        bold=True,
    )
    doc.add_paragraph()
    _add_text(
        doc.add_paragraph(),
        "Таблица 1. Обеспеченность и техническое состояние СИ по видам измерений",
        size_pt=12,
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
    t1 = doc.add_table(rows=1, cols=len(h1))
    _header_row(t1, h1)
    _data_row_tags_with_loop(
        t1,
        [
            "row.name",
            "row.total",
            "row.serviceable",
            "row.storage",
            "row.yellow",
            "row.red",
            "row.gray",
            "row.k_tg_pct",
        ],
        "table1_rows",
    )
    doc.add_paragraph()
    _add_text(
        doc.add_paragraph(),
        "Таблица 2. Состояние метрологического обеспечения по подразделениям",
        size_pt=12,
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
    t2 = doc.add_table(rows=1, cols=len(h2))
    _header_row(t2, h2)
    _data_row_tags_with_loop(
        t2,
        [
            "row.unit_name",
            "row.instruments",
            "row.k_tg_pct",
            "row.equipment_total",
            "row.equipment_ready",
            "row.equipment_not_ready",
        ],
        "table2_rows",
    )
    doc.add_paragraph()
    _add_text(
        doc.add_paragraph(),
        "Таблица 3. Распределение объёмов поверки по органам",
        size_pt=12,
        bold=True,
    )
    h3 = ["Орган поверки", "Количество СИ", "Доля, %"]
    t3 = doc.add_table(rows=1, cols=len(h3))
    _header_row(t3, h3)
    _data_row_tags_with_loop(t3, ["row.organ", "row.count", "row.pct"], "table3_rows")
    doc.add_paragraph()
    _add_text(doc.add_paragraph(), "{% if chart %}{{ chart }}{% endif %}", size_pt=12)
    _signature_block(doc)
    doc.save(path)


_BUILDERS = {
    TEMPLATE_ANNUAL_PLAN: _build_annual_plan,
    TEMPLATE_PPL_REQUEST: _build_ppl_request,
    TEMPLATE_UNIT_EXTRACT: _build_unit_extract,
    TEMPLATE_WRITEOFF_ACT: _build_writeoff_act,
    TEMPLATE_SUMMARY_REPORT: _build_summary_report,
}


def ensure_templates(templates_dir: Path | None = None) -> Path:
    """Создаёт каталог шаблонов и недостающие ``.docx``-файлы.

    Возвращает путь к каталогу шаблонов.
    """
    directory = templates_dir or TEMPLATES_DIR
    directory.mkdir(parents=True, exist_ok=True)
    for name in ALL_TEMPLATES:
        target = directory / name
        if not target.is_file() or target.stat().st_size == 0:
            _BUILDERS[name](target)
    return directory