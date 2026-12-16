# Архитектура EZHednevnik (v3.7.0)

Документ описывает текущее устройство проекта, потоки данных и правила, которые
нужно соблюдать при доработках. Обновляйте его вместе с изменениями архитектуры.

## 1. Что это

Планировщик учёбы для СевГУ: расписание группы, заметки по дням, лабораторные,
друзья и их расписание, преподаватели, аудитории, погода, Pro-режим Moodle
(дедлайны, оценки, посещаемость) и анимированный «спящий режим» с ежиками.

- Backend: Python 3.14, Flask 3, SQLite, Waitress.
- Frontend: один HTML + набор классических JS-файлов (без сборщика), Bootstrap 5
  и Chart.js из `vendor/`.
- Упаковка: PyInstaller (`Ezh.spec` — onedir, `EzhPortable.spec` — onefile).
- Все данные пользователя — в `data/` рядом с приложением (или рядом с `.exe`).

## 2. Запуск и сборка

```powershell
python app.py                 # обычный запуск, http://127.0.0.1:5000
python -m unittest tests.test_backend_fixes -v
node tests/js/fixes.test.mjs
python -m PyInstaller EzhPortable.spec --noconfirm   # release/Ezh.exe
```

`app.py` сам выбирает свободный порт 5000–5019, поднимает Waitress в 8 потоков,
в GUI-режиме открывает Tk-окно, в консольном — браузер. Переменная `APP_TOKEN`
включает обязательную авторизацию API.

## 3. Структура

```text
app.py                 точка входа, HTTP-обвязка, авторизация, запуск Waitress
moodle_pro.py          Moodle Pro: логин, кэш, скрейпинг, посещаемость
planner.py             клиент расписания СевГУ + кэш семестра
teacher_planner.py     список преподавателей и их ICS-расписания
teacher_parser.py      разбор HTML-списка и ICS преподавателей
blueprints/
  db.py                схема SQLite, миграции, get_db()
  common.py            валидаторы, JSON-кэш по mtime, группы
  runtime.py           общие пути/объекты (DB_FILE, planner, версия)
  extensions.py        Flask-Limiter
  api_core.py          health, группы, бэкап
  api_people.py        друзья, преподаватели, отслеживаемые
  api_schedule.py      расписание, ICS, предметы, ручные пары
  api_tasks.py         заметки, календарные отметки, поиск
  api_labs.py          лабораторные и их пункты
  api_weather.py       rp5.ru
  api_locations.py     аудитории и их расписание
static/js/             34 модуля, подключаются по порядку (см. §5)
static/css/            style.css, fixes.css, animations.css, sleep-mode.css, ...
templates/index.html   единственная страница, все модалки и виджеты
data/                  БД и кэши (создаётся при первом запуске)
tests/                 unittest + Node vm-тесты
installer/setup.py     установщик (Tk)
```

## 4. Backend

### 4.1 Поток запроса

1. `before_request`: при включённом `APP_TOKEN` проверяет `X-Auth-Token` или
   `?token=` (кроме `/`, `/api/health`, `/static/`, `/vendor/`).
2. Инициализация БД (`ensure_db_initialized`) и фоновой миграции ПЗ/ЛЗ.
3. Blueprint-обработчик валидирует JSON, работает через `get_db()`.
4. `after_request`: nonce-CSP, security-заголовки, gzip для крупных ответов.
5. `teardown_appcontext`: закрывает соединение SQLite.

Лимиты: глобально 120 запросов/мин на IP, отдельные маршруты — 30–240/мин.
Ошибки API возвращаются как `{"error": "..."}` с 4xx/5xx и не роняют приложение.

### 4.2 SQLite

Одно соединение на контекст запроса, WAL, `foreign_keys=ON`, `busy_timeout=5000`.
Основные таблицы:

| Таблица | Ключ | Назначение |
|---|---|---|
| `tasks` | id | заметка: date, text, status (green/orange/red/completed) |
| `lab_progress` | (group_name, subject) | completed/total по предмету |
| `lab_items` | id, UNIQUE(group_name, subject, idx) | пункты лабораторных |
| `friends` | id | name, group_name, subgroup, category |
| `subject_settings` | subject | custom_name, link, teacher, location |
| `custom_schedule` | id | ручная пара/событие, recurrence, exceptions |
| `tracked_teachers` | id, slug UNIQUE | отслеживаемые преподаватели |
| `_meta` | key | служебные отметки миграций |

Схема и миграции — только в `blueprints/db.py`. Новые поля добавляйте через
`_add_column_if_missing`, не пересоздавая таблицы.

### 4.3 Кэши и внешние интеграции

Все кэши — JSON-файлы в `data/`, запись атомарная (tmp + `os.replace`).

| Что | Файл/каталог | TTL |
|---|---|---|
| Расписание группы | `data/schedules/<group>_<subgroup>_<hash>.json` | 6 ч |
| Преподаватели (список) | `data/teachers.json` | 24 ч |
| Расписание преподавателя | `data/teacher_schedules/<slug>.json` + `.ics` | 6 ч |
| Аудитории | `data/locations_cache.json` | 24 ч |
| Расписание аудитории | `data/room_schedules/<slug>_<week>.json` | 30 мин |
| Погода | `data/weather_cache.json` + `data/weather/<sha1>.json` | 30 мин |
| Moodle | `data/moodle_stats_cache.json`, `data/moodle_cookies.json` | 30 мин |

Внешние источники: `schedule.sevsu.ru` (расписание, аудитории,
`/teachers` и `/calendar/teacher/<slug>`), `do.sevsu.ru` (Moodle), `rp5.ru`
(погода). Сетевые клиенты должны иметь таймауты и Retry; `requests.Session`
нельзя делить между потоками (в `planner.py` используются thread-local сессии).

### 4.4 Pro-режим Moodle

`moodle_pro.py` логинится через SSO, хранит cookies, скрейпит список курсов,
календарь дедлайнов, журнал оценок и посещаемость. Кэш нормализуется
(`_normalize_stats_data`), у каждого курса свой `course_timestamps`, верхний
`timestamp` — самый свежий. Автоотметка посещаемости: `POST /api/moodle/attendance/auto`
находит открытую сессию и отправляет форму «Присутствовал». Время/доступность
контролируются Moodle; серверный обработчик должен оставаться идемпотентным.

## 5. Frontend

### 5.1 Загрузка

`templates/index.html` подключает Bootstrap, Chart.js и 34 скрипта с
`?v={{ app_version }}` в фиксированном порядке. Модули общаются через глобальные
функции и переменные; `state.js` должен идти первым, `main.js` инициализирует
приложение, `moodle-pro.js` — последним. Новый модуль добавляйте в конец списка
(или сразу после его зависимостей) и инкрементируйте версию ассетов.

### 5.2 Слои

- `state.js` — глобальное состояние: `currentBaseDate` (понедельник недели),
  `cachedSchedule`, `cachedLabs`, `cachedSubjectSettings`, `friendsList`,
  `expandedDayDateStr`, настройки отображения.
- `api.js` — тонкая обёртка `fetch` (`apiGet/apiPost/apiPut/apiDelete`), ошибки
  бросает исключением.
- `main.js` — загрузка группы/роли, `fetchSemesterData`, порядок инициализации.
- Рендер: `calendar.js` → `calendar-day.js`/`calendar-cards.js`;
  `friends.js`, `teachers.js`, `room-schedule.js`, `lab-items.js`,
  `widgets*.js`, `moodle-pro.js` — каждый рисует свой блок.
- `custom-schedule.js` — модалка ручной пары/события и настройки предметов.
- `settings.js`/`custom-theme.js` — настройки, темы, видимость виджетов.
- `sleep-mode.js` — анимация; не должна менять сохраняемые данные без восстановления.

Правило: сервер — источник истины; после успешного POST/PUT/DELETE обновляйте
локальный кэш и перерисовывайте затронутый блок. При ошибке сети не затирайте
уже загруженные данные пустыми значениями.

### 5.3 Календарь

`currentBaseDate` — всегда понедельник видимой недели. Дни рендерятся в
`#calendar` (6 или 7 колонок при `hideSunday`). «Развёрнутый режим»
(`expandPairsMode`) строит таблицу по номерам пар: строка = номер пары, пустые
ячейки — `pair-add-slot`. Любой новый рендер должен сохранять
`expandedDayDateStr`, `openDays` и высоты строк.

## 6. Тесты

- `tests/test_backend_fixes.py` — чистые функции и Flask test client, без сети.
- `tests/js/fixes.test.mjs` — Node `vm`: загружает реальные JS-файлы с
  минимальными DOM-заглушками, проверяет чистые функции и разметку.
- Запуск: `python -m unittest tests.test_backend_fixes -v` и
  `node tests/js/fixes.test.mjs`. Сеть, Moodle и реальный браузер тестами не
  покрыты; для сетевых изменений добавляйте парсер-тесты на сохранённых HTML.

## 7. Как добавлять функциональность

1. Определите, нужен ли новый эндпоинт; переиспользуйте существующий blueprint.
2. Валидация — в обработчике/`common.py`; не доверяйте фронтенду.
3. Если меняется схема — миграция в `db.py` + бэкап-совместимость.
4. Фронтенд: состояние в `state.js`, запрос в `api.js`/модуле, рендер в
   соответствующем модуле, обработчик — в `index.html` или делегированием.
5. Добавьте минимальный тест на чистую логику/разметку.
6. Обновите этот файл и `VERSION` при релизе.

## 8. Ограничения и подводные камни

- Приложение однопользовательское, но Waitress многопоточный: общие
  `requests.Session` и глобальные изменяемые структуры требуют блокировок.
- `APP_TOKEN` опционален; при его включении фронтенд должен слать заголовок
  (сырые `fetch` в обход `api.js` — источник 401).
- Кэши в `data/` переживают перезапуск; после изменения формата нужна миграция
  или версия кэша.
- PyInstaller onefile распаковывается во временный каталог; путь к `data/`
  определяется относительно `.exe`, а не `_MEIPASS`.
- Автоотметка посещаемости зависит от разрешений Moodle (преподаватель должен
  включить самостоятельную отметку) и от открытого окна сессии.
