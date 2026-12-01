"""Изолированный SQLite для pytest: схема, триггеры журнала и минимальный справочник.

Каждый тест получает свой файл базы. Рабочий ``metrology_ais.db`` не открывается
и ``scripts/seed.py`` не вызывается. Светофор, МПИ и журнал сверяются с
границами IMPLEMENTATION_PLAN (ГОСТ В, СТБ 8003, СТБ 34.101.31).
"""

from __future__ import annotations

import tempfile
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session, sessionmaker

from src.config import HASH_ALGORITHM_LABEL
from src.dal.models import Instrument, InstrumentModel, MeasurementType, MilitaryEquipment, Role, Unit, User
from src.services.security_service import SecurityService, hash_password

TEST_PASSWORD = "TestPass123!"
REFERENCE_DATE = date(2026, 6, 15)

_ROLE_ROWS: tuple[tuple[str, str, str], ...] = (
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


def bind_test_database(url: str) -> None:
    """Переключает engine и SessionLocal на изолированный SQLite и ставит триггеры.

    Сервисы импортируют ``SessionLocal`` по имени. После замены движка те же
    имена в ``src.services`` указывают на тестовую базу, иначе проверка
    хэш-цепочки и вход открыли бы ``metrology_ais.db``.
    """
    import src.dal.database as database

    previous = getattr(database, "engine", None)
    if previous is not None:
        previous.dispose()
    engine = create_engine(
        url,
        future=True,
        echo=False,
        connect_args={"check_same_thread": False},
    )
    event.listen(engine, "connect", database._enable_sqlite_foreign_keys)
    database.engine = engine
    database.SessionLocal = sessionmaker(
        bind=engine,
        autoflush=False,
        autocommit=False,
        expire_on_commit=False,
        class_=Session,
    )
    _publish_session_factory(database.SessionLocal, engine)
    database.init_db()


def _publish_session_factory(session_local: sessionmaker[Session], engine: object) -> None:
    """Подменяет фабрику сессий в уже импортированных сервисах."""
    import src.services.metrology_service as metrology_service
    import src.services.report_service as report_service
    import src.services.security_service as security_service
    import src.services.sync_service as sync_service

    for module in (metrology_service, report_service, security_service, sync_service):
        if hasattr(module, "SessionLocal"):
            module.SessionLocal = session_local
        if hasattr(module, "engine"):
            module.engine = engine


class Laboratory:
    """Минимальный контур части: роли, два подразделения, пользователи, одна модель СИ.

    Пароль всех учётных записей — ``TestPass123!``. Хэш считается один раз
    (PBKDF2-HMAC-SHA256, СТБ 34.101.31) и копируется в карточки.
    """

    def __init__(self, session: Session) -> None:
        self.session = session
        self.password = TEST_PASSWORD
        self.reference = REFERENCE_DATE
        self._serial = 0
        password_hash, salt = hash_password(self.password)
        self._password_hash = password_hash
        self._salt = salt
        self.roles = self._roles()
        self.unit_hq, self.unit_division = self._units()
        self.users = self._users()
        self.measurement_type = self._measurement_type()
        self.model = self._model()
        self.session.commit()

    def _roles(self) -> dict[str, Role]:
        roles: dict[str, Role] = {}
        for code, name, description in _ROLE_ROWS:
            role = Role(code=code, name=name, description=description)
            self.session.add(role)
            roles[code] = role
        self.session.flush()
        return roles

    def _units(self) -> tuple[Unit, Unit]:
        headquarters = Unit(name="Управление в/ч (тест)", code="VU-TEST-HQ", parent_unit_id=None)
        self.session.add(headquarters)
        self.session.flush()
        division = Unit(
            name="1-й дивизион (тест)",
            code="VU-TEST-DIV",
            parent_unit_id=headquarters.id,
        )
        self.session.add(division)
        self.session.flush()
        return headquarters, division

    def _users(self) -> dict[str, User]:
        specs: tuple[tuple[str, str, str, str, Unit | None], ...] = (
            ("chief_ms", "CHIEF_METROLOGIST", "майор Ковалёв А.В.", "Ковалёв А.В.", self.unit_hq),
            ("verifier_lab", "VERIFIER", "ст. лейтенант Петров И.С.", "Петров И.С.", self.unit_hq),
            ("unit_officer", "UNIT_OFFICER", "капитан Сидоров Д.Н.", "Сидоров Д.Н.", self.unit_division),
            ("sec_admin", "SECURITY_ADMIN", "капитан Морозов В.К.", "Морозов В.К.", None),
        )
        users: dict[str, User] = {}
        for username, role_code, rank, full_name, unit in specs:
            users[role_code] = self.make_user(
                role_code,
                username=username,
                military_rank=rank,
                full_name=full_name,
                unit=unit,
            )
        return users

    def _measurement_type(self) -> MeasurementType:
        item = MeasurementType(code="ЭИ", name="Электрические и магнитные величины")
        self.session.add(item)
        self.session.flush()
        return item

    def _model(self) -> InstrumentModel:
        item = InstrumentModel(
            name="Вольтметр универсальный",
            index_code="В7-38",
            measurement_type_id=self.measurement_type.id,
            accuracy_class="0.1",
            measurement_range="0–100 В",
            base_mpe_months=12,
            storage_mpe_multiplier=2.0,
            default_verification_organ="Лаборатория части",
        )
        self.session.add(item)
        self.session.flush()
        return item

    def make_user(
        self,
        role_code: str,
        username: str | None = None,
        full_name: str = "Тестовый пользователь",
        military_rank: str = "лейтенант",
        unit: Unit | None = None,
    ) -> User:
        """Создаёт учётную запись с паролем фикстуры и заданной ролью RBAC."""
        self._serial += 1
        role = self.roles[role_code]
        user = User(
            username=username or f"user_{role_code.lower()}_{self._serial}",
            full_name=full_name,
            military_rank=military_rank,
            password_hash=self._password_hash,
            salt=self._salt,
            hash_algorithm=HASH_ALGORITHM_LABEL,
            role_id=role.id,
            unit_id=None if unit is None else unit.id,
            is_active=True,
            created_at=datetime.now(timezone.utc),
        )
        user.role = role
        if unit is not None:
            user.unit = unit
        self.session.add(user)
        self.session.flush()
        return user

    def make_equipment(
        self,
        operation_mode: str = "Эксплуатация",
        unit: Unit | None = None,
        name: str = "РЛС кругового обзора",
    ) -> MilitaryEquipment:
        """Образец ВВСТ с явно заданным режимом эксплуатации."""
        self._serial += 1
        owner = unit or self.unit_division
        equipment = MilitaryEquipment(
            unit_id=owner.id,
            name=name,
            index_code=f"ВВСТ-{self._serial:04d}",
            serial_or_chassis_number=f"CH-{self._serial:04d}",
            operation_mode=operation_mode,
            mode_changed_at=self.reference,
            notes="",
        )
        equipment.unit = owner
        self.session.add(equipment)
        self.session.flush()
        return equipment

    def make_instrument(
        self,
        *,
        model: InstrumentModel | None = None,
        unit: Unit | None = None,
        equipment: MilitaryEquipment | None = None,
        placement_type: str = "Бортовое СИ",
        status: str = "Исправен",
        last_verification_date: date | None = None,
        next_verification_date: date | None = None,
        serial_number: str | None = None,
    ) -> Instrument:
        """Паспорт СИ. Для складского аналога образец ВВСТ не задаётся."""
        self._serial += 1
        chosen_model = model or self.model
        if unit is None:
            if equipment is not None:
                unit = equipment.unit
            elif placement_type == "Обменный фонд (Склад)":
                unit = self.unit_hq
            else:
                unit = self.unit_division
        instrument = Instrument(
            model_id=chosen_model.id,
            unit_id=unit.id,
            equipment_id=None if equipment is None else equipment.id,
            placement_type=placement_type,
            serial_number=serial_number or f"СИ-{self._serial:05d}",
            inventory_number=f"ИНВ-{self._serial:05d}",
            manufacture_year=2022,
            value_category=2,
            status=status,
            last_verification_date=last_verification_date or (self.reference - timedelta(days=200)),
            next_verification_date=next_verification_date or (self.reference + timedelta(days=180)),
            updated_at=datetime.now(timezone.utc),
        )
        instrument.model = chosen_model
        instrument.unit = unit
        if equipment is not None:
            instrument.equipment = equipment
        self.session.add(instrument)
        self.session.flush()
        return instrument

    def authenticate(self, username: str) -> User:
        """Вход по известному паролю фикстуры. Пишет LOGIN в журнал аудита."""
        return SecurityService(self.session).authenticate(username, self.password)


@pytest.fixture
def lab() -> Laboratory:
    """Отдельный файл SQLite, схема с триггерами ``audit_logs`` и справочник теста."""
    with tempfile.TemporaryDirectory(prefix="metrolog_pytest_") as directory:
        database_path = Path(directory) / "pytest_metrology.db"
        url = "sqlite:///" + database_path.resolve().as_posix()
        bind_test_database(url)
        import src.dal.database as database

        session = database.SessionLocal()
        try:
            yield Laboratory(session)
        finally:
            session.close()
            database.engine.dispose()
