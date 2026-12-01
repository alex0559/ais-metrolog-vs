# Шаг 6. Автотесты pytest и бенчмарк на 10 000 СИ (глава 3 диплома)

Реализуй **тестовый контур** и **скрипт бенчмарка** для разделов **3.3** (верификация функций) и **3.4** (оценка эффективности АИС) пояснительной записки. Источник истины по границам светофора, МПИ, RBAC, журналу и `.msync` — **`IMPLEMENTATION_PLAN.md`** (§3.1–3.4, чек-лист шага 6). Не переопределяй контракты шагов 1–5.

## Ограничения

1. **Слой вызовов:** тесты импортируют только `src.services.*`, `src.dal.database`, `src.config` — **не** виджеты PyQt6 и не `src/ui/`.
2. **Изолированная БД:** каждый прогон pytest — **отдельный** SQLite (временный файл **или** `:memory:` с **одним** engine/соединением на весь тест, чтобы триггеры `audit_logs` жили между операциями). Не используй `metrology_ais.db` из корня и не полагайся на `scripts/seed.py` в автотестах — фикстуры создают минимальные сущности сами.
3. **Переключение URL БД:** в `tests/conftest.py` подменяй `DATABASE_URL` / переустанавливай `engine` и `SessionLocal` **до** первого импорта сервисов в сессии теста (или используй `monkeypatch` / env + повторный `create_engine` по образцу `src/dal/database.py` с `init_db()` на тестовой БД).
4. Код **без заглушек** (`TODO`, `pass` в рабочих путях). Типы, русские докстринги со ссылками на ГОСТ В / СТБ 8003 / СТБ 34.101.31 там, где речь о МПИ, поверке, криптографии.
5. После реализации: `pytest` из корня проекта — **все тесты зелёные**; `python -m scripts.benchmark` — код **0**, создан **`docs/BENCHMARK_RESULTS_FOR_THESIS.md`**. Отметь шаг 6 выполненным в **`IMPLEMENTATION_PLAN.md`**.

---

## Создаваемые файлы

```text
tests/
├── __init__.py
├── conftest.py          # engine, session, фикстуры ролей, unit, ВВСТ, СИ, пользователи
└── test_system.py       # ровно 7 тест-кейсов ниже

scripts/
└── benchmark.py         # генерация нагрузки, замеры, Markdown-отчёт

docs/
└── BENCHMARK_RESULTS_FOR_THESIS.md   # создаёт benchmark.py (в git можно коммитить)

README.md                # кратко: pytest, python -m scripts.benchmark (если ещё нет)
```

Пакет `tests` обязан быть импортируемым из корня репозитория (`PYTHONPATH` = корень или запуск `pytest` из корня).

---

## `tests/conftest.py` — обязательная инфраструктура

- Вызов `init_db()` (схема + триггеры SQLite на `audit_logs`).
- Фикстура `session` с rollback после теста **или** пересоздание БД на тест — без «грязи» между кейсами.
- Минимальный справочник:
  - 4 роли: `CHIEF_METROLOGIST`, `VERIFIER`, `UNIT_OFFICER`, `SECURITY_ADMIN`.
  - 1–2 подразделения `units` (для RBAC — привязка `UNIT_OFFICER` к `unit_id`).
  - Пользователи с `hash_password` из `src.services.security_service`, пароль известен тесту (например `TestPass123!`).
  - `measurement_types`, `instrument_models` (базовый МПИ в месяцах, `storage_mpe_multiplier`, `default_verification_organ`).
  - `military_equipment` с настраиваемым `operation_mode`.
  - `Instrument` с полями `placement_type`, `status`, `last_verification_date`, `next_verification_date`, при необходимости `equipment_id`.
- Вспомогательные фабрики: `make_instrument(...)`, `make_user(role_code, ...)`, `authenticate(session, username)`.
- Для теста горячей замены: возможность создать второй экземпляр на **`Обменный фонд (Склад)`**, статус **`Исправен`**, `next_verification_date > today`, та же `model_id`.

**Не допускается:** чтение production `metrology_ais.db`, прямой UI, пропуск установки триггеров.

---

## `tests/test_system.py` — семь тестов (имена фиксированы)

Используй **фиксированную** `reference_date` (например `date(2026, 6, 15)`), если тесту нужна стабильная граница квартала/суток; передавай её в `evaluate_traffic_light(..., reference_date=...)` и в поля СИ.

### 1. `test_traffic_light_boundaries`

`MetrologyService.evaluate_traffic_light` на одном паспорте СИ в статусе «Исправен» (не серая зона), с заданной `next_verification_date`:

| `next_verification_date` | Ожидаемый `code` |
|--------------------------|------------------|
| `reference_date - 1 day` | `RED` |
| `reference_date` | `YELLOW` |
| `reference_date + 30 days` | `YELLOW` |
| `reference_date + 45 days` | `BLUE` |
| `reference_date + 180 days` | `GREEN` |

Дополнительно: статус `В ремонте` → `GRAY_UNAVAILABLE` **независимо** от даты.  
`next_verification_date is NULL` → `ValueError`, не `GREEN`.

### 2. `test_dynamic_mpe_and_leap_year`

1. `calculate_next_verification_date(date(2024, 2, 29), base_mpe_months=12, operation_mode="Эксплуатация", ...)` → **`2025-02-28`**.
2. То же с `operation_mode="Длительное хранение (НЗ)"` и множителем модели **2.0** (24 месяца) → **`2026-02-28`**.
3. Снятие с НЗ: образец был в `Длительное хранение (НЗ)`, встроенное СИ в допуске по дате; смена режима на **`Эксплуатация`** через `change_equipment_operation_mode`, при этом **пересчитанная** `next_verification_date <= reference_date` → статус СИ **`Ожидает поверки`** (см. таблицу смены режима в IMPLEMENTATION_PLAN).

### 3. `test_combat_readiness_and_hot_swap`

Сценарий **минимальный**, без зависимости от seed части:

1. Образец ВВСТ + **одно** бортовое СИ с `RED` (просрочка) → `evaluate_equipment_combat_readiness` → `is_combat_ready is False`.
2. На складе — аналог (`find_replacement_candidates` не пуст).
3. `perform_hot_swap(..., target_status="Отправлен на поверку", ...)` от роли `CHIEF_METROLOGIST` или `VERIFIER`.
4. Повторная боеготовность: если **единственный** блокирующий прибор заменён исправным с будущей датой поверки → `is_combat_ready is True`.
5. В `maintenance_logs` есть записи с типом **`Горячая замена из ЗИП`** (как минимум для снятого и установленного СИ).
6. У снятого СИ **`equipment_id` не обнулён** (канон шага 2).

### 4. `test_invalid_verification_dates_rejected`

`MetrologyService.record_verification` для существующего СИ:

- Дата проведения **в будущем** относительно `reference_date` → **`ValueError`**.
- Дата проведения **раньше** `last_verification_date` этого СИ → **`ValueError`**.

**Не требовать** отказ на «дату следующей поверки снаружи» — сервис её **не принимает** при успешном сценарии; считается формулой при «Годен». Не путать с устаревшей формулировкой промпта.

### 5. `test_rbac_restrictions`

Пользователь **`UNIT_OFFICER`** (с `unit_id`):

- `record_verification` → **`PermissionError`**.
- `write_off_instrument` или `soft_delete_instrument` → **`PermissionError`**.
- В `audit_logs` после отказа есть запись с `action == "ACCESS_DENIED"` (хотя бы один случай).

### 6. `test_audit_log_immutability_and_hash_chain`

1. Вставить честную запись через `log_audit_event` / операцию сервиса.
2. ORM: попытка `session.delete(audit_row)` или изменение поля экземпляра `AuditLog` → **`PermissionError`** (текст из `AUDIT_IMMUTABILITY_MESSAGE` допустим).
3. Сырой SQL: `UPDATE audit_logs SET ...` / `DELETE FROM audit_logs` → исключение драйвера (**`OperationalError`** на SQLite или эквивалент), транзакция откатывается, строка на месте.
4. `SecurityService.verify_audit_log_chain()` → **`(True, ...)`**.

### 7. `test_encrypted_sync_container_tamper_detection`

1. `SyncService.export_sync_container(..., passphrase=...)`, затем **изменить 1 байт** в файле контейнера.
2. `import_sync_container(...)` → **`ValueError`** с сообщением о **нарушении криптографической целостности** (как в шаге 3).
3. (Опционально в том же тесте) неверная парольная фраза → тот же класс ошибки.

---

## `scripts/benchmark.py`

### Подготовка данных

1. Временный каталог + временная SQLite, `init_db()`.
2. Два профиля нагрузки (генерация **программно**, не seed):
   - **Типовой:** **200** СИ, **25** образцов ВВСТ, 1–2 подразделения, несколько моделей.
   - **Нагрузочный:** **10 000** СИ, **500** ВВСТ (масштаб для обоснования времени отклика при росте парка).
3. Даты поверки размазать так, чтобы светофор считал заметную долю RED/YELLOW/GREEN (не обязательно совпадение с seed 45 СИ).

### Замеряемые операции (фактическое время `time.perf_counter()`)

Для **обоих** объёмов (где применимо):

| Операция | Что вызывать |
|----------|----------------|
| Светофор по всей выборке | обход СИ + `evaluate_traffic_light` (или один проход `get_dashboard_summary`) |
| Групповой пересчёт МПИ | `change_equipment_operation_mode` на подмножестве образцов → «Длительное хранение (НЗ)» |
| План-график | `ReportService.generate_annual_verification_plan` (docx + xlsx) |
| Заявка ППЛ | `generate_ppl_request` |
| Сводный отчёт | `generate_summary_metrology_report` |
| Синхронизация | `export_sync_container` + проверка/импорт **без** порчи (или только export + размер) |

Выход во временную папку (`tempfile`), не засорять `reports_output/` продакшена.

### Таблица эффективности для §3.4 (объём **200 СИ**)

Сравнение с **ручным** контуром (нормативы из IMPLEMENTATION_PLAN, **не** подменять факт замером):

| Операция | T_руч, мин |
|----------|------------|
| Годовой план-график | 180 |
| Заявка на ППЛ | 90 |
| Сводный отчёт | 240 |
| Подбор замены из ЗИП | 45 |

Для каждой строки: замерь **T_АИС** (мин), посчитай **`K_эфф = T_руч / T_АИС`**, выведи в консоль и в **`docs/BENCHMARK_RESULTS_FOR_THESIS.md`**:

- Заголовок и дата прогона, версия Python, размеры выборок.
- Таблица замеров (200 и 10 000) в мс и с.
- Таблица **K_эфф** с **фактическими** T_АИС.
- Краткий вывод для вставки в глазу 3 (2–3 предложения, русский язык).

**Запрещено** подставлять в отчёт заранее зашитые «красивые» константы вместо замера.

### Запуск

```text
python -m scripts.benchmark
```

Требуется `scripts/__init__.py` (уже есть с шага 1).

---

## Команды приёмки

```powershell
cd /d "d:\учеба\Диплом Вероника"
pip install -r requirements.txt
pytest -q
python -m scripts.benchmark
```

Ожидание: exit code **0**, в выводе pytest нет failures, файл **`docs/BENCHMARK_RESULTS_FOR_THESIS.md`** существует и не пуст.

---

## Обновление `IMPLEMENTATION_PLAN.md`

В §5 (чек-лист шага 6):

- Перечислить созданные файлы.
- Отметить Definition of Done: `[x]` pytest и benchmark.
- В §6 порядок запуска: шаг 6 — выполнено.

---

## Краткий отчёт по приёмке

1. Список тестов и статус `pytest`.
2. Путь к `BENCHMARK_RESULTS_FOR_THESIS.md` и пример **K_эфф** по план-графику на 200 СИ.
3. Время светофора на 10 000 СИ (мс/с) — для слайда/таблицы в 3.3.

---

## Ссылки на реализацию (не дублировать логику в тестах)

- `MetrologyService`: `evaluate_traffic_light`, `calculate_next_verification_date`, `change_equipment_operation_mode`, `evaluate_equipment_combat_readiness`, `perform_hot_swap`, `record_verification`, `find_replacement_candidates`
- `SecurityService`: `authenticate`, `verify_audit_log_chain`, `hash_password`
- `SyncService`: `export_sync_container`, `import_sync_container`
- `ReportService`: `generate_annual_verification_plan`, `generate_ppl_request`, `generate_summary_metrology_report`
- Триггеры: `src/dal/database.py`, `migrations/sqlite_triggers.sql`

Конец промпта шага 6.