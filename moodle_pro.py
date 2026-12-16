import os
import re
import sys
import json
import time
import random
import threading
import traceback
from datetime import datetime, timedelta, timezone
from html import unescape
from urllib.parse import urljoin
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry
from flask import Blueprint, request, jsonify

from blueprints.extensions import limiter

try:
    from bs4 import BeautifulSoup
    _HAS_BS4 = True
except ImportError:
    _HAS_BS4 = False

moodle_bp = Blueprint('moodle_pro', __name__)

MOODLE_URL = "https://do.sevsu.ru"

if getattr(sys, 'frozen', False):
    BASE_DIR = os.path.dirname(sys.executable)
else:
    BASE_DIR = os.path.dirname(os.path.abspath(__file__))

# Изменяемые файлы — в подпапке data рядом с приложением.
DATA_DIR = os.path.join(BASE_DIR, "data")
try:
    os.makedirs(DATA_DIR, exist_ok=True)
except OSError:
    DATA_DIR = BASE_DIR

COOKIES_FILE = os.path.join(DATA_DIR, "moodle_cookies.json")
CACHE_FILE = os.path.join(DATA_DIR, "moodle_stats_cache.json")
ERROR_LOG_FILE = os.path.join(DATA_DIR, "moodle_errors.log")

USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"

# Кэш статистики живёт 30 минут: без TTL он отдавался вечно.
STATS_CACHE_TTL = 30 * 60
ERROR_LOG_MAX_BYTES = 1024 * 1024

_scrape_lock = threading.Lock()
_cancel_scrape = False


def _atomic_write_json(path: str, payload) -> None:
    """Пишет JSON атомарно (tmp + os.replace), чтобы обрыв не оставлял
    битый файл. 0600 — там лежат cookies авторизации."""
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False)
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, path)


def _build_session() -> requests.Session:
    """Сессия с повторами на временные сбои сети/сервера (только GET)."""
    session = requests.Session()
    session.headers.update({"User-Agent": USER_AGENT})
    retry = Retry(
        total=2,
        connect=2,
        read=1,
        status=2,
        backoff_factor=0.5,
        status_forcelist=(429, 500, 502, 503, 504),
        allowed_methods=frozenset(["GET"]),
        raise_on_status=False,
    )
    adapter = HTTPAdapter(max_retries=retry)
    session.mount("https://", adapter)
    session.mount("http://", adapter)
    return session

_MONTHS_RU = {
    'января': 1, 'февраля': 2, 'марта': 3, 'апреля': 4, 'мая': 5, 'июня': 6,
    'июля': 7, 'августа': 8, 'сентября': 9, 'октября': 10, 'ноября': 11, 'декабря': 12,
}

def _log_error(context: str, extra: str = '', exc: BaseException = None):
    try:
        # Ротация, чтобы лог не рос бесконечно (был 157 КБ и рос дальше).
        try:
            if os.path.getsize(ERROR_LOG_FILE) > ERROR_LOG_MAX_BYTES:
                os.replace(ERROR_LOG_FILE, ERROR_LOG_FILE + '.1')
        except OSError:
            pass
        ts = time.strftime('%Y-%m-%d %H:%M:%S')
        with open(ERROR_LOG_FILE, 'a', encoding='utf-8') as f:
            f.write(f"\n[{ts}] {context}\n")
            if extra: f.write(f"  extra: {extra}\n")
            if exc is not None:
                f.write(f"  {type(exc).__name__}: {exc}\n")
                f.write(traceback.format_exc())
    except OSError:
        pass

def _safe_re_search(pattern, text, flags=0, context=''):
    m = re.search(pattern, text, flags)
    if m is None and context:
        _log_error(f"regex miss: {context}", extra=f"pattern={pattern[:100]!r}")
    return m

def _clear_cookies_file():
    try:
        if os.path.exists(COOKIES_FILE):
            os.remove(COOKIES_FILE)
    except OSError as e:
        _log_error("failed to remove cookies file", exc=e)

def _get_session() -> requests.Session:
    session = _build_session()
    if os.path.exists(COOKIES_FILE):
        try:
            with open(COOKIES_FILE, "r", encoding="utf-8") as f:
                cookies = json.load(f)
            for name, value in cookies.items():
                session.cookies.set(name, value, domain="do.sevsu.ru")
        except Exception as e:
            _log_error("failed to load cookies", exc=e)
    return session

def _clean_html(text: str) -> str:
    text = re.sub(r'<[^>]+>', ' ', text)
    return re.sub(r'\s+', ' ', text).strip()


def _parse_grade_value(raw_html: str):
    """Возвращает (grade_text, grade_num) из ячейки «Оценка».

    Раньше `4.5` превращалось в `45` (replace('.', '')), а формат
    «4,5/5» давал мусор. Теперь берём первое число как есть.
    """
    text = _clean_html(raw_html or '').replace('&nbsp;', ' ')
    text = re.sub(r'\s+', '', text)
    if not re.search(r'\d', text):
        return "—", None

    parts = text.split('/', 1)
    num_match = re.search(r'\d+(?:[.,]\d+)?', parts[0])
    if not num_match:
        return text, None
    num_text = num_match.group(0)
    try:
        grade_num = float(num_text.replace(',', '.'))
    except ValueError:
        grade_num = None

    if len(parts) == 2:
        total = re.search(r'\d+(?:[.,]\d+)?', parts[1])
        if total:
            return f"{num_text.replace(',', '.')}/{total.group(0).replace(',', '.')}", grade_num
        return text, grade_num
    return text, grade_num

def _random_sleep():
    """Короткая пауза 0.4–0.8с — антибот, но не вечность.

    Было 1.0–2.0с. При 20 заданиях пользователь ждал до 40 секунд
    на спиннере. 0.4–0.8с снижает до ~12с и всё ещё не выглядит
    как долбёжка сервера.
    """
    time.sleep(random.uniform(0.4, 0.8))

# ============================================================
#  BS4-ПАРСИНГ ТАБЛИЦЫ ОЦЕНОК
# ============================================================

_STATUS_RULES = (
    (re.compile(r'не\s+сдано|не\s+отправлен|не\s+прикреплен|неудовлетворительно|не\s+зачтено|not\s+submitted|not\s+attached', re.IGNORECASE), 'Не сдано'),
    (re.compile(r'не\s+оценен|not\s+graded|ungraded', re.IGNORECASE), 'На проверке'),
    (re.compile(r'прикреплен|attached', re.IGNORECASE), 'Прикреплено'),
    (re.compile(r'на\s+проверк|отправлен\s+на\s+проверку|submitted\s+for\s+grading', re.IGNORECASE), 'На проверке'),
    (re.compile(r'черновик|draft', re.IGNORECASE), 'Черновик'),
    (re.compile(r'\bсдано\b|\bоценено\b|\bgraded\b|\bcomplete\b|зачтено|зачёт|отлично|хорошо|удовлетворительно', re.IGNORECASE), 'Сдано'),
)


def _normalize_grade_status(status: str, grade_text: str, grade_num) -> str:
    """«Сдано» без оценки — это прикреплённая, но ещё не оценённая работа."""
    if status == 'Сдано' and grade_num is None:
        if (grade_text or '').strip() in ('', '—', '-', '–'):
            return 'Прикреплено'
    return status


def _normalize_stats_data(data):
    """Приводит статусы в старом кэше к актуальным названиям."""
    if not isinstance(data, list):
        return data
    for course in data:
        if not isinstance(course, dict):
            continue
        for act in course.get('assignments', []) or []:
            if isinstance(act, dict):
                act['status'] = _normalize_grade_status(
                    act.get('status', ''), act.get('grade', ''), act.get('grade_num')
                )
    return data



def _merge_partial_courses(result, cached_data):
    """Оставляет в кэше курсы, которые не удалось перепарсить при частичном сбое."""
    if not isinstance(cached_data, dict):
        return result
    base = cached_data.get('data', [])
    if not isinstance(base, list):
        return result
    by_id = {str(c.get('id')): c for c in result if isinstance(c, dict)}
    merged = []
    seen = set()
    for c in base:
        if not isinstance(c, dict):
            continue
        cid = str(c.get('id'))
        if cid in by_id:
            merged.append(by_id[cid])
            seen.add(cid)
        else:
            merged.append(c)
    for c in result:
        cid = str(c.get('id'))
        if cid not in seen:
            merged.append(c)
    return merged


def _course_timestamp_map(items, fresh_ids, fresh_ts, old_map, old_ts):
    """Время обновления по каждому курсу: один предмет не освежает остальные."""
    old_map = old_map if isinstance(old_map, dict) else {}

    def old_for(course_id):
        try:
            return float(old_map.get(str(course_id)))
        except (TypeError, ValueError):
            return old_ts

    return {
        str(c.get('id')): (fresh_ts if str(c.get('id')) in fresh_ids else old_for(c.get('id')))
        for c in items
        if isinstance(c, dict) and c.get('id') is not None
    }



def _is_login_url(url):
    """Moodle уводит на SSO или на свою страницу входа при истёкшей сессии."""
    u = (url or '').lower()
    return 'auth.sevsu.ru' in u or 'login/index.php' in u


def _session_is_authenticated(session):
    """True — сессия жива, False — истекла, None — сеть недоступна."""
    try:
        resp = session.get(f"{MOODLE_URL}/my/", timeout=10)
        return not _is_login_url(resp.url)
    except Exception as e:
        _log_error("attendance: auth probe failed", exc=e)
        return None


def _latest_course_timestamp(course_ts, fallback):
    """Верхний timestamp — время последнего обновления любых данных."""
    return max(course_ts.values()) if course_ts else fallback


def _cached_timestamp(cached_data):
    """Дата кэша для UI: самый свежий курс, а не самый старый."""
    if not isinstance(cached_data, dict):
        return 0
    try:
        ts = float(cached_data.get("timestamp", 0) or 0)
    except (TypeError, ValueError):
        ts = 0
    course_ts = cached_data.get("course_timestamps")
    if isinstance(course_ts, dict):
        ts = _latest_course_timestamp(course_ts, ts)
    return ts


def _now_moscow():
    """Текущее время по Москве без зависимости от часового пояса ОС."""
    return datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(hours=3)


def _parse_hhmm(value):
    """«08:30» / «8:30» → минуты от полуночи, иначе None."""
    m = re.match(r'^\s*(\d{1,2}):(\d{2})', str(value or ''))
    if not m:
        return None
    hours, minutes = int(m.group(1)), int(m.group(2))
    if hours > 23 or minutes > 59:
        return None
    return hours * 60 + minutes


def _attendance_url_ok(url):
    return bool(re.match(r'^https://do\.sevsu\.ru/mod/attendance/view\.php\?id=\d+$', str(url or '')))


def _normalize_key(value):
    return re.sub(r'[^a-zа-я0-9]+', '', str(value or '').lower().replace('ё', 'е'))


def _course_matches_subject(course_key, subject_key):
    """Достаточно ли похожи название курса Moodle и предмет из расписания."""
    course_key = _normalize_key(course_key)
    subject_key = _normalize_key(subject_key)
    if not course_key or not subject_key:
        return False
    if subject_key in course_key or course_key in subject_key:
        return True
    if len(subject_key) >= 12 and len(course_key) >= 12:
        return subject_key[:12] == course_key[:12]
    return False


def _attendance_session_start(html, now=None):
    """Начало сегодняшней сессии (минуты) по таблице посещаемости.

    Moodle показывает строки вида «5.12.26 (Sat) | 14 - 15:30».
    Возвращает None, если сегодняшней сессии на странице нет: значит,
    отмечать нечего, даже если ссылка почему-то осталась.
    """
    now = now or _now_moscow()
    now_minutes = now.hour * 60 + now.minute
    starts = []
    for row in re.findall(r'<tr\b.*?</tr>', html or '', re.IGNORECASE | re.DOTALL):
        text = unescape(re.sub(r'<[^>]+>', ' ', row))
        date_match = re.search(r'\b(\d{1,2})\.(\d{1,2})\.(\d{2,4})\b', text)
        if not date_match:
            continue
        day, month, year = (int(date_match.group(i)) for i in range(1, 4))
        if year < 100:
            year += 2000
        if (day, month, year) != (now.day, now.month, now.year):
            continue
        time_match = re.search(
            r'\b(\d{1,2})(?::(\d{2}))?\s*[-–]\s*(\d{1,2}):(\d{2})',
            text,
        )
        if time_match:
            starts.append(int(time_match.group(1)) * 60 + int(time_match.group(2) or 0))
    # В день может быть несколько пар. Берём ближайшую уже начавшуюся:
    # в 15:45 это пара 15:40, а не первая пара дня.
    suitable = [start for start in starts if start <= now_minutes]
    return max(suitable) if suitable else None


def _find_attendance_mark_link(html):
    """Ссылка на форму самоотметки на странице посещаемости."""
    if _HAS_BS4:
        try:
            soup = BeautifulSoup(html, 'lxml')
            for a in soup.find_all('a', href=True):
                href = a['href']
                if 'attendance.php' in href and re.search(r'[?&]sessid=\d+', href):
                    return unescape(href)
        except Exception:
            pass
    for m in re.finditer(r'<a[^>]+href="([^"]+)"', html, re.IGNORECASE):
        href = unescape(m.group(1))
        if 'attendance.php' in href and re.search(r'[?&]sessid=\d+', href):
            return href
    return ''


def _input_attr(tag, name):
    m = re.search(r'\b' + re.escape(name) + r'="([^"]*)"', tag, re.IGNORECASE)
    return unescape(m.group(1)) if m else ''


def _parse_attendance_form(html):
    """Достаёт поля формы «Присутствовал/Опоздал/Не был» со страницы attendance.php."""
    if _HAS_BS4:
        try:
            soup = BeautifulSoup(html, 'lxml')
            form = None
            for f in soup.find_all('form'):
                if 'attendance.php' in (f.get('action') or ''):
                    form = f
                    break
            if form is None:
                return None
            action = form.get('action') or '/mod/attendance/attendance.php'
            sessid = form.find('input', {'name': 'sessid'})
            sesskey = form.find('input', {'name': 'sesskey'})
            status_id = ''
            for inp in form.find_all('input', {'type': 'radio'}):
                if inp.get('name') != 'status':
                    continue
                label = inp.find_parent('label')
                if label is None and inp.get('id'):
                    label = form.find('label', {'for': inp.get('id')})
                text = label.get_text(' ', strip=True) if label else ''
                if not text:
                    sibling = inp.find_next_sibling(string=True)
                    text = str(sibling or '')
                if 'присутств' in text.lower():
                    status_id = inp.get('value') or ''
                    break
            submit = form.find(['input', 'button'], {'type': 'submit'})
            return {
                'action': urljoin(MOODLE_URL + '/', action),
                'sessid': (sessid.get('value') or '') if sessid else '',
                'sesskey': (sesskey.get('value') or '') if sesskey else '',
                'status_id': status_id,
                'submit_name': (submit.get('name') or '') if submit else '',
                'submit_value': (submit.get('value') or '') if submit else '',
            }
        except Exception:
            pass

    form_match = None
    for candidate in re.finditer(r'<form\b[^>]*>(.*?)</form>', html, re.IGNORECASE | re.DOTALL):
        body = candidate.group(1)
        if re.search(r'name="sessid"', body, re.IGNORECASE) and \
                re.search(r'name="status"', body, re.IGNORECASE):
            form_match = candidate
            break
    if not form_match:
        return None
    form_html = form_match.group(1)
    action_match = re.search(r'\baction="([^"]*)"', form_match.group(0), re.IGNORECASE)
    action = unescape(action_match.group(1)) if action_match else ''
    sessid = re.search(r'<input[^>]+name="sessid"[^>]*>', form_html, re.IGNORECASE)
    sesskey = re.search(r'<input[^>]+name="sesskey"[^>]*>', form_html, re.IGNORECASE)

    # Moodle рисует радио как <input id="id_status_7"><label for="id_status_7">,
    # а не вложенным в label, поэтому ищем текст по id.
    label_texts = {}
    for lm in re.finditer(r'<label[^>]*for="([^"]+)"[^>]*>(.*?)</label>',
                          form_html, re.IGNORECASE | re.DOTALL):
        label_texts[lm.group(1)] = _clean_html(lm.group(2))

    status_id = ''
    for radio in re.finditer(r'<input[^>]+type="radio"[^>]*>', form_html, re.IGNORECASE):
        tag = radio.group(0)
        if _input_attr(tag, 'name') != 'status':
            continue
        radio_id = _input_attr(tag, 'id')
        text = label_texts.get(radio_id, '')
        if not text:
            # Запасной вариант: label, внутри которого лежит этот input
            # (текст может быть и до, и после самого input).
            before = form_html[:radio.start()]
            opens = list(re.finditer(r'<label[^>]*>', before, re.IGNORECASE))
            if opens:
                last_open = opens[-1]
                tail = before[last_open.end():]
                if not re.search(r'</label>', tail, re.IGNORECASE):
                    close = form_html.lower().find('</label>', radio.end())
                    if close != -1:
                        text = _clean_html(form_html[last_open.end():close])
        if 'присутств' in text.lower():
            status_id = _input_attr(tag, 'value')
            break

    submit = re.search(r'<(?:input|button)\b[^>]*type="submit"[^>]*>',
                       form_html, re.IGNORECASE)
    return {
        'action': urljoin(MOODLE_URL + '/', action or '/mod/attendance/attendance.php'),
        'sessid': _input_attr(sessid.group(0), 'value') if sessid else '',
        'sesskey': _input_attr(sesskey.group(0), 'value') if sesskey else '',
        'status_id': status_id,
        'submit_name': _input_attr(submit.group(0), 'name') if submit else '',
        'submit_value': _input_attr(submit.group(0), 'value') if submit else '',
    }


def _mark_attendance(session, attendance_url, enforce_window=False, now=None):
    """Ставит «Присутствовал» теми же полями, что и форма Moodle.

    enforce_window=True — отметить можно только в первые 15 минут
    сегодняшней сессии; начало берём со страницы Moodle, а не от клиента.
    """
    try:
        view = session.get(attendance_url, timeout=15)
        view.encoding = 'utf-8'
        if _is_login_url(view.url):
            return {'status': 'auth'}
        if enforce_window:
            now = now or _now_moscow()
            start = _attendance_session_start(view.text, now)
            if start is None:
                return {'status': 'no_session'}
            minutes = now.hour * 60 + now.minute
            if minutes < start or minutes > start + 15:
                return {'status': 'outside_window'}
        link = _find_attendance_mark_link(view.text)
        if not link:
            return {'status': 'no_open'}
        form_url = urljoin(attendance_url, link)
        form_page = session.get(form_url, timeout=15)
        form_page.encoding = 'utf-8'
        if _is_login_url(form_page.url):
            return {'status': 'auth'}
        form = _parse_attendance_form(form_page.text)
        if not form or not form.get('sessid') or not form.get('status_id'):
            return {'status': 'unavailable'}
        payload = {
            'sessid': form['sessid'],
            'sesskey': form['sesskey'],
            'status': form['status_id'],
        }
        if form.get('submit_name'):
            payload[form['submit_name']] = form.get('submit_value') or '1'
        result = session.post(form['action'], data=payload, timeout=15, allow_redirects=True)
        result.encoding = 'utf-8'
        if _is_login_url(result.url):
            return {'status': 'auth'}
        text = result.text or ''
        if 'attendance_already_submitted' in text:
            return {'status': 'already'}
        if 'attendance.php' in (result.url or ''):
            return {'status': 'failed'}
        return {'status': 'marked'}
    except Exception as e:
        _log_error("attendance: mark failed", exc=e)
        return {'status': 'error'}


def _status_from_text(text: str) -> str:
    """Возвращает статус по тексту ячейки ('' если не распознан)."""
    for pattern, status in _STATUS_RULES:
        if pattern.search(text or ''):
            return status
    return ''


def _cell_grade(cell: str):
    """Извлекает (grade_text, grade_num) из ячейки оценки.

    Ячейки с процентами и весами игнорируются — раньше именно они
    часто попадали в «оценку» (последняя числовая колонка справа).
    """
    if not cell:
        return "—", None
    clean = cell.strip()
    if not clean or clean in ('-', '—', '–'):
        return "—", None
    if '%' in clean or re.search(r'вес|weight', clean, re.IGNORECASE):
        return "—", None
    m = re.fullmatch(r'\s*(\d+(?:[.,]\d+)?)\s*(?:/\s*(\d+(?:[.,]\d+)?))?\s*(?:\(.*\))?\s*', clean)
    if not m:
        # Текстовые оценки: «Зачтено», «Отлично», «Хорошо», …
        low = clean.lower()
        words = (
            ('неудовлетворительно', 'Неудовлетворительно', 2.0),
            ('удовлетворительно', 'Удовлетворительно', 3.0),
            ('отлично', 'Отлично', 5.0),
            ('хорошо', 'Хорошо', 4.0),
            ('зачёт', 'Зачтено', None),
            ('зачет', 'Зачтено', None),
            ('зачтено', 'Зачтено', None),
        )
        for needle, text, num in words:
            if needle in low:
                return text, num
        return "—", None
    num = m.group(1).replace(',', '.')
    grade_text = clean.replace(',', '.')
    try:
        return grade_text, float(num)
    except ValueError:
        return grade_text, None


def _parse_gradebook_bs4(html: str) -> dict:
    """Парсит таблицу оценок на /grade/report/overview/index.php.

    Возвращает {assign_id: {name, status, grade, grade_num}}.
    Колонка оценки определяется по заголовку таблицы, а не «первое
    число справа»: иначе вес работы или процент становились оценкой.
    """
    if not _HAS_BS4:
        return {}
    try:
        soup = BeautifulSoup(html, 'lxml')
    except Exception as e:
        _log_error("bs4: failed to parse gradebook", exc=e)
        return {}

    result = {}
    for table in soup.find_all('table'):
        headers = []
        for tr in table.find_all('tr'):
            ths = tr.find_all('th')
            if ths and not tr.find('a', href=re.compile(r'/mod/assign/view\.php\?id=\d+')):
                headers = [_clean_html(th.get_text(' ', strip=True)).lower() for th in ths]
                continue

            link = tr.find('a', href=re.compile(r'/mod/assign/view\.php\?id=\d+'))
            if not link:
                continue
            m = re.search(r'id=(\d+)', link.get('href', ''))
            if not m:
                continue
            aid = m.group(1)
            aname = _clean_html(link.get_text(' ', strip=True))
            cells = [_clean_html(td.get_text(' ', strip=True)) for td in tr.find_all('td')]
            if not cells:
                continue

            grade_idx = None
            status_idx = None
            for i, h in enumerate(headers):
                if grade_idx is None and re.search(r'оценк|итог|балл|\bgrade\b', h):
                    grade_idx = i
                if status_idx is None and re.search(r'статус|\bstatus\b', h):
                    status_idx = i

            grade_text, grade_num = "—", None
            if grade_idx is not None and grade_idx < len(cells):
                grade_text, grade_num = _cell_grade(cells[grade_idx])
            if grade_num is None and grade_text == "—":
                # Fallback без заголовков: справа налево, пропуская
                # проценты, веса и текстовые статусы.
                for c in reversed(cells):
                    g_text, g_num = _cell_grade(c)
                    if g_num is not None:
                        grade_text, grade_num = g_text, g_num
                        break

            status = ''
            if status_idx is not None and status_idx < len(cells):
                status = _status_from_text(cells[status_idx])
            if not status:
                # Первая ячейка — название работы (в нём бывает «(не сдано)»),
                # ячейку оценки тоже не считаем статусом.
                for idx, c in enumerate(cells):
                    if idx == 0 or idx == grade_idx:
                        continue
                    if grade_text != "—" and c == grade_text:
                        continue
                    status = _status_from_text(c)
                    if status:
                        break
            if not status:
                status = 'Сдано' if (grade_num is not None or grade_text != "—") else 'Не сдано'
            status = _normalize_grade_status(status, grade_text, grade_num)

            result[aid] = {
                "name": aname,
                "status": status,
                "grade": grade_text,
                "grade_num": grade_num,
            }
    return result


def _parse_gradebook_regex(html: str) -> dict:
    """Fallback, если bs4/lxml не установлены."""
    result = {}
    tr_pattern = re.compile(r'<tr[^>]*>(.*?)</tr>', re.IGNORECASE | re.DOTALL)
    for tr_match in tr_pattern.finditer(html):
        tr_html = tr_match.group(1)
        assign_link = re.search(
            r'href="[^"]*?/mod/assign/view\.php\?id=(\d+)"[^>]*>(.*?)</a>',
            tr_html, re.IGNORECASE | re.DOTALL,
        )
        if not assign_link:
            continue
        aid = assign_link.group(1)
        aname = _clean_html(assign_link.group(2))
        tds = re.findall(r'<td[^>]*>(.*?)</td>', tr_html, re.IGNORECASE | re.DOTALL)
        cells = [_clean_html(td) for td in tds]

        grade_text, grade_num = "—", None
        for c in reversed(cells):
            g_text, g_num = _cell_grade(c)
            if g_num is not None:
                grade_text, grade_num = g_text, g_num
                break

        status = ''
        for idx, c in enumerate(cells):
            if idx == 0:
                continue
            if grade_text != "—" and c == grade_text:
                continue
            status = _status_from_text(c)
            if status:
                break
        if not status:
            status = 'Сдано' if (grade_num is not None or grade_text != "—") else 'Не сдано'
        status = _normalize_grade_status(status, grade_text, grade_num)

        result[aid] = {
            "name": aname,
            "status": status,
            "grade": grade_text,
            "grade_num": grade_num,
        }
    return result


def _parse_gradebook(html: str) -> dict:
    """Пытается BS4, падает на регэксп."""
    if _HAS_BS4:
        parsed = _parse_gradebook_bs4(html)
        # Если BS4 вернул пусто, а регэксп что-то находит — вероятно,
        # вёрстка нестандартная. Не смешиваем результаты: если BS4
        # нашёл хоть что-то, доверяем ему.
        if parsed:
            return parsed
    return _parse_gradebook_regex(html)


# ============================================================
#  ЭНДПОИНТЫ
# ============================================================

@moodle_bp.route('/api/moodle/status', methods=['GET'])
def get_status():
    if not os.path.exists(COOKIES_FILE):
        return jsonify({"logged_in": False})
    session = _get_session()
    try:
        r = session.get(f"{MOODLE_URL}/my/", timeout=10)
        if "auth.sevsu.ru" in r.url or "login/index.php" in r.url:
            _clear_cookies_file()
            return jsonify({"logged_in": False})
        return jsonify({"logged_in": True})
    except Exception as e:
        _log_error("status check failed", exc=e)
        return jsonify({"logged_in": False})
    finally:
        session.close()

@moodle_bp.route('/api/moodle/login', methods=['POST'])
def login():
    data = request.get_json(silent=True) or {}
    if not isinstance(data, dict):
        return jsonify({"error": "Некорректный запрос"}), 400
    username = data.get('username')
    password = data.get('password')
    if not isinstance(username, str) or not isinstance(password, str) or not username.strip() or not password:
        return jsonify({"error": "Введите логин и пароль"}), 400
    username = username.strip()

    session = _build_session()

    try:
        r = session.get(f"{MOODLE_URL}/login/index.php", timeout=15)
        match = _safe_re_search(r'href="([^"]*auth/oauth2/login\.php[^"]*)"', r.text, context='login: SSO button link')
        if not match:
            return jsonify({"error": "Не нашли кнопку входа через СевГУ"}), 500

        sso_url = match.group(1).replace("&amp;", "&")
        r = session.get(sso_url, timeout=15)

        action_match = _safe_re_search(r'<form[^>]+action="([^"]+)"', r.text, context='login: Keycloak form action')
        if not action_match:
            return jsonify({"error": "Не нашли форму Keycloak"}), 500

        form_action = action_match.group(1).replace("&amp;", "&")
        if form_action.startswith("/"):
            form_action = "https://auth.sevsu.ru" + form_action

        inputs = re.findall(r'<input[^>]+name="([^"]+)"[^>]*value="([^"]*)"', r.text)
        form_data = {name: value for name, value in inputs}
        form_data["username"] = username
        form_data["password"] = password
        form_data.setdefault("credentialId", "")

        r = session.post(form_action, data=form_data, allow_redirects=True, timeout=15)

        # Успех — это не «любой URL без auth.sevsu.ru», а рабочая сессия Moodle.
        final_url = (r.url or '').lower()
        if "auth.sevsu.ru" in final_url or "login/index.php" in final_url:
            return jsonify({"error": "Неверный логин или пароль"}), 401

        probe = session.get(f"{MOODLE_URL}/my/", timeout=15)
        probe_url = (probe.url or '').lower()
        if "auth.sevsu.ru" in probe_url or "login/index.php" in probe_url:
            return jsonify({"error": "Не удалось войти в Moodle"}), 401

        cookies = {c.name: c.value for c in session.cookies}
        _atomic_write_json(COOKIES_FILE, cookies)

        if os.path.exists(CACHE_FILE):
            os.remove(CACHE_FILE)

        return jsonify({"success": True})
    except Exception as e:
        _log_error("login failed", exc=e)
        return jsonify({"error": str(e)}), 500
    finally:
        session.close()

@moodle_bp.route('/api/moodle/logout', methods=['POST'])
def logout():
    for file in [COOKIES_FILE, CACHE_FILE]:
        if os.path.exists(file):
            try:
                os.remove(file)
            except OSError:
                pass
    return jsonify({"success": True})

@moodle_bp.route('/api/moodle/cancel', methods=['POST'])
def cancel_moodle_scrape():
    global _cancel_scrape
    _cancel_scrape = True
    return jsonify({"success": True})

@moodle_bp.route('/api/moodle/attendance/auto', methods=['POST'])
@limiter.limit("30 per minute")
def auto_mark_attendance():
    """Автоотметка «Присутствовал» с началом пары.

    Сканирует активности из кэша и отправляет ту же форму самоотметки,
    что и студент в Moodle. Доступность кнопки и статусов определяет
    сам Moodle — обходить его ограничения мы не пытаемся.
    """
    data = request.get_json(silent=True) or {}
    if not isinstance(data, dict):
        return jsonify({"error": "Некорректный запрос", "status": "bad_request"}), 400
    if not os.path.exists(COOKIES_FILE):
        return jsonify({"error": "Нужно войти в Pro-режим", "status": "auth"}), 401

    session = _get_session()
    try:
        auth_state = _session_is_authenticated(session)
        if auth_state is False:
            _clear_cookies_file()
            return jsonify({"error": "Сессия Moodle истекла — войдите заново",
                            "status": "auth"}), 401
        if auth_state is None:
            return jsonify({"error": "Нет связи с Moodle", "status": "network"}), 503

        urls = []
        seen_urls = set()
        subject_key = _normalize_key(data.get('subject'))
        if not subject_key:
            return jsonify({"error": "Нужен предмет", "status": "bad_request"}), 400
        try:
            if os.path.exists(CACHE_FILE):
                with open(CACHE_FILE, 'r', encoding='utf-8') as f:
                    cache = json.load(f)
                for course in cache.get('data', []) or []:
                    if not isinstance(course, dict):
                        continue
                    course_name = str(course.get('name') or '')
                    course_key = _normalize_key(course_name)
                    for att in (course.get('attendance') or []):
                        url = att.get('url') if isinstance(att, dict) else ''
                        if _attendance_url_ok(url) and url not in seen_urls:
                            seen_urls.add(url)
                            urls.append((url, course_key))
        except Exception as e:
            _log_error("attendance: failed to read cache", exc=e)

        if not urls:
            return jsonify({"status": "no_attendance"})

        # Отмечаем только курс, соответствующий текущему предмету.
        # Сканировать чужие курсы нельзя: у них может быть открыта
        # своя сессия, и тогда отметка уйдёт не туда.
        if subject_key:
            urls = [
                pair for pair in urls
                if _course_matches_subject(pair[1], subject_key)
            ]
            if not urls:
                return jsonify({"status": "no_open"})

        deadline = time.monotonic() + 20
        saw_unavailable = False
        now = _now_moscow()
        for url, _ in urls[:30]:
            if time.monotonic() > deadline:
                break
            result = _mark_attendance(
                session, url, enforce_window=True, now=now,
            )
            status = result.get('status')
            if status == 'auth':
                _clear_cookies_file()
                return jsonify({"error": "Сессия Moodle истекла — войдите заново",
                                "status": "auth"}), 401
            if status in ('marked', 'already'):
                return jsonify({"status": status})
            if status == 'outside_window':
                # У одного предмета может быть несколько активностей
                # посещаемости; проверяем следующую, а не сдаёмся сразу.
                saw_unavailable = True
                continue
            if status in ('unavailable', 'no_session'):
                saw_unavailable = True
        if saw_unavailable:
            return jsonify({"status": "unavailable"})
        return jsonify({"status": "no_open"})
    finally:
        session.close()

@moodle_bp.route('/api/moodle/stats', methods=['GET'])
def get_stats():
    global _cancel_scrape
    force = request.args.get('force') == '1'
    only_course_id = (request.args.get('course_id') or '').strip()
    if only_course_id and not only_course_id.isdigit():
        return jsonify({"error": "Некорректный курс"}), 400

    cached_data = None
    if os.path.exists(CACHE_FILE):
        try:
            with open(CACHE_FILE, "r", encoding="utf-8") as f:
                cached_data = json.load(f)
        except Exception as e:
            _log_error("failed to read stats cache", exc=e)

    cached_ts = _cached_timestamp(cached_data)

    def _cached_response(stale=False, reason=''):
        return jsonify({
            "data": _normalize_stats_data(cached_data.get("data", [])) if isinstance(cached_data, dict) else [],
            "timestamp": cached_ts,
            "stale": stale,
            "reason": reason,
        })

    cache_age = None
    if isinstance(cached_data, dict):
        if cached_ts:
            cache_age = time.time() - cached_ts
    cache_fresh = cache_age is not None and 0 <= cache_age < STATS_CACHE_TTL

    # Без принудительного обновления всегда отдаём сохранённый кэш,
    # даже устаревший: Pro-режим должен показывать последние данные
    # с сайта, не дёргая Moodle при каждом входе.
    if not force:
        if cached_data:
            return _cached_response(stale=not cache_fresh, reason='cache')
        return jsonify({"data": [], "timestamp": 0, "stale": True, "empty": True})

    if not _scrape_lock.acquire(blocking=False):
        if cached_data:
            return _cached_response(stale=True, reason='busy')
        return jsonify({"error": "Обновление уже выполняется, подождите"}), 429

    _cancel_scrape = False
    session = None
    had_errors = False

    try:
        session = _get_session()
        r_my = session.get(f"{MOODLE_URL}/my/", timeout=15)
        r_my.raise_for_status()
        if _is_login_url(r_my.url):
            _clear_cookies_file()
            return jsonify({"error": "Сессия устарела"}), 401

        # --- 1. Получаем список курсов ---
        courses = []
        courses_api_ok = False
        sesskey_match = re.search(r'"sesskey":"([^"]+)"', r_my.text)
        sesskey = sesskey_match.group(1) if sesskey_match else ""

        if sesskey:
            api_url = f"{MOODLE_URL}/lib/ajax/service.php?sesskey={sesskey}&info=core_course_get_enrolled_courses_by_timeline_classification"
            payload = [{"index": 0, "methodname": "core_course_get_enrolled_courses_by_timeline_classification", "args": {"offset": 0, "limit": 0, "classification": "all", "sort": "fullname"}}]
            try:
                r_api = session.post(api_url, json=payload, timeout=15)
                r_api.raise_for_status()
                api_data = r_api.json()
                if api_data and not api_data[0].get('error'):
                    courses_api_ok = True
                    raw_courses = api_data[0].get('data', {}).get('courses', [])
                    for c in raw_courses:
                        courses.append({"id": str(c['id']), "name": c['fullname']})
            except Exception as e:
                _log_error("stats: AJAX course list failed", exc=e)
                had_errors = True

        if not courses:
            course_pattern = re.compile(
                r'<a[^>]+href="[^"]*?/course/view\.php\?id=(\d+)"[^>]*>(.*?)</a>',
                re.IGNORECASE | re.DOTALL,
            )
            seen_courses = set()
            for match in course_pattern.finditer(r_my.text):
                cid = match.group(1)
                name = _clean_html(match.group(2))
                if name and len(name) > 3 and cid not in seen_courses:
                    seen_courses.add(cid)
                    courses.append({"id": cid, "name": name})
            if courses:
                courses_api_ok = True

        if only_course_id:
            courses = [c for c in courses if str(c.get('id')) == only_course_id]
            if not courses and isinstance(cached_data, dict):
                for c in cached_data.get('data', []) or []:
                    if isinstance(c, dict) and str(c.get('id')) == only_course_id:
                        courses = [{"id": str(c.get('id')), "name": c.get('name') or 'Предмет'}]
                        break
            if not courses:
                return jsonify({"error": "Предмет не найден в Moodle"}), 404

        if not courses:
            if not courses_api_ok:
                # Не смогли понять страницу — не выдаём это за «нет курсов».
                if cached_data:
                    return _cached_response(stale=True, reason='no_courses')
                return jsonify({"error": "Не удалось получить список курсов Moodle"}), 502
            return jsonify({"data": [], "timestamp": time.time(), "empty": True})

        # --- 2. Дедлайны из Календаря ---
        calendar_deadlines = {}
        if sesskey:
            course_ids = [int(c['id']) for c in courses]
            api_url = f"{MOODLE_URL}/lib/ajax/service.php?sesskey={sesskey}&info=core_calendar_get_action_events_by_courses"
            payload = [{"index": 0, "methodname": "core_calendar_get_action_events_by_courses", "args": {"courseids": course_ids, "limitnum": 100}}]
            try:
                r_cal = session.post(api_url, json=payload, timeout=15)
                cal_data = r_cal.json()
                if cal_data and not cal_data[0].get('error'):
                    for ev in cal_data[0].get('data', {}).get('events', []):
                        if ev.get('modulename') != 'assign':
                            continue
                        # В событиях календаря instance — это id назначения
                        # (assign), а задания в курсе адресуются по cmid.
                        # Берём cmid из URL события, иначе дедлайны не
                        # находились вообще.
                        ev_url = str(ev.get('url') or '')
                        if not ev_url and isinstance(ev.get('action'), dict):
                            ev_url = str(ev['action'].get('url') or '')
                        id_match = re.search(r'/mod/(?:assign|quiz)/view\.php\?id=(\d+)', ev_url)
                        aid = id_match.group(1) if id_match else str(ev.get('instance') or '')
                        due_ts = ev.get('timesort') or ev.get('due')
                        if aid and due_ts:
                            try:
                                dt = datetime.fromtimestamp(float(due_ts))
                            except (TypeError, ValueError, OSError):
                                continue
                            calendar_deadlines[aid] = {
                                "due": dt.strftime('%d.%m.%Y'),
                                "due_iso": dt.strftime('%Y-%m-%d'),
                            }
            except Exception as e:
                _log_error("stats: Calendar API failed", exc=e)

        # --- 3. Общая ведомость оценок (BS4 + fallback) ---
        gradebook_data = {}
        try:
            r_grade = session.get(f"{MOODLE_URL}/grade/report/overview/index.php", timeout=20)
            r_grade.raise_for_status()
            if "auth.sevsu.ru" in r_grade.url:
                had_errors = True
            else:
                gradebook_data = _parse_gradebook(r_grade.text)
        except Exception as e:
            _log_error("stats: gradebook request failed", exc=e)
            had_errors = True

        # --- 4. Гибридный сбор: идём по курсам, ищем пропущенные лабы ---
        result = []
        auth_redirects = 0
        for c in courses:
            if _cancel_scrape:
                return jsonify({"error": "Cancelled"}), 499

            c_res = {"id": c["id"], "name": c["name"], "assignments": [], "attendance": []}

            try:
                cr = session.get(f"{MOODLE_URL}/course/view.php?id={c['id']}", timeout=15)
                cr.raise_for_status()
            except Exception as e:
                _log_error(f"stats: course {c['id']} request failed", exc=e)
                had_errors = True
                continue
            _random_sleep()
            if _cancel_scrape:
                return jsonify({"error": "Cancelled"}), 499
            if _is_login_url(cr.url):
                auth_redirects += 1
                had_errors = True
                continue

            act_pattern = re.compile(
                r'<a[^>]+href="[^"]*?/mod/(assign|quiz)/view\.php\?id=(\d+)"[^>]*>(.*?)</a>',
                re.IGNORECASE | re.DOTALL,
            )
            seen_acts = set()

            for amatch in act_pattern.finditer(cr.text):
                mod_type = amatch.group(1).lower()
                mod_id = amatch.group(2)
                act_name = _clean_html(amatch.group(3))
                act_name = re.sub(r'\s+(Задание|Тест)$', '', act_name, flags=re.IGNORECASE)

                if not act_name or mod_id in seen_acts:
                    continue
                seen_acts.add(mod_id)

                act_res = {
                    "id": mod_id,
                    "type": mod_type,
                    "name": act_name,
                    "status": "—",
                    "grade": "—",
                    "due": "",
                    "due_iso": "",
                    "grade_num": None,
                }

                if mod_id in calendar_deadlines:
                    act_res["due"] = calendar_deadlines[mod_id]["due"]
                    act_res["due_iso"] = calendar_deadlines[mod_id]["due_iso"]

                if mod_type == "assign":
                    if mod_id in gradebook_data:
                        gb = gradebook_data[mod_id]
                        act_res["status"] = gb["status"]
                        act_res["grade"] = gb["grade"]
                        act_res["grade_num"] = gb["grade_num"]
                    else:
                        if _cancel_scrape:
                            return jsonify({"error": "Cancelled"}), 499
                        _random_sleep()
                        try:
                            ar = session.get(f"{MOODLE_URL}/mod/assign/view.php?id={mod_id}", timeout=15)
                            ar.raise_for_status()
                        except Exception as e:
                            _log_error(f"stats: assign {mod_id} request failed", exc=e)
                            had_errors = True
                            c_res["assignments"].append(act_res)
                            continue
                        if _cancel_scrape:
                            return jsonify({"error": "Cancelled"}), 499
                        if "auth.sevsu.ru" in ar.url:
                            had_errors = True
                            continue

                        if "submissiongraded" in ar.text or "Оценено" in ar.text:
                            act_res["status"] = "Сдано"
                        elif "submissionstatussubmitted" in ar.text or "Отправлено для оценивания" in ar.text:
                            act_res["status"] = "На проверке"
                        elif "submissionstatusnotsubmitted" in ar.text or "Не сдано" in ar.text:
                            act_res["status"] = "Не сдано"
                        elif "Черновик" in ar.text:
                            act_res["status"] = "Черновик"
                        else:
                            act_res["status"] = "Ожидает"

                        grade_match = re.search(
                            r'Оценка\s*</(?:th|td)>\s*<td[^>]*>(.*?)</td>',
                            ar.text, re.DOTALL | re.IGNORECASE,
                        )
                        if not grade_match:
                            grade_match = re.search(
                                r'class="[^"]*\bgrade\b[^"]*"[^>]*>(.*?)</td>',
                                ar.text, re.DOTALL | re.IGNORECASE,
                            )
                        if grade_match:
                            act_res["grade"], act_res["grade_num"] = _parse_grade_value(
                                grade_match.group(1)
                            )
                else:
                    act_res["status"] = "Тест"

                if mod_type == "assign":
                    # Свежий парсинг тоже должен трактовать «Сдано» без
                    # оценки как «Прикреплено», иначе бейдж и счётчик
                    # расходятся, а дедлайн не синхронизируется.
                    act_res["status"] = _normalize_grade_status(
                        act_res.get("status", ""),
                        act_res.get("grade", ""),
                        act_res.get("grade_num"),
                    )

                c_res["assignments"].append(act_res)

            # Посещаемость: ссылки на модули attendance в курсе.
            att_pattern = re.compile(
                r'<a[^>]+href="[^"]*?/mod/attendance/view\.php\?id=(\d+)"[^>]*>(.*?)</a>',
                re.IGNORECASE | re.DOTALL,
            )
            seen_att = set()
            for amatch in att_pattern.finditer(cr.text):
                att_id = amatch.group(1)
                att_name = _clean_html(amatch.group(2))
                if att_id in seen_att:
                    continue
                seen_att.add(att_id)
                c_res["attendance"].append({
                    "id": att_id,
                    "name": att_name or "Посещаемость",
                    "url": f"{MOODLE_URL}/mod/attendance/view.php?id={att_id}",
                })

            if c_res["assignments"] or c_res["attendance"]:
                result.append(c_res)

        # Все страницы курсов увели на вход — сессия недействительна.
        if courses and auth_redirects == len(courses):
            _clear_cookies_file()
            return jsonify({"error": "Сессия устарела"}), 401

        # --- 5. Кэш ---
        ts = time.time()
        old_timestamps = {}
        old_timestamp = ts
        if isinstance(cached_data, dict):
            raw_ts = cached_data.get("course_timestamps")
            old_timestamps = raw_ts if isinstance(raw_ts, dict) else {}
            try:
                old_timestamp = float(cached_data.get("timestamp", ts) or ts)
            except (TypeError, ValueError):
                old_timestamp = ts

        def _cache_timestamps(items, fresh_ids):
            # Время обновления храним по каждому курсу: обновление одного
            # предмета не должно «освежать» остальные.
            return _course_timestamp_map(
                items, {str(i) for i in fresh_ids}, ts, old_timestamps, old_timestamp
            )

        if only_course_id:
            if not result and had_errors:
                return jsonify({"error": "Не удалось обновить предмет"}), 502
            base = cached_data.get('data', []) if isinstance(cached_data, dict) else []
            base = base if isinstance(base, list) else []
            new_item = result[0] if result else {
                "id": only_course_id,
                "name": next((c.get('name') for c in base if str(c.get('id')) == only_course_id), 'Предмет'),
                "assignments": [],
                "attendance": [],
            }
            merged = []
            replaced = False
            for c in base:
                if isinstance(c, dict) and str(c.get('id')) == only_course_id:
                    merged.append(new_item)
                    replaced = True
                else:
                    merged.append(c)
            if not replaced:
                merged.append(new_item)
            course_ts = _cache_timestamps(merged, {str(only_course_id)})
            # Верхний timestamp — время последнего обновления любых данных,
            # иначе после обновления одного предмета интерфейс показывает
            # старую дату и кажется, что ничего не обновилось.
            cache_ts = _latest_course_timestamp(course_ts, ts)
            try:
                _atomic_write_json(
                    CACHE_FILE,
                    {
                        "timestamp": cache_ts,
                        "course_timestamps": course_ts,
                        "data": merged,
                        "partial": had_errors,
                    },
                )
            except Exception as e:
                _log_error("stats: failed to write per-course cache", exc=e)
                return jsonify({"error": "Не удалось сохранить обновление"}), 500
            return jsonify({
                "data": merged,
                "timestamp": cache_ts,
                "course_timestamps": course_ts,
                "partial": had_errors,
                "course_id": only_course_id,
            })

        if not result and had_errors:
            if cached_data:
                return _cached_response(stale=True, reason='moodle')
            return jsonify({"error": "Не удалось загрузить данные Moodle"}), 502
        response_ts = ts
        if result:
            fresh_ids = {
                str(c.get("id")) for c in result
                if isinstance(c, dict) and c.get("id") is not None
            }
            if had_errors:
                # Частичный полный парсинг не должен выбрасывать курсы,
                # страницы которых временно не загрузились.
                result = _merge_partial_courses(result, cached_data)
            course_ts = _cache_timestamps(result, fresh_ids)
            response_ts = _latest_course_timestamp(course_ts, ts)
            try:
                _atomic_write_json(
                    CACHE_FILE,
                    {
                        "timestamp": response_ts,
                        "course_timestamps": course_ts,
                        "data": result,
                        "partial": had_errors,
                    },
                )
            except Exception as e:
                _log_error("stats: failed to write cache", exc=e)

        return jsonify({"data": result, "timestamp": response_ts, "partial": had_errors})

    except Exception as e:
        _log_error("stats: unhandled exception", exc=e)
        # Временный сбой сети не должен отбирать у пользователя уже
        # загруженную статистику.
        if cached_data:
            return _cached_response(stale=True, reason='network')
        return jsonify({"error": str(e)}), 500
    finally:
        _cancel_scrape = False
        if session is not None:
            try:
                session.close()
            except Exception:
                pass
        _scrape_lock.release()