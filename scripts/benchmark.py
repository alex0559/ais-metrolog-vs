"""Бенчмарк АИС «Метролог-ВС» для раздела 3.4 пояснительной записки.

Замеры снимаются ``time.perf_counter`` на временной базе SQLite. Ручные
нормативы план-графика, заявки на ППЛ, сводного отчёта и подбора замены
взяты из IMPLEMENTATION_PLAN и не подменяются константой времени АИС.
Формула срока поверки в нагрузочных данных — ГОСТ В / СТБ 8003; контейнер
``.msync`` шифруется AES-256-GCM (маркировка СТБ 34.101.31).
"""

from __future__ import annotations

import os
import platform
import sys
import tempfile
from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

os.environ.setdefault("MPLBACKEND", "Agg")

from dateutil.relativedelta import relativedelta  # noqa: E402
from sqlalchemy import select  # noqa: E402

from src.config import BASE_DIR, HASH_ALGORITHM_LABEL  # noqa: E402
from src.dal.models import (  # noqa: E402
    Instrument,
    InstrumentModel,
    MeasurementType,
    MilitaryEquipment,
    Role,
    Unit,
    User,
)
from src.services.metrology_service import MetrologyService  # noqa: E402
from src.services.report_service import ReportService  # noqa: E402
from src.services.security_service import hash_password  # noqa: E402
from src.services.sync_service import SyncService  # noqa: E402
from tests.conftest import bind_test_database  # noqa: E402

MANUAL_MINUTES: dict[str, int] = {
    "Годовой план-график": 180,
    "Заявка на ППЛ": 90,
    "Сводный отчёт": 240,
    "Подбор замены из ЗИП": 45,
}

PROFILE_TYPICAL = (200, 25)
PROFILE_LOAD = (10_000, 500)
PASSPHRASE = "Benchmark-Sync-2026!"
REPORT_PATH = BASE_DIR / "docs" / "BENCHMARK_RESULTS_FOR_THESIS.md"


@dataclass
class Sample:
    """Ссылка на данные профиля, нужные замерам после генерации."""

    chief: User
    zip_instrument_id: int
    equipment_ids: list[int]
    instrument_count: int
    equipment_count: int


def _elapsed(started: float) -> float:
    return perf_counter() - started


def perf_counter() -> float:
    """Обёртка, чтобы замер оставался единственной точкой отсчёта в модуле."""
    from time import perf_counter as clock

    return clock()


def _seed(session, instrument_count: int, equipment_count: int, today: date) -> Sample:
    """Программно наполняет профиль: подразделения, модели, ВВСТ и паспорта СИ."""
    password_hash, salt = hash_password("Benchmark2026!")
    roles = {
        code: Role(code=code, name=title, description="Учётная запись бенчмарка.")
        for code, title in (
            ("CHIEF_METROLOGIST", "Начальник метрологической службы"),
            ("VERIFIER", "Поверитель"),
            ("UNIT_OFFICER", "Командир подразделения"),
            ("SECURITY_ADMIN", "Администратор безопасности"),
        )
    }
    session.add_all(roles.values())
    session.flush()
    headquarters = Unit(name="Управление в/ч 54321", code="VU-BENCH-HQ", parent_unit_id=None)
    session.add(headquarters)
    session.flush()
    division = Unit(
        name="1-й дивизион",
        code="VU-BENCH-DIV",
        parent_unit_id=headquarters.id,
    )
    session.add(division)
    session.flush()
    chief = User(
        username="bench_chief",
        full_name="Ковалёв А.В.",
        military_rank="майор",
        password_hash=password_hash,
        salt=salt,
        hash_algorithm=HASH_ALGORITHM_LABEL,
        role_id=roles["CHIEF_METROLOGIST"].id,
        unit_id=headquarters.id,
        is_active=True,
        created_at=datetime.now(timezone.utc),
    )
    session.add(chief)
    session.flush()

    measurement = MeasurementType(code="ЭИ", name="Электрические и магнитные величины")
    session.add(measurement)
    session.flush()
    organs = ("Лаборатория части", "Выездная ППЛ", "БИТ МО РБ", "БелГИМ")
    models: list[InstrumentModel] = []
    for index, organ in enumerate(organs, start=1):
        model = InstrumentModel(
            name=f"Средство измерений типа {index}",
            index_code=f"СИ-М{index}",
            measurement_type_id=measurement.id,
            accuracy_class="0.1" if index == 1 else "0.5",
            measurement_range="0–100",
            base_mpe_months=12,
            storage_mpe_multiplier=2.0,
            default_verification_organ=organ,
        )
        models.append(model)
    session.add_all(models)
    session.flush()

    equipment_rows: list[MilitaryEquipment] = []
    for number in range(1, equipment_count + 1):
        equipment_rows.append(
            MilitaryEquipment(
                unit_id=division.id,
                name=f"Образец ВВСТ {number}",
                index_code="ВВСТ-Б",
                serial_or_chassis_number=f"CH-{number:05d}",
                operation_mode="Эксплуатация",
                mode_changed_at=today,
                notes="",
            )
        )
    session.add_all(equipment_rows)
    session.flush()

    moment = datetime.now(timezone.utc)
    instruments: list[Instrument] = []
    zip_target_id: int | None = None
    for number in range(instrument_count):
        model = models[number % len(models)]
        if number % 25 == 0:
            placement = "Обменный фонд (Склад)"
            equipment_id = None
            unit_id = headquarters.id
            status = "Исправен"
            next_date = today + timedelta(days=150)
        elif number % 11 == 0:
            placement = "Бортовое СИ"
            equipment_id = equipment_rows[number % equipment_count].id
            unit_id = division.id
            status = "В ремонте"
            next_date = today + timedelta(days=20)
        else:
            placement = "Бортовое СИ"
            equipment_id = equipment_rows[number % equipment_count].id
            unit_id = division.id
            status = "Исправен"
            band = number % 10
            if band in (0, 1):
                next_date = today - timedelta(days=1 + (number % 25))
            elif band in (2, 3):
                next_date = today + timedelta(days=number % 31)
            elif band in (4, 5):
                next_date = today + timedelta(days=31 + (number % 50))
            else:
                next_date = today + timedelta(days=120 + (number % 220))
        instrument = Instrument(
            model_id=model.id,
            unit_id=unit_id,
            equipment_id=equipment_id,
            placement_type=placement,
            serial_number=f"SN-{number:06d}",
            inventory_number=f"INV-{number:06d}",
            manufacture_year=2018 + (number % 8),
            value_category=1 + (number % 5),
            status=status,
            last_verification_date=next_date - relativedelta(months=12),
            next_verification_date=next_date,
            updated_at=moment,
        )
        instruments.append(instrument)
        if zip_target_id is None and placement == "Бортовое СИ" and model.index_code == "СИ-М1":
            zip_target_id = number
    session.add_all(instruments)
    session.commit()
    if zip_target_id is None:
        raise RuntimeError("В профиле нет бортового СИ модели обменного фонда.")
    zip_instrument = session.scalars(
        select(Instrument).where(Instrument.serial_number == f"SN-{zip_target_id:06d}")
    ).one()
    return Sample(
        chief=chief,
        zip_instrument_id=zip_instrument.id,
        equipment_ids=[item.id for item in equipment_rows],
        instrument_count=instrument_count,
        equipment_count=equipment_count,
    )


def _measure_profile(session, sample: Sample, today: date, output_dir: Path) -> dict[str, object]:
    """Снимает время операций одного профиля. В отчёт попадут только эти числа."""
    metro = MetrologyService(session)
    reports = ReportService(session)
    sync = SyncService(session)
    started = perf_counter()
    instruments = list(session.scalars(select(Instrument)).all())
    colors: Counter[str] = Counter()
    for instrument in instruments:
        colors[str(metro.evaluate_traffic_light(instrument, today)["code"])] += 1
    traffic_seconds = _elapsed(started)

    started = perf_counter()
    replacements = metro.find_replacement_candidates(sample.zip_instrument_id, reference_date=today)
    zip_seconds = _elapsed(started)
    if not replacements:
        raise RuntimeError("Подбор замены из обменного фонда вернул пустой список.")

    started = perf_counter()
    reports.generate_annual_verification_plan(today.year, output_dir=output_dir, current_user=sample.chief)
    session.commit()
    plan_seconds = _elapsed(started)

    started = perf_counter()
    reports.generate_ppl_request(output_dir=output_dir, current_user=sample.chief, days_ahead=60)
    session.commit()
    ppl_seconds = _elapsed(started)

    started = perf_counter()
    reports.generate_summary_metrology_report(output_dir=output_dir, current_user=sample.chief)
    session.commit()
    summary_seconds = _elapsed(started)

    container = output_dir / f"bench_{sample.instrument_count}.msync"
    started = perf_counter()
    exported = sync.export_sync_container(None, container, PASSPHRASE, sample.chief)
    session.commit()
    export_seconds = _elapsed(started)
    started = perf_counter()
    sync.import_sync_container(container, PASSPHRASE, sample.chief)
    session.commit()
    import_seconds = _elapsed(started)

    subset = sample.equipment_ids[: max(1, len(sample.equipment_ids) // 5)]
    started = perf_counter()
    for equipment_id in subset:
        metro.change_equipment_operation_mode(
            equipment_id,
            "Длительное хранение (НЗ)",
            sample.chief,
            reason="Групповой пересчёт МПИ бенчмарка.",
            reference_date=today,
        )
    session.commit()
    mode_seconds = _elapsed(started)

    return {
        "instruments": sample.instrument_count,
        "equipment": sample.equipment_count,
        "traffic_colors": dict(colors),
        "traffic_seconds": traffic_seconds,
        "zip_seconds": zip_seconds,
        "zip_found": len(replacements),
        "plan_seconds": plan_seconds,
        "ppl_seconds": ppl_seconds,
        "summary_seconds": summary_seconds,
        "export_seconds": export_seconds,
        "import_seconds": import_seconds,
        "sync_seconds": export_seconds + import_seconds,
        "container_bytes": container.stat().st_size,
        "records_count": int(exported["records_count"]),
        "mode_seconds": mode_seconds,
        "mode_equipment": len(subset),
    }


def _fmt_ms(seconds: float) -> str:
    return f"{seconds * 1000:.1f}"


def _fmt_s(seconds: float) -> str:
    return f"{seconds:.3f}"


def _fmt_min(seconds: float) -> str:
    return f"{seconds / 60:.6f}"


def _efficiency(seconds_by_title: dict[str, float]) -> list[tuple[str, int, float, float]]:
    rows: list[tuple[str, int, float, float]] = []
    for title, manual in MANUAL_MINUTES.items():
        ais_minutes = seconds_by_title[title] / 60.0
        if ais_minutes <= 0:
            raise RuntimeError(f"Нулевое время операции «{title}» нельзя делить в K_эфф.")
        rows.append((title, manual, ais_minutes, manual / ais_minutes))
    return rows


def _render(profiles: list[dict[str, object]], efficiency: list[tuple[str, int, float, float]]) -> str:
    generated = datetime.now().strftime("%d.%m.%Y %H:%M")
    plan_row = next(row for row in efficiency if row[0] == "Годовой план-график")
    load = profiles[-1]
    typical = profiles[0]
    lines = [
        "# Результаты бенчмарка АИС «Метролог-ВС»",
        "",
        f"Прогон: {generated}.",
        f"Python: {sys.version.split()[0]} ({platform.python_implementation()}), платформа: {platform.platform()}.",
        "База: временный SQLite, данные сгенерированы скриптом, без `scripts/seed.py` и без `metrology_ais.db`.",
        "Время — `time.perf_counter()` вокруг вызова сервиса и `commit` для операций записи.",
        "Ручные нормативы не измерялись повторно: они взяты из постановки §3.4.",
        "",
        "## Объёмы выборок",
        "",
        "| Профиль | СИ | Образцы ВВСТ |",
        "| --- | ---: | ---: |",
        f"| Типовой | {PROFILE_TYPICAL[0]} | {PROFILE_TYPICAL[1]} |",
        f"| Нагрузочный | {PROFILE_LOAD[0]} | {PROFILE_LOAD[1]} |",
        "",
        "## Замеры",
        "",
        "| Операция | 200 СИ, мс | 200 СИ, с | 10 000 СИ, мс | 10 000 СИ, с |",
        "| --- | ---: | ---: | ---: | ---: |",
    ]
    operation_rows = (
        ("Светофор по всей выборке", "traffic_seconds"),
        ("Подбор замены из ЗИП", "zip_seconds"),
        ("Годовой план-график (docx + xlsx)", "plan_seconds"),
        ("Заявка на ППЛ", "ppl_seconds"),
        ("Сводный отчёт", "summary_seconds"),
        ("Экспорт контейнера .msync", "export_seconds"),
        ("Импорт контейнера .msync без порчи", "import_seconds"),
        ("Синхронизация (экспорт + импорт)", "sync_seconds"),
        ("Групповой пересчёт МПИ", "mode_seconds"),
    )
    for title, key in operation_rows:
        left = float(typical[key])
        right = float(load[key])
        lines.append(
            f"| {title} | {_fmt_ms(left)} | {_fmt_s(left)} | {_fmt_ms(right)} | {_fmt_s(right)} |"
        )
    lines.extend(
        [
            "",
            "Групповой пересчёт МПИ выполнен переводом части парка в режим «Длительное хранение (НЗ)»:",
            f"{typical['mode_equipment']} образцов из {typical['equipment']} на профиле 200 СИ и "
            f"{load['mode_equipment']} образцов из {load['equipment']} на профиле 10 000 СИ.",
            "",
            "Распределение светофора на момент замера (коды RED / YELLOW / BLUE / GREEN / GRAY_UNAVAILABLE):",
            "",
            f"- 200 СИ: `{typical['traffic_colors']}`;",
            f"- 10 000 СИ: `{load['traffic_colors']}`.",
            "",
            f"Контейнер 200 СИ: {typical['records_count']} записей, {typical['container_bytes']} байт. "
            f"Контейнер 10 000 СИ: {load['records_count']} записей, {load['container_bytes']} байт. "
            "Импорт выполнен тем же паролем, без изменения байтов файла.",
            "",
            "## Коэффициент эффективности на объёме 200 СИ",
            "",
            "`K_эфф = T_руч / T_АИС`. T_АИС переведено из замера в минуты.",
            "",
            "| Операция | T_руч, мин | T_АИС, мин | K_эфф |",
            "| --- | ---: | ---: | ---: |",
        ]
    )
    for title, manual, ais_minutes, coefficient in efficiency:
        lines.append(f"| {title} | {manual} | {ais_minutes:.6f} | {coefficient:.1f} |")
    lines.extend(
        [
            "",
            "## Вывод для главы 3",
            "",
            (
                f"На выборке 200 СИ годовой план-график построен за {plan_row[2]:.6f} мин "
                f"при ручном нормативе {plan_row[1]} мин, коэффициент эффективности K_эфф = {plan_row[3]:.1f}. "
                f"Светофор по 10 000 паспортам СИ рассчитан за {float(load['traffic_seconds']):.3f} с. "
                f"Сводный отчёт на этом объёме занял {float(load['summary_seconds']):.3f} с, "
                f"заявка на ППЛ — {float(load['ppl_seconds']):.3f} с: машинное время остаётся "
                f"на порядки меньше ручных нормативов 240 и 90 мин, заданных для оценки §3.4."
            ),
            "",
        ]
    )
    return "\n".join(lines)


def _run_profile(instrument_count: int, equipment_count: int, today: date, output_dir: Path) -> dict[str, object]:
    import src.dal.database as database

    print(f"Профиль {instrument_count} СИ / {equipment_count} ВВСТ: подготовка базы...", flush=True)
    with tempfile.TemporaryDirectory(prefix="metrolog_bench_") as directory:
        database_path = Path(directory) / "benchmark.db"
        bind_test_database("sqlite:///" + database_path.resolve().as_posix())
        session = database.SessionLocal()
        try:
            sample = _seed(session, instrument_count, equipment_count, today)
            print(f"Профиль {instrument_count} СИ: замеры...", flush=True)
            return _measure_profile(session, sample, today, output_dir)
        finally:
            session.close()
            database.engine.dispose()


def main() -> int:
    """Гоняет оба профиля и записывает Markdown для пояснительной записки."""
    today = date.today()
    with tempfile.TemporaryDirectory(prefix="metrolog_bench_reports_") as directory:
        output_dir = Path(directory)
        typical = _run_profile(PROFILE_TYPICAL[0], PROFILE_TYPICAL[1], today, output_dir)
        load = _run_profile(PROFILE_LOAD[0], PROFILE_LOAD[1], today, output_dir)
    efficiency = _efficiency(
        {
            "Годовой план-график": float(typical["plan_seconds"]),
            "Заявка на ППЛ": float(typical["ppl_seconds"]),
            "Сводный отчёт": float(typical["summary_seconds"]),
            "Подбор замены из ЗИП": float(typical["zip_seconds"]),
        }
    )
    report = _render([typical, load], efficiency)
    REPORT_PATH.parent.mkdir(parents=True, exist_ok=True)
    REPORT_PATH.write_text(report, encoding="utf-8")
    print(report)
    print(f"Отчёт записан: {REPORT_PATH}")
    plan = next(row for row in efficiency if row[0] == "Годовой план-график")
    print(
        f"K_эфф план-графика (200 СИ) = {plan[3]:.1f} "
        f"(T_АИС = {plan[2]:.6f} мин, T_руч = {plan[1]} мин)"
    )
    print(f"Светофор 10 000 СИ: {float(load['traffic_seconds']) * 1000:.1f} мс")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
