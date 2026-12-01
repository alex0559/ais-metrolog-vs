"""Настройки АИС «Метролог-ВС».

Пути и URL базы не зависят от текущего каталога процесса: корень проекта
вычисляется от расположения этого модуля. Коэффициенты режима эксплуатации
соответствуют формуле динамического МПИ (ГОСТ В, СТБ 8003).
"""

from __future__ import annotations

import os
from pathlib import Path

BASE_DIR: Path = Path(__file__).resolve().parents[1]

EXPORTS_DIR: Path = BASE_DIR / "exports"
BACKUPS_DIR: Path = BASE_DIR / "backups"
REPORTS_OUTPUT_DIR: Path = BASE_DIR / "reports_output"

MILITARY_UNIT_NUMBER: str = "54321"
MILITARY_UNIT_NAME: str = "войсковая часть 54321"
COMMANDER_RANK: str = "полковник"
COMMANDER_NAME: str = "А.И. Иванов"
CHIEF_METROLOGIST_RANK: str = "майор"
CHIEF_METROLOGIST_NAME: str = "А.В. Ковалёв"

# k_режима. Для длительного хранения сервис берёт множитель модели,
# если он задан; константа 2.0 — значение по умолчанию, а не второй множитель.
OPERATION_MODE_COEFFICIENTS: dict[str, float] = {
    "Эксплуатация": 1.0,
    "Боевое дежурство": 1.0,
    "Длительное хранение (НЗ)": 2.0,
}

YELLOW_THRESHOLD_DAYS: int = 30
BLUE_HORIZON_DAYS: int = 90

PLACEMENT_TYPES: tuple[str, ...] = (
    "Бортовое СИ",
    "Комплект КПА",
    "ЗИП-О",
    "ЗИП-Г",
    "Обменный фонд (Склад)",
    "Лаборатория",
)
COMBAT_PLACEMENT_TYPES: tuple[str, ...] = ("Бортовое СИ", "Комплект КПА")
MODE_RECALC_PLACEMENT_TYPES: tuple[str, ...] = ("Бортовое СИ", "Комплект КПА", "ЗИП-О")

INSTRUMENT_STATUSES: tuple[str, ...] = (
    "Исправен",
    "На боевом дежурстве",
    "На длительном хранении",
    "Ожидает поверки",
    "Отправлен на поверку",
    "В ремонте",
    "Забракован",
)
UNAVAILABLE_STATUSES: tuple[str, ...] = (
    "В ремонте",
    "Отправлен на поверку",
    "Забракован",
)

VERIFICATION_RESULTS: tuple[str, ...] = ("Годен", "Негоден (брак)")
VERIFICATION_ORGANS: tuple[str, ...] = (
    "Лаборатория части",
    "Выездная ППЛ",
    "БИТ МО РБ",
    "БелГИМ",
)
MAINTENANCE_EVENT_TYPES: tuple[str, ...] = (
    "Отказ/Дефект",
    "Отправка в ремонт",
    "Возврат из ремонта",
    "Перемещение",
    "Горячая замена из ЗИП",
    "Перевод режима ВВСТ",
    "Списание",
)
AUDIT_ACTIONS: tuple[str, ...] = (
    "LOGIN",
    "CREATE",
    "UPDATE",
    "DELETE",
    "HOT_SWAP",
    "MODE_CHANGE",
    "EXPORT_SYNC",
    "IMPORT_SYNC",
    "BACKUP",
    "ACCESS_DENIED",
)

HASH_ALGORITHM_LABEL: str = "PBKDF2-SHA256 / СТБ 34.101.31-Belt"
PBKDF2_ITERATIONS: int = int(os.environ.get("PBKDF2_ITERATIONS", "100000"))
PBKDF2_SALT_BYTES: int = int(os.environ.get("PBKDF2_SALT_BYTES", "32"))
PBKDF2_HASH_LENGTH: int = 32
DEMO_PASSWORD: str = "Military2026!"

AUDIT_IMMUTABILITY_MESSAGE: str = (
    "Модификация или удаление записей журнала безопасности (audit_logs) "
    "строго запрещены политикой ИБ!"
)
SQLITE_AUDIT_TRIGGER_MESSAGE: str = "Audit logs are immutable"


def _read_dotenv(path: Path) -> None:
    """Подхватывает пары KEY=VALUE из .env, не перезаписывая уже заданное окружение."""
    if not path.is_file():
        return
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def _resolve_database_url(raw_url: str) -> str:
    """Делает файловый SQLite-URL абсолютным относительно корня проекта.

    Строка ``sqlite:///./metrology_ais.db`` из задания сохраняется как
    значение по умолчанию в окружении, но в движок уходит абсолютный путь:
    иначе база окажется в случайном текущем каталоге запуска.
    """
    url = raw_url.strip()
    if not url:
        url = "sqlite:///./metrology_ais.db"
    prefix = "sqlite:///"
    if not url.startswith(prefix):
        return url
    location = url[len(prefix):]
    if location == ":memory:" or location.startswith("file:"):
        return url
    path = Path(location)
    if not path.is_absolute():
        path = (BASE_DIR / location).resolve()
    return prefix + path.as_posix()


def ensure_runtime_directories() -> None:
    """Создаёт каталоги выгрузки, резервных копий и отчётов."""
    for directory in (EXPORTS_DIR, BACKUPS_DIR, REPORTS_OUTPUT_DIR):
        directory.mkdir(parents=True, exist_ok=True)


_read_dotenv(BASE_DIR / ".env")
DATABASE_URL: str = _resolve_database_url(os.environ.get("DATABASE_URL", ""))
ensure_runtime_directories()
