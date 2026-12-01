"""Корпоративные стили и раскраска светофора метролога для PyQt6."""

from __future__ import annotations

from src.services.metrology_service import TRAFFIC_LIGHTS

APP_STYLESHEET = """
QMainWindow, QDialog {
    background-color: #F4F6F7;
}
QGroupBox {
    font-weight: bold;
    border: 1px solid #BDC3C7;
    border-radius: 4px;
    margin-top: 10px;
    padding-top: 8px;
}
QGroupBox::title {
    subcontrol-origin: margin;
    left: 10px;
    padding: 0 4px;
    color: #2C3E50;
}
QLineEdit, QComboBox, QSpinBox, QDateEdit, QTextEdit, QPlainTextEdit {
    border: 1px solid #BDC3C7;
    border-radius: 3px;
    padding: 4px 6px;
    background: #FFFFFF;
    selection-background-color: #5DADE2;
}
QPushButton {
    background-color: #34495E;
    color: #FFFFFF;
    border: none;
    border-radius: 4px;
    padding: 6px 14px;
    min-height: 24px;
}
QPushButton:hover { background-color: #2C3E50; }
QPushButton:disabled {
    background-color: #D5D8DC;
    color: #7F8C8D;
}
QPushButton#primaryButton {
    background-color: #2874A6;
}
QPushButton#dangerButton {
    background-color: #943126;
}
QTabWidget::pane {
    border: 1px solid #BDC3C7;
    background: #FFFFFF;
}
QTabBar::tab {
    background: #E5E8E8;
    border: 1px solid #BDC3C7;
    padding: 8px 16px;
    margin-right: 2px;
}
QTabBar::tab:selected {
    background: #FFFFFF;
    border-bottom-color: #FFFFFF;
    font-weight: bold;
}
QTableWidget {
    gridline-color: #D5D8DC;
    background: #FFFFFF;
    alternate-background-color: #FAFBFC;
    selection-background-color: #AED6F1;
    selection-color: #1B2631;
}
QHeaderView::section {
    background-color: #EAEDED;
    padding: 6px;
    border: 1px solid #D5D8DC;
    font-weight: bold;
}
QTreeWidget {
    border: 1px solid #BDC3C7;
    background: #FFFFFF;
}
QStatusBar {
    background: #2C3E50;
    color: #ECF0F1;
}
QStatusBar QLabel {
    color: #ECF0F1;
    padding: 0 6px;
}
"""

TRAFFIC_TEXT_COLORS: dict[str, str] = {
    "RED": "#922B21",
    "YELLOW": "#7D6608",
    "BLUE": "#1B4F72",
    "GREEN": "#186A3B",
    "GRAY_UNAVAILABLE": "#566573",
}

CARD_COLORS: dict[str, str] = {
    "RED": "#E74C3C",
    "YELLOW": "#F4D03F",
    "BLUE": "#3498DB",
    "GREEN": "#27AE60",
    "COMBAT": "#8E44AD",
}


def traffic_row_style(code: str) -> str:
    """Возвращает CSS для строки таблицы по коду светофора."""
    base = TRAFFIC_LIGHTS.get(code, TRAFFIC_LIGHTS["GREEN"])
    fg = TRAFFIC_TEXT_COLORS.get(code, "#2C3E50")
    font_style = "font-style: italic;" if code == "GRAY_UNAVAILABLE" else ""
    weight = "font-weight: bold;" if code == "RED" else ""
    return (
        f"background-color: {base['color']}; color: {fg}; {font_style} {weight}"
    )


def traffic_badge_style(code: str) -> str:
    """Бейдж статуса в ячейке таблицы."""
    base = TRAFFIC_LIGHTS.get(code, TRAFFIC_LIGHTS["GREEN"])
    fg = TRAFFIC_TEXT_COLORS.get(code, "#2C3E50")
    return (
        f"background-color: {base['color']}; color: {fg}; "
        "padding: 2px 6px; border-radius: 3px; border: 1px solid #BDC3C7;"
    )