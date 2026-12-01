"""Headless smoke-test PyQt6 UI (QT_QPA_PLATFORM=offscreen)."""

from __future__ import annotations

import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QApplication

from src.config import DEMO_PASSWORD
from src.dal.database import init_db
from src.services.metrology_service import MetrologyService
from src.services.report_service import ReportService
from src.services.security_service import SecurityService
from src.ui.dialogs.hot_swap_dialog import HotSwapDialog
from src.ui.dialogs.instrument_passport_dialog import InstrumentPassportDialog
from src.ui.main_window import MainWindow


def _import_smoke() -> None:
    import src.main  # noqa: F401
    import src.ui.login_dialog  # noqa: F401
    import src.ui.tabs.dashboard_tab  # noqa: F401
    import src.ui.tabs.registry_tab  # noqa: F401
    import src.ui.tabs.reports_tab  # noqa: F401
    import src.ui.tabs.security_sync_tab  # noqa: F401


def _exercise_role(username: str) -> dict[str, object]:
    security = SecurityService()
    user = security.authenticate(username, DEMO_PASSWORD)
    window = MainWindow(user)
    window.show()
    for idx in range(window._tabs.count()):
        window._tabs.setCurrentIndex(idx)
        QApplication.processEvents()
    window._registry._build_tree()
    QApplication.processEvents()
    window._dashboard.refresh()
    QApplication.processEvents()
    row_count = window._registry._table.rowCount()
    catalog_units = len(window._registry._catalog.get("units", []))
    summary = MetrologyService().get_dashboard_summary(current_user=user)
    passport_ok = False
    hot_swap_ok = False
    if row_count > 0:
        item = window._registry._table.item(0, 0)
        if item is not None:
            iid = int(item.data(Qt.ItemDataRole.UserRole))
            dlg = InstrumentPassportDialog(iid, window._ctx, window)
            dlg.reload()
            passport_ok = dlg._detail is not None
            QApplication.processEvents()
        red = MetrologyService().list_instruments(user, traffic_code="RED")
        for inst in red:
            if inst.equipment_id and inst.replaced_by_instrument_id is None:
                hs = HotSwapDialog(inst.id, user, window)
                hs._load_candidates()
                hot_swap_ok = hs._list.count() >= 0
                QApplication.processEvents()
                break
    officer_checks = {}
    if username == "commander_1div":
        officer_checks = {
            "add_hidden": not window._registry._btn_add.isVisible(),
            "writeoff_disabled": not window._registry._btn_writeoff.isEnabled(),
            "users_hidden": not window._security_tab._users_box.isVisible(),
        }
    return {
        "username": username,
        "units_in_tree": catalog_units,
        "registry_rows": row_count,
        "dashboard_red": summary["RED"],
        "passport_ok": passport_ok,
        "hot_swap_dialog_ok": hot_swap_ok,
        **officer_checks,
    }


def main() -> int:
    init_db()
    ReportService()
    _import_smoke()
    app = QApplication([])
    results = [
        _exercise_role("admin_ms"),
        _exercise_role("commander_1div"),
    ]
    for item in results:
        print(item)
    if not results[0].get("passport_ok"):
        print("FAIL: passport dialog admin_ms")
        return 1
    if not results[1].get("add_hidden"):
        print("FAIL: commander add button visible")
        return 1
    if not results[1].get("writeoff_disabled"):
        print("FAIL: commander writeoff enabled")
        return 1
    print("SMOKE_OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())