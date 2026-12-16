"""Регрессионные тесты для исправлений 1, 13, 14.

Запуск из корня проекта:
    python -m unittest tests.test_backend_fixes
"""

import sys
import unittest
from datetime import date, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from blueprints import api_locations
from moodle_pro import (
    _attendance_session_start,
    _attendance_url_ok,
    _cached_timestamp,
    _course_matches_subject,
    _course_timestamp_map,
    _find_attendance_mark_link,
    _is_login_url,
    _latest_course_timestamp,
    _mark_attendance,
    _merge_partial_courses,
    _normalize_grade_status,
    _parse_attendance_form,
    _parse_hhmm,
    _session_is_authenticated,
)
from blueprints.common import validate_slug
from teacher_parser import _pair_number


class MoodleCacheTests(unittest.TestCase):
    def test_login_redirect_is_detected_on_both_pages(self):
        self.assertTrue(_is_login_url('https://auth.sevsu.ru/realms/sevsu/protocol/openid-connect/auth'))
        self.assertTrue(_is_login_url('https://do.sevsu.ru/login/index.php?testsession=1'))
        self.assertFalse(_is_login_url('https://do.sevsu.ru/course/view.php?id=1'))

    def test_partial_scrape_keeps_courses_with_failed_pages(self):
        cached = {
            "data": [
                {"id": 1, "name": "Математика", "assignments": [{"name": "old"}]},
                {"id": 2, "name": "Физика", "assignments": [{"name": "keep"}]},
            ],
        }
        fresh = [{"id": 1, "name": "Математика", "assignments": [{"name": "new"}]}]

        merged = _merge_partial_courses(fresh, cached)

        self.assertEqual([c["id"] for c in merged], [1, 2])
        self.assertEqual(merged[0]["assignments"], [{"name": "new"}])
        self.assertEqual(merged[1]["assignments"], [{"name": "keep"}])

    def test_only_refreshed_course_gets_new_timestamp(self):
        items = [{"id": 1}, {"id": 2}]
        old_map = {"1": 100.0, "2": 100.0}

        stamps = _course_timestamp_map(items, {"1"}, 200.0, old_map, 100.0)

        self.assertEqual(stamps, {"1": 200.0, "2": 100.0})

    def test_ui_timestamp_is_latest_update_not_oldest(self):
        # Обновление одного курса не должно оставлять в шапке старую дату.
        self.assertEqual(
            _latest_course_timestamp({"1": 200.0, "2": 100.0}, 0.0),
            200.0,
        )

    def test_cached_timestamp_uses_freshest_course(self):
        cached = {
            "timestamp": 100.0,
            "course_timestamps": {"1": 200.0, "2": 100.0},
        }
        self.assertEqual(_cached_timestamp(cached), 200.0)
        self.assertEqual(_cached_timestamp({"timestamp": 150.0}), 150.0)
        self.assertEqual(_cached_timestamp(None), 0)


class MoodleStatusTests(unittest.TestCase):
    def test_graded_work_stays_done(self):
        self.assertEqual(_normalize_grade_status("Сдано", "8", 8.0), "Сдано")

    def test_done_without_grade_is_attached(self):
        self.assertEqual(_normalize_grade_status("Сдано", "—", None), "Прикреплено")
        self.assertEqual(_normalize_grade_status("Сдано", "", None), "Прикреплено")

    def test_other_statuses_are_untouched(self):
        self.assertEqual(_normalize_grade_status("На проверке", "—", None), "На проверке")
        self.assertEqual(_normalize_grade_status("Не сдано", "", None), "Не сдано")


class InstallerEncodingTests(unittest.TestCase):
    def test_setup_py_is_readable_utf8(self):
        text = (ROOT / "installer" / "setup.py").read_text(encoding="utf-8-sig")
        self.assertIn("Установщик EZHednevnik", text)
        self.assertNotIn("РЈСЃС‚", text)
        self.assertNotIn("\ufffd", text)


class AcademicWeekTests(unittest.TestCase):
    def test_week_one_starts_on_monday_of_sep_first_week(self):
        # 1 сентября 2026 — вторник, значит учебная неделя началась 31 августа.
        self.assertEqual(
            api_locations._week_bounds(1, date(2026, 9, 10)),
            ("2026-08-31", "2026-09-06"),
        )

    def test_academic_week_is_monday_aligned(self):
        self.assertEqual(api_locations.academic_week(date(2026, 8, 31)), 1)
        self.assertEqual(api_locations.academic_week(date(2026, 9, 6)), 1)
        self.assertEqual(api_locations.academic_week(date(2026, 9, 7)), 2)

    def test_academic_week_is_clamped_to_52(self):
        # 30.08.2025 попадает в 53-й семидневный отрезок от старта 2024/25,
        # backend обязан отдать 52, иначе JS-клиент получает 400.
        self.assertEqual(api_locations.academic_week(date(2025, 8, 30)), 52)


class AttendanceAutoMarkTests(unittest.TestCase):
    def test_hhmm_parser(self):
        self.assertEqual(_parse_hhmm("8:30"), 510)
        self.assertEqual(_parse_hhmm("08:30 - 10:00"), 510)
        self.assertIsNone(_parse_hhmm("25:00"))

    def test_attendance_url_validation(self):
        self.assertTrue(_attendance_url_ok("https://do.sevsu.ru/mod/attendance/view.php?id=687773"))
        self.assertFalse(_attendance_url_ok("https://evil.example/mod/attendance/view.php?id=1"))
        self.assertFalse(_attendance_url_ok("https://do.sevsu.ru/mod/attendance/view.php?id=x"))

    def test_mark_link_and_form_are_parsed(self):
        view_html = '<a href="/mod/attendance/attendance.php?sessid=42&amp;sesskey=abc">Отметить</a>'
        link = _find_attendance_mark_link(view_html)
        self.assertIn("sessid=42", link)

        form_html = '''
        <form action="/mod/attendance/attendance.php" method="post">
          <input type="hidden" name="sessid" value="42">
          <input type="hidden" name="sesskey" value="abc">
          <label><input type="radio" name="status" value="7"> Присутствовал</label>
          <label><input type="radio" name="status" value="8"> Опоздал</label>
          <input type="submit" name="submitbutton" value="Сохранить">
        </form>'''
        form = _parse_attendance_form(form_html)
        self.assertIsNotNone(form)
        self.assertEqual(form["sessid"], "42")
        self.assertEqual(form["sesskey"], "abc")
        self.assertEqual(form["status_id"], "7")
        self.assertEqual(form["submit_name"], "submitbutton")

    def test_mark_sends_student_form_fields(self):
        class Resp:
            def __init__(self, text, url):
                self.text = text
                self.url = url
                self.encoding = 'utf-8'

        view = (
            '<a href="/mod/attendance/attendance.php?sessid=42&amp;sesskey=abc">'
            'Отметить</a>'
        )
        form = '''
        <form action="/mod/attendance/attendance.php" method="post">
          <input type="hidden" name="sessid" value="42">
          <input type="hidden" name="sesskey" value="abc">
          <label><input type="radio" name="status" value="7"> Присутствовал</label>
          <label><input type="radio" name="status" value="8"> Опоздал</label>
          <input type="submit" name="submitbutton" value="Сохранить">
        </form>'''

        class Session:
            def __init__(self):
                self.posted = None

            def get(self, url, timeout=0):
                if 'view.php' in url:
                    return Resp(view, 'https://do.sevsu.ru/mod/attendance/view.php?id=42')
                return Resp(form, 'https://do.sevsu.ru/mod/attendance/attendance.php')

            def post(self, url, data=None, timeout=0, allow_redirects=True):
                self.posted = data
                return Resp('', 'https://do.sevsu.ru/mod/attendance/view.php?id=42')

        session = Session()
        result = _mark_attendance(session, 'https://do.sevsu.ru/mod/attendance/view.php?id=42')

        self.assertEqual(result['status'], 'marked')
        self.assertEqual(session.posted['sessid'], '42')
        self.assertEqual(session.posted['sesskey'], 'abc')
        self.assertEqual(session.posted['status'], '7')

    def test_modern_moodle_markup_with_labels_for_and_button(self):
        form_html = '''
        <form action="https://do.sevsu.ru/mod/attendance/attendance.php?sessid=42" method="post">
          <input type="hidden" name="sessid" value="42">
          <input type="hidden" name="sesskey" value="abc">
          <div class="form-check">
            <input type="radio" name="status" value="7" id="id_status_7">
            <label class="form-check-label" for="id_status_7"><span class="statusdesc">Присутствовал</span></label>
          </div>
          <div class="form-check">
            <input type="radio" name="status" value="8" id="id_status_8">
            <label class="form-check-label" for="id_status_8">Опоздал</label>
          </div>
          <button type="submit" name="submitbutton" value="Сохранить">Сохранить</button>
        </form>'''
        form = _parse_attendance_form(form_html)
        self.assertIsNotNone(form)
        self.assertEqual(form["status_id"], "7")
        self.assertEqual(form["submit_name"], "submitbutton")
        self.assertIn("attendance.php", form["action"])

    def test_expired_session_is_detected_before_scan(self):
        class Resp:
            url = 'https://do.sevsu.ru/login/index.php'

        class Session:
            def get(self, url, timeout=0):
                return Resp()

        self.assertFalse(_session_is_authenticated(Session()))

        class OkResp:
            url = 'https://do.sevsu.ru/my/'

        class OkSession:
            def get(self, url, timeout=0):
                return OkResp()

        self.assertTrue(_session_is_authenticated(OkSession()))

        class BrokenSession:
            def get(self, url, timeout=0):
                raise OSError('network down')

        self.assertIsNone(_session_is_authenticated(BrokenSession()))

    def test_no_present_option_means_unavailable_and_no_post(self):
        class Resp:
            def __init__(self, text, url):
                self.text = text
                self.url = url
                self.encoding = 'utf-8'

        view = '<a href="/mod/attendance/attendance.php?sessid=42">Отметить</a>'
        form = '''
        <form action="/mod/attendance/attendance.php" method="post">
          <input type="hidden" name="sessid" value="42">
          <input type="hidden" name="sesskey" value="abc">
          <label><input type="radio" name="status" value="8"> Опоздал</label>
          <input type="submit" name="submitbutton" value="Сохранить">
        </form>'''

        class Session:
            def __init__(self):
                self.posted = None

            def get(self, url, timeout=0):
                if 'view.php' in url:
                    return Resp(view, 'https://do.sevsu.ru/mod/attendance/view.php?id=42')
                return Resp(form, 'https://do.sevsu.ru/mod/attendance/attendance.php')

            def post(self, *args, **kwargs):
                self.posted = args

        session = Session()
        result = _mark_attendance(session, 'https://do.sevsu.ru/mod/attendance/view.php?id=42')
        self.assertEqual(result['status'], 'unavailable')
        self.assertIsNone(session.posted)


    def test_attendance_window_is_checked_on_the_server(self):
        html = '''
        <table>
          <tr><td>5.12.26 (Sat)</td><td>14:15 - 15:30</td><td>Ла.раб.8</td>
              <td><a href="/mod/attendance/attendance.php?sessid=42">Отправить</a></td></tr>
          <tr><td>5.12.26 (Sat)</td><td>15:40 - 17:10</td><td>Ла.раб.8</td>
              <td><a href="/mod/attendance/attendance.php?sessid=43">Отправить</a></td></tr>
        </table>'''
        self.assertEqual(
            _attendance_session_start(html, datetime(2026, 12, 5, 14, 20)), 14 * 60 + 15
        )
        self.assertEqual(
            _attendance_session_start(html, datetime(2026, 12, 5, 15, 45)), 15 * 60 + 40
        )
        self.assertIsNone(_attendance_session_start(html, datetime(2026, 12, 6, 14, 20)))

        class Resp:
            def __init__(self, text, url):
                self.text = text
                self.url = url
                self.encoding = 'utf-8'

        class Session:
            def __init__(self):
                self.posted = None

            def get(self, url, timeout=0):
                if 'view.php' in url:
                    return Resp(html, 'https://do.sevsu.ru/mod/attendance/view.php?id=42')
                return Resp('<form></form>', 'https://do.sevsu.ru/mod/attendance/attendance.php')

            def post(self, *args, **kwargs):
                self.posted = args

        session = Session()
        late = _mark_attendance(
            session,
            'https://do.sevsu.ru/mod/attendance/view.php?id=42',
            enforce_window=True,
            now=datetime(2026, 12, 5, 14, 31),
        )
        self.assertEqual(late['status'], 'outside_window')
        self.assertIsNone(session.posted)

        wrong_day = _mark_attendance(
            session,
            'https://do.sevsu.ru/mod/attendance/view.php?id=42',
            enforce_window=True,
            now=datetime(2026, 12, 6, 14, 20),
        )
        self.assertEqual(wrong_day['status'], 'no_session')
        self.assertIsNone(session.posted)

    def test_course_subject_matching_is_case_and_yo_insensitive(self):
        self.assertTrue(_course_matches_subject(
            'Разработка прикладного ПО', 'разработка прикладного по'
        ))
        self.assertTrue(_course_matches_subject('ОПиКвКС', 'ОПиКвКС'))
        self.assertFalse(_course_matches_subject('ОПиКвКС', 'Системное программирование'))
        self.assertFalse(_course_matches_subject(
            'Системное администрирование', 'Системное программирование'
        ))

    def test_short_teacher_slug_and_old_third_pair(self):
        self.assertEqual(validate_slug('a'), 'a')
        self.assertEqual(validate_slug('ya'), 'ya')
        self.assertEqual(_pair_number(13, 20), 3)
        self.assertEqual(_pair_number(13, 25), 0)


if __name__ == "__main__":
    unittest.main()
