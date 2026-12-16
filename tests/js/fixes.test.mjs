// Регрессионные тесты для фронтенд-исправлений 2–14.
// Запуск из корня проекта:
//   node tests/js/fixes.test.mjs

import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import vm from 'node:vm';
import { fileURLToPath } from 'node:url';

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..', '..');
const jsFile = name => path.join(ROOT, 'static', 'js', name);

function load(name, sandbox = {}) {
    const ctx = vm.createContext({ console, ...sandbox });
    const file = jsFile(name);
    vm.runInContext(fs.readFileSync(file, 'utf8'), ctx, { filename: file });
    return ctx;
}

function makeEl(value = '') {
    return {
        value,
        checked: false,
        textContent: '',
        style: {},
        focused: false,
        classList: { contains: () => false, add() {}, remove() {} },
        querySelector: () => null,
        focus() { this.focused = true; },
        select() { this.selected = true; },
    };
}

function makeDom() {
    const els = {};
    const ids = [
        'csTargetDate', 'customScheduleModalTitle', 'csDeleteBtn', 'csId',
        'csBaseDate', 'csTimeStart', 'csTimeEnd', 'csTypeEvent', 'csTypeClass',
        'csClassNum', 'csLesson', 'csTypeName', 'csTeacher', 'csLocation',
        'csRecurrence', 'customScheduleModal', 'csClassFields', 'csLessonLabel',
        'csTimeWrapper', 'groupSelect',
    ];
    ids.forEach(id => { els[id] = makeEl(); });
    els.csId.value = '';
    els.customScheduleModalTitle.textContent = '';
    return els;
}

function customScheduleContext() {
    const els = makeDom();
    const ctx = load('custom-schedule.js', {
        document: { getElementById: id => els[id] || null },
        bootstrap: {
            Modal: class {
                static getInstance() { return null; }
                show() {}
                hide() {}
            },
        },
        alert: () => {},
        confirm: () => true,
    });
    ctx.__els = els;
    return ctx;
}

test('editing a class keeps a non-standard time', () => {
    const ctx = customScheduleContext();
    const els = ctx.__els;
    els.csClassNum.value = '3'; // значение, оставшееся от прошлого открытия
    ctx.customScheduleItems = [{
        id: 1,
        base_date: '2026-06-03',
        time_range: '09:15 - 10:45',
        is_event: 0,
        lesson: 'Математика',
        recurrence: 'none',
        exceptions: '[]',
    }];

    ctx.openCustomScheduleModal('2026-06-10', 1);

    assert.equal(els.csTimeStart.value, '09:15');
    assert.equal(els.csTimeEnd.value, '10:45');
});

test('new event at 23:xx gets a valid end time', () => {
    const ctx = customScheduleContext();
    assert.equal(ctx._defaultEventEndTime(23), '23:59');
    assert.equal(ctx._defaultEventEndTime(10), '11:00');
});

test('single-occurrence edit checks conflicts with recurrence none', async () => {
    const ctx = customScheduleContext();
    const els = ctx.__els;
    els.groupSelect.value = 'ИС-101';
    els.csId.value = '1';
    els.csTargetDate.value = '2026-06-10';
    els.csBaseDate.value = '2026-06-03';
    els.csTimeStart.value = '09:15';
    els.csTimeEnd.value = '10:45';
    els.csLesson.value = 'Математика';
    els.csRecurrence.value = 'weekly';

    ctx.customScheduleItems = [{
        id: 1,
        base_date: '2026-06-03',
        time_range: '08:30 - 10:00',
        is_event: 0,
        lesson: 'Математика',
        recurrence: 'weekly',
        exceptions: '[]',
    }];
    const calls = [];
    ctx.askRecurrenceMode = async () => '1';
    ctx.checkScheduleConflict = (base, range, recurrence) => {
        calls.push({ base, recurrence });
        return null;
    };
    ctx.apiUpdateCustomSchedule = async () => {};
    ctx.apiCreateCustomSchedule = async () => {};
    ctx.refreshCustomSchedule = async () => {};

    await ctx.saveCustomSchedule();

    assert.equal(calls.length, 1);
    assert.equal(calls[0].base, '2026-06-10');
    assert.equal(calls[0].recurrence, 'none');
});

test('hide-sunday reveals an opened Sunday column and hides it again', () => {
    const ctx = load('calendar.js', {});
    ctx.hideSunday = true;
    ctx.expandedDayDateStr = '';
    assert.equal(ctx._calendarVisibleDays(), 6);

    ctx.expandedDayDateStr = '2026-06-07'; // воскресенье
    assert.equal(ctx._calendarVisibleDays(), 7);

    ctx.expandedDayDateStr = '2026-06-06'; // суббота
    assert.equal(ctx._calendarVisibleDays(), 6);
});

test('expanded day column renders class, not a bare attribute', () => {
    const ctx = load('calendar.js', {});
    ctx._safePairTime = (item, which) => (which === 'start' ? '08:30' : '10:00');
    ctx._renderPairCard = () => '<div class="pair">pair</div>';

    const open = ctx._renderDayColumn('2026-06-01', 'ПН', false, [], [{}], true);
    const closed = ctx._renderDayColumn('2026-06-02', 'ВТ', false, [], [{}], false);

    assert.match(open, /id="schedule-details-2026-06-01" class="expanded"/);
    assert.doesNotMatch(open, /schedule-details-2026-06-01" expanded/);
    assert.doesNotMatch(closed, /class="expanded"/);
});

test('expand-pairs mode renders all pairs expanded without the collapse row', () => {
    const ctx = load('calendar.js', {});
    ctx.expandPairsMode = true;
    ctx._safePairTime = (item, which) => (which === 'start' ? '08:30' : '10:00');
    ctx._renderPairCard = () => '<div class="pair">pair</div>';

    const html = ctx._renderDayColumn('2026-06-01', 'ПН', false, [], [{}], false);
    assert.doesNotMatch(html, /schedule-summary/);
    assert.match(html, /id="schedule-details-2026-06-01" class="expanded" data-forced-expand="1"/);

    ctx.expandPairsMode = false;
    const normal = ctx._renderDayColumn('2026-06-01', 'ПН', false, [], [{}], false);
    assert.doesNotMatch(normal, /data-forced-expand/);
});

test('expand-pairs table inserts a spacer for a missing pair number', () => {
    const ctx = load('calendar.js', {});
    ctx.expandPairsMode = true;
    ctx._safePairTime = (item, which) => (which === 'start' ? '08:30' : '10:00');
    ctx._renderPairCard = (item) => `<div class="pair" data-pair-n="${item.n}">pair</div>`;

    const html = ctx._renderDayColumn(
        '2026-06-01', 'ПН', false, [], [{ n: 1 }], false, [1, 3]
    );
    assert.match(html, /class="pair" data-pair-n="1"/);
    assert.match(html, /class="schedule-item pair-row-spacer pair-add-slot"/);
    assert.match(html, /class="pair-num-badge pair-add-num"[^>]*>3</);
    assert.match(html, /data-pair-n="3" role="button"/);
    assert.match(html, /onclick="openCustomScheduleModal\('2026-06-01', null, 3\)"/);
    assert.ok(html.indexOf('data-pair-n="1"') < html.indexOf('pair-add-slot'));
    assert.doesNotMatch(html, /data-pair-n="2"/);
});

test('expand table shows add slots even on a day without pairs', () => {
    const ctx = load('calendar.js', {});
    ctx.expandPairsMode = true;
    ctx._renderPairCard = () => '<div class="pair">pair</div>';

    const html = ctx._renderDayColumn(
        '2026-06-07', 'ВС', false, [], [], false, [2]
    );
    assert.match(html, /pair-add-slot/);
    assert.match(html, /data-pair-n="2"/);
    assert.doesNotMatch(html, /Свободный день/);
});

test('goToToday resets the weather widget to today', () => {
    const ctx = load('weeks.js', {});
    let weatherReset = 0;
    ctx.weatherToday = () => { weatherReset++; };
    ctx.renderCalendar = () => {};
    ctx.refreshMiniCalendar = () => {};
    ctx.getLocalDateStr = () => '2026-12-03';
    ctx.currentBaseDate = new Date(2026, 11, 3);
    ctx.expandedDayDateStr = null;
    ctx._verticalDayOffset = null;
    ctx.goToToday();
    assert.equal(weatherReset, 1);
});

test('expanded pairs with the same number get equal row height', () => {
    const ctx = load('calendar.js', {});
    ctx.expandPairsMode = true;
    const cards = [
        { dataset: { pairN: '1' }, style: {}, offsetHeight: 40 },
        { dataset: { pairN: '1' }, style: {}, offsetHeight: 64 },
        { dataset: { pairN: '2' }, style: {}, offsetHeight: 50 },
    ];
    ctx._alignExpandedPairRows({ querySelectorAll: () => cards });
    assert.equal(cards[0].style.minHeight, '64px');
    assert.equal(cards[1].style.minHeight, '64px');
    assert.equal(cards[2].style.minHeight, '50px');
});

test('row alignment is skipped while a day is fullscreen', () => {
    const ctx = load('calendar.js', {});
    ctx.expandPairsMode = true;
    let queried = false;
    ctx._alignExpandedPairRows({
        classList: { contains: () => true },
        querySelectorAll: () => { queried = true; return []; },
    });
    assert.equal(queried, false);
});

test('navigation anchors on today inside the visible week', () => {
    const ctx = load('navigation.js', {});
    ctx.getLocalDateStr = d => {
        const p = n => String(n).padStart(2, '0');
        return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}`;
    };
    ctx.currentBaseDate = new Date(2026, 5, 1); // понедельник
    ctx.expandedDayDateStr = null;

    assert.equal(ctx._navAnchorDate('2026-06-03'), '2026-06-03');
    assert.equal(ctx._navAnchorDate('2026-06-08'), '2026-06-01');
});

test('hotkeys: shift+bracket is an event, bracket is a note, ctrl+K works', () => {
    let handler = null;
    const input = makeEl();
    const ctx = load('hotkeys.js', {
        document: {
            addEventListener: (type, fn) => { if (type === 'keydown') handler = fn; },
            querySelector: () => null,
            getElementById: id => (id === 'globalSearchInput' ? input : null),
        },
    });

    assert.equal(ctx._classifyNavKey({ code: 'BracketLeft', shiftKey: true }).isEvent, true);
    assert.equal(ctx._classifyNavKey({ code: 'BracketLeft', shiftKey: false }).isEvent, false);
    assert.equal(ctx._classifyNavKey({ code: 'BraceLeft', shiftKey: true }), null);

    const notes = [];
    const events = [];
    ctx.navigateNoteFromHere = dir => notes.push(dir);
    ctx.navigateEventFromHere = dir => events.push(dir);
    const baseEvent = { target: { tagName: 'BODY' }, preventDefault() {}, ctrlKey: false, metaKey: false, altKey: false };

    handler({ ...baseEvent, code: 'BracketRight', shiftKey: false, key: ']' });
    handler({ ...baseEvent, code: 'BracketLeft', shiftKey: true, key: '{' });
    assert.deepEqual(notes, [1]);
    assert.deepEqual(events, [-1]);

    let prevented = false;
    handler({
        ...baseEvent,
        code: 'KeyK',
        key: 'з',
        ctrlKey: true,
        preventDefault() { prevented = true; },
    });
    assert.equal(prevented, true);
    assert.equal(input.focused, true);
});

test('mini-calendar month shift stays inside the requested month', () => {
    const ctx = load('mini-calendar.js', {});
    const may = ctx._miniCalTargetBase(new Date(2026, 5, 1), -1);
    assert.deepEqual(
        [may.getFullYear(), may.getMonth(), may.getDate()],
        [2026, 4, 4],
    );

    const july = ctx._miniCalTargetBase(new Date(2026, 5, 15), 1);
    assert.deepEqual(
        [july.getFullYear(), july.getMonth(), july.getDate()],
        [2026, 6, 13],
    );
});

test('mini-calendar task range ends at the last rendered day', () => {
    const ctx = load('state.js', {
        window: {},
        document: {},
        localStorage: { getItem: () => null, setItem() {}, removeItem() {} },
    });
    ctx.getLocalDateStr = d => {
        const p = n => String(n).padStart(2, '0');
        return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}`;
    };

    assert.equal(ctx._miniCalTasksEnd(new Date(2026, 0, 1), 90), '2026-03-31');
});

test('mini-calendar invalidates an in-flight render when collapsed', async () => {
    const store = {};
    const container = { innerHTML: 'stale' };
    const card = { classList: { contains: () => false } };
    const ctx = load('state.js', {
        localStorage: {
            getItem: key => (key in store ? store[key] : null),
            setItem: (key, value) => { store[key] = String(value); },
            removeItem: key => { delete store[key]; },
        },
        window: {},
        document: {
            getElementById: id => (
                id === 'miniCalEvents' ? container
                    : id === 'widgetMiniCalCard' ? card
                        : null
            ),
        },
    });

    await ctx._renderMiniCalEventsNow();

    assert.equal(container.innerHTML, '');
    assert.equal(vm.runInContext('_miniCalEventsToken', ctx), 1);
});

test('fullscreen day is applied before tasks finish loading', async () => {
    const ctx = load('calendar.js', {});
    const makeClasses = () => {
        const set = new Set();
        return {
            add: (...names) => names.forEach(n => set.add(n)),
            remove: (...names) => names.forEach(n => set.delete(n)),
            contains: name => set.has(name),
            toggle: (name, force) => {
                const on = force === undefined ? !set.has(name) : !!force;
                if (on) set.add(name); else set.delete(name);
                return on;
            },
        };
    };
    const cal = { innerHTML: '', offsetWidth: 0, classList: makeClasses() };
    const grid = { classList: makeClasses() };
    const col = { classList: makeClasses() };
    const details = { classList: makeClasses() };
    const arrow = { textContent: '' };
    const btn = { classList: makeClasses(), querySelector: () => null };
    const group = { value: 'ИС-101' };

    ctx.window = { _calDir: null };
    ctx.document = {
        getElementById(id) {
            if (id === 'calendar') return cal;
            if (id === 'groupSelect') return group;
            if (id === 'day-col-2026-06-01') return col;
            if (id === 'schedule-details-2026-06-01') return details;
            if (id === 'arrow-2026-06-01') return arrow;
            return null;
        },
        querySelector(selector) {
            if (selector === '.calendar-grid') return grid;
            if (selector.includes('day-expand-btn')) return btn;
            return null;
        },
        querySelectorAll() { return []; },
    };
    ctx.currentBaseDate = new Date(2026, 5, 1);
    ctx.expandedDayDateStr = '2026-06-01';
    ctx.getLocalDateStr = d => {
        const p = n => String(n).padStart(2, '0');
        return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}`;
    };
    ctx.cachedSchedule = [{ date: '2026-05-01', n: 1 }];
    ctx.getCustomItemsForDate = () => [];
    ctx.updateWeekDropdown = () => {};
    ctx._layoutScheduleNotes = () => {};
    ctx.renderFriendsCalendar = () => {};
    ctx.renderTeachersCalendars = () => {};
    ctx.renderTeachingLoad = () => {};
    ctx.refreshRoomsForCurrentWeek = () => {};
    ctx.renderSyncFreshness = () => {};
    ctx.renderMiniCalendar = () => {};
    ctx.renderSuggestions = () => {};
    ctx.rebalanceDayText = () => {};
    ctx.renderTasksStaggered = () => {};

    let resolveTasks;
    ctx.apiLoadTasks = () => new Promise(resolve => { resolveTasks = resolve; });

    const rendered = ctx.renderCalendar();

    // Классы полного экрана должны стоять до завершения загрузки заметок.
    assert.equal(grid.classList.contains('has-fullscreen'), true);
    assert.equal(col.classList.contains('fullscreen-day'), true);

    resolveTasks([]);
    await rendered;

    ctx.expandedDayDateStr = null;
    ctx._applyExpandedDayState();
    assert.equal(grid.classList.contains('has-fullscreen'), false);
});

test('room academic week is Monday-aligned and clamped', () => {
    const ctx = load('room-schedule.js', {
        localStorage: { getItem: () => null, setItem() {}, removeItem() {} },
        document: { addEventListener() {} },
    });
    assert.equal(ctx._academicWeekForDate(new Date(2026, 8, 1)), 1);
    assert.equal(ctx._academicWeekForDate(new Date(2026, 8, 7)), 2);
    assert.equal(ctx._academicWeekForDate(new Date(2026, 7, 31)), 1);
    assert.equal(ctx._academicWeekForDate(new Date(2026, 7, 24)), 52);
    assert.equal(ctx._academicWeekForDate(new Date(2025, 7, 30)), 52);
});

test('failed room refresh does not render previous week data', async () => {
    const ctx = load('room-schedule.js', {
        localStorage: { getItem: () => null, setItem() {}, removeItem() {} },
        document: { addEventListener() {} },
    });
    ctx.currentBaseDate = new Date(2026, 8, 7); // вторая учебная неделя
    ctx.renderRoomsSection = () => {};
    ctx.apiGet = async () => { throw new Error('network'); };
    vm.runInContext('roomSchedules["room-1"] = { week: 1, days: [] };', ctx);

    await ctx.refreshRoomCard('room-1');

    assert.equal(vm.runInContext('roomSchedules["room-1"]', ctx), undefined);
    assert.equal(vm.runInContext('roomErrors["room-1"]', ctx), true);
});

test('weather labels the first feed day by its real date', () => {
    const pad = n => String(n).padStart(2, '0');
    const dateStr = d => `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
    const ctx = load('weather.js', {
        getLocalDateStr: dateStr,
        document: { addEventListener() {} },
    });
    const now = new Date();
    const tomorrow = new Date(now.getFullYear(), now.getMonth(), now.getDate() + 1);
    const past = new Date(now.getFullYear(), now.getMonth(), now.getDate() + 5);

    assert.equal(ctx._weatherDayLabel(dateStr(now), 0), 'Сегодня');
    assert.equal(ctx._weatherDayLabel(dateStr(tomorrow), 1), 'Завтра');
    // Пятый день прогноза — не «Завтра», даже если он первый в ленте.
    assert.notEqual(ctx._weatherDayLabel(dateStr(past), 0), 'Завтра');
});

test('moodle: attached but ungraded work is not counted as done', () => {
    const store = {};
    const ctx = load('moodle-pro.js', {
        window: {},
        document: {
            addEventListener() {},
            getElementById: () => null,
            querySelectorAll: () => [],
            body: {},
        },
        localStorage: {
            getItem: key => (key in store ? store[key] : null),
            setItem: (key, value) => { store[key] = String(value); },
            removeItem: key => { delete store[key]; },
        },
        Chart: class {},
    });
    const course = { id: 1, name: 'Математика', assignments: [] };
    const attached = { status: 'Сдано', grade: '—', grade_num: null };
    const graded = { status: 'Сдано', grade: '8', grade_num: 8 };

    assert.equal(ctx._courseEffectiveStatus(course, attached), 'Прикреплено');
    assert.equal(ctx._groupIsDone(course, { acts: [attached] }), false);
    assert.equal(ctx._groupIsDone(course, { acts: [graded] }), true);

    ctx.setCourseForcedDone(1, true);
    assert.equal(ctx._groupIsDone(course, { acts: [{ status: 'Не сдано' }] }), true);
});

test('moodle: auto attendance marks only the first 15 minutes', () => {
    const store = {};
    const ctx = load('moodle-pro.js', {
        window: {},
        document: {
            addEventListener() {},
            getElementById: () => null,
            querySelectorAll: () => [],
            body: {},
        },
        localStorage: {
            getItem: key => (key in store ? store[key] : null),
            setItem: (key, value) => { store[key] = String(value); },
            removeItem: key => { delete store[key]; },
        },
        Chart: class {},
    });
    const items = [{ date: '2026-12-02', time_range: '08:30 - 10:00', lesson: 'ОПиКвКС' }];

    assert.equal(ctx._autoAttendanceCurrentPair(items, '2026-12-02', 8 * 60 + 30).lesson, 'ОПиКвКС');
    assert.equal(ctx._autoAttendanceCurrentPair(items, '2026-12-02', 8 * 60 + 45).lesson, 'ОПиКвКС');
    assert.equal(ctx._autoAttendanceCurrentPair(items, '2026-12-02', 8 * 60 + 46), null);
    assert.equal(ctx._autoAttendanceCurrentPair(items, '2026-12-02', 9 * 60 + 59), null);
    assert.equal(ctx._autoAttendanceCurrentPair(items, '2026-12-02', 8 * 60 + 29), null);
    assert.equal(ctx._autoAttendanceCurrentPair(items, '2026-12-03', 8 * 60 + 30), null);
});



test('suggestions: lab 1 is not considered already added by lab 10', async () => {
    const created = [];
    const ctx = load('widgets-suggestions.js', {
        document: {
            getElementById: id => (id === 'groupSelect' ? { value: 'G-1' } : null),
        },
        apiCreateCustomSchedule: async payload => { created.push(payload); },
        refreshCustomSchedule: async () => {},
        showUpdateNotification: () => {},
        alert: () => {},
    });
    ctx.cachedSubjectSettings = {};
    ctx.customScheduleItems = [{
        is_event: 1,
        base_date: '2026-12-03',
        time_range: '08:30 - 10:00',
        lesson: 'Сдать ЛР 10 по X',
    }];
    const s = { date: '2026-12-03', time: '08:30 - 10:00', subj: 'X (ЛЗ)', labs: [1], teacher: 'T', location: 'A' };
    vm.runInContext(`_suggestionsCache = [${JSON.stringify(s)}]`, ctx);
    await ctx.addSuggestionToCalendar(0);
    assert.equal(created.length, 1);
    assert.equal(created[0].lesson, 'Сдать ЛР 1 по X');

    ctx.customScheduleItems.push({ is_event: 1, base_date: s.date, time_range: s.time, lesson: created[0].lesson });
    await ctx.addSuggestionToCalendar(0);
    assert.equal(created.length, 1);
});

test('suggestions: double click adds only one event', async () => {
    let release;
    const gate = new Promise(resolve => { release = resolve; });
    let calls = 0;
    const ctx = load('widgets-suggestions.js', {
        document: {
            getElementById: id => (id === 'groupSelect' ? { value: 'G-1' } : null),
        },
        apiCreateCustomSchedule: async () => { calls++; await gate; },
        refreshCustomSchedule: async () => {},
        showUpdateNotification: () => {},
        alert: () => {},
    });
    ctx.cachedSubjectSettings = {};
    ctx.customScheduleItems = [];
    const s = { date: '2026-12-03', time: '08:30 - 10:00', subj: 'X (ЛЗ)', labs: [2], teacher: 'T', location: 'A' };
    vm.runInContext(`_suggestionsCache = [${JSON.stringify(s)}]`, ctx);
    const first = ctx.addSuggestionToCalendar(0);
    const second = ctx.addSuggestionToCalendar(0);
    await second;
    assert.equal(calls, 1);
    release();
    await first;
});

test('suggestions: own and other-group pairs, but no past or overlapping pairs', async () => {
    const els = {};
    ['groupSelect', 'suggestionsContent', 'suggestionsNavRow', 'suggestionsCounter', 'widgetSuggestionsCard'].forEach(id => {
        els[id] = makeEl(id === 'groupSelect' ? 'G-1' : '');
    });
    const pad = n => String(n).padStart(2, '0');
    const ctx = load('widgets-suggestions.js', {
        document: {
            getElementById: id => els[id] || null,
        },
        apiLoadLabItems: async () => ({ 'X (ЛЗ)': [{ idx: 1, completed: 0 }] }),
        _computeDueDate: () => '2026-12-01',
        _datesForSubject: () => [],
        getLocalDateStr: d => `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`,
        formatDateRu: value => value,
        escapeHtml: value => String(value),
        showUpdateNotification: () => {},
        alert: () => {},
    });
    ctx.cachedLabs = { 'X (ЛЗ)': { total: 10 } };
    ctx.cachedSubjectSettings = {};
    ctx.cachedSchedule = [
        { date: '2026-12-02', time_range: '08:30 - 10:00', lesson: 'X', type_name: 'ЛЗ', n: 1, teacher: 'T', location: 'A' },
        // В это же время у пользователя другая пара — чужую пару предлагать нельзя.
        { date: '2026-12-03', time_range: '08:30 - 10:00', lesson: 'Y', type_name: 'ЛЗ', n: 1, teacher: 'Q', location: 'B' },
        { date: '2026-12-05', time_range: '11:50 - 13:20', lesson: 'X', type_name: 'ЛЗ', n: 3, teacher: 'T', location: 'A' },
    ];
    ctx.trackedTeachers = [{ name: 'T', slug: 't' }];
    ctx.teacherSchedulesCache = {
        t: [
            { date: '2026-12-01', time_range: '08:30 - 10:00', lesson: 'X', type_name: 'ЛЗ', n: 1, location: 'A' },
            { date: '2026-12-02', time_range: '08:30 - 10:00', lesson: 'X', type_name: 'ЛЗ', n: 1, location: 'A' },
            { date: '2026-12-03', time_range: '08:30 - 10:00', lesson: 'X', type_name: 'ЛЗ', n: 1, location: 'A' },
            { date: '2026-12-04', time_range: '10:10 - 11:40', lesson: 'X', type_name: 'ЛЗ', n: 2, location: 'A' },
        ],
    };

    await ctx.renderSuggestions(true, new Date(2026, 11, 2, 7, 0));
    const cached = vm.runInContext('_suggestionsCache', ctx);
    const dates = cached.map(s => s.date);
    assert.deepEqual(Array.from(dates), ['2026-12-02', '2026-12-04', '2026-12-05']);
    assert.equal(cached.find(s => s.date === '2026-12-02').isOwn, true);
    assert.equal(cached.find(s => s.date === '2026-12-04').isOwn, false);
});

test('suggestions: loads an untracked teacher schedule automatically', async () => {
    const els = {};
    ['groupSelect', 'suggestionsContent', 'suggestionsNavRow', 'suggestionsCounter', 'widgetSuggestionsCard'].forEach(id => {
        els[id] = makeEl(id === 'groupSelect' ? 'G-1' : '');
    });
    const pad = n => String(n).padStart(2, '0');
    let loads = 0;
    const ctx = load('widgets-suggestions.js', {
        document: { getElementById: id => els[id] || null },
        apiLoadLabItems: async () => ({ 'X (ЛЗ)': [{ idx: 1, completed: 0 }] }),
        _computeDueDate: () => '2026-12-01',
        _datesForSubject: () => [],
        getLocalDateStr: d => `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`,
        formatDateRu: value => value,
        escapeHtml: value => String(value),
        ensureAllTeachersLoaded: async () => [{ name: 'T', slug: 'auto-t' }],
        loadTeacherSchedule: async slug => {
            loads++;
            assert.equal(slug, 'auto-t');
            return [{ date: '2026-12-04', time_range: '10:10 - 11:40', lesson: 'X', type_name: 'ЛЗ', n: 2, location: 'A' }];
        },
        showUpdateNotification: () => {},
        alert: () => {},
    });
    ctx.cachedLabs = { 'X (ЛЗ)': { total: 10 } };
    ctx.cachedSubjectSettings = { 'X (ЛЗ)': { teacher: 'T' } };
    ctx.cachedSchedule = [
        { date: '2026-12-03', time_range: '08:30 - 10:00', lesson: 'Y', type_name: 'ЛЗ', n: 1, teacher: 'Q', location: 'B' },
    ];
    ctx.trackedTeachers = [];
    ctx.teacherSchedulesCache = {};

    await ctx.renderSuggestions(true, new Date(2026, 11, 2, 7, 0));
    const cached = vm.runInContext('_suggestionsCache', ctx);
    assert.equal(loads, 1);
    assert.deepEqual(Array.from(cached.map(s => s.date)), ['2026-12-04']);
    assert.equal(cached[0].isOwn, false);
});

test('suggestions: uses teacher_slug from the schedule without the teachers list', async () => {
    const els = {};
    ['groupSelect', 'suggestionsContent', 'suggestionsNavRow', 'suggestionsCounter', 'widgetSuggestionsCard'].forEach(id => {
        els[id] = makeEl(id === 'groupSelect' ? 'G-1' : '');
    });
    const pad = n => String(n).padStart(2, '0');
    let listCalls = 0;
    const ctx = load('widgets-suggestions.js', {
        document: { getElementById: id => els[id] || null },
        apiLoadLabItems: async () => ({ 'X (ЛЗ)': [{ idx: 1, completed: 0 }] }),
        _computeDueDate: () => '2026-12-01',
        _datesForSubject: () => [],
        getLocalDateStr: d => `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`,
        formatDateRu: value => value,
        escapeHtml: value => String(value),
        ensureAllTeachersLoaded: async () => { listCalls++; return []; },
        loadTeacherSchedule: async slug => {
            assert.equal(slug, 'auto-slug');
            return [{ date: '2026-12-04', time_range: '10:10 - 11:40', lesson: 'X', type_name: 'ЛЗ', n: 2, location: 'A' }];
        },
        showUpdateNotification: () => {},
        alert: () => {},
    });
    ctx.cachedLabs = { 'X (ЛЗ)': { total: 10 } };
    ctx.cachedSubjectSettings = {};
    ctx.cachedSchedule = [
        { date: '2026-12-01', time_range: '08:30 - 10:00', lesson: 'X', type_name: 'ЛЗ', n: 1, teacher: 'T', teacher_slug: 'auto-slug', location: 'A' },
    ];
    ctx.trackedTeachers = [];
    ctx.teacherSchedulesCache = {};

    await ctx.renderSuggestions(true, new Date(2026, 11, 2, 7, 0));
    const cached = vm.runInContext('_suggestionsCache', ctx);
    assert.equal(listCalls, 0);
    assert.deepEqual(Array.from(cached.map(s => s.date)), ['2026-12-04']);
});

test('suggestions: one page shows only one subject', () => {
    const els = {};
    ['suggestionsContent', 'suggestionsNavRow', 'suggestionsCounter', 'widgetSuggestionsCard'].forEach(id => {
        els[id] = makeEl();
    });
    const ctx = load('widgets-suggestions.js', {
        document: { getElementById: id => els[id] || null },
        formatDateRu: value => value,
        escapeHtml: value => String(value),
    });
    const suggestions = [
        { date: '2026-12-04', time: '08:30 - 10:00', subj: 'A (ЛЗ)', labs: [1], teacher: 'T', location: 'A', isOwn: false },
        { date: '2026-12-05', time: '08:30 - 10:00', subj: 'A (ЛЗ)', labs: [1], teacher: 'T', location: 'A', isOwn: true },
        { date: '2026-12-06', time: '08:30 - 10:00', subj: 'B (ЛЗ)', labs: [2], teacher: 'Q', location: 'B', isOwn: false },
    ];
    vm.runInContext(`_suggestionsCache = ${JSON.stringify(suggestions)}`, ctx);
    ctx.cachedSubjectSettings = {};
    ctx.renderSuggestionsHtml(suggestions);
    assert.match(els.suggestionsContent.innerHTML, /A/);
    assert.doesNotMatch(els.suggestionsContent.innerHTML, /B/);
    assert.equal(els.suggestionsCounter.textContent, '1 / 2');

    ctx.suggestionsNext();
    assert.match(els.suggestionsContent.innerHTML, /B/);
    assert.equal(els.suggestionsCounter.textContent, '2 / 2');
});

test('suggestions: truncated teacher lesson name still matches the subject', async () => {
    const els = {};
    ['groupSelect', 'suggestionsContent', 'suggestionsNavRow', 'suggestionsCounter', 'widgetSuggestionsCard'].forEach(id => {
        els[id] = makeEl(id === 'groupSelect' ? 'G-1' : '');
    });
    const pad = n => String(n).padStart(2, '0');
    const subj = 'Системное программирование (ЛЗ)';
    const ctx = load('widgets-suggestions.js', {
        document: { getElementById: id => els[id] || null },
        apiLoadLabItems: async () => ({ [subj]: [{ idx: 1, completed: 0 }] }),
        _computeDueDate: () => '2026-12-01',
        _datesForSubject: () => [],
        getLocalDateStr: d => `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`,
        formatDateRu: value => value,
        escapeHtml: value => String(value),
        ensureAllTeachersLoaded: async () => [],
        loadTeacherSchedule: async () => ([
            { date: '2026-12-04', time_range: '10:10 - 11:40', lesson: 'Системное программное обеспечен', type_name: 'ЛЗ', n: 2, location: 'A' },
        ]),
        showUpdateNotification: () => {},
        alert: () => {},
    });
    ctx.cachedLabs = { [subj]: { total: 10 } };
    ctx.cachedSubjectSettings = {};
    ctx.cachedSchedule = [
        { date: '2026-12-01', time_range: '08:30 - 10:00', lesson: 'Системное программирование', type_name: 'ЛЗ', n: 1, teacher: 'T', teacher_slug: 's1', location: 'A' },
    ];
    ctx.trackedTeachers = [];
    ctx.teacherSchedulesCache = {};

    await ctx.renderSuggestions(true, new Date(2026, 11, 2, 7, 0));
    const cached = vm.runInContext('_suggestionsCache', ctx);
    assert.deepEqual(Array.from(cached.map(s => s.date)), ['2026-12-04']);
    assert.equal(cached[0].noPairs, undefined);
});

test('suggestions: a pair that already ended today is not offered', async () => {
    const pad = n => String(n).padStart(2, '0');
    const ctx = load('widgets-suggestions.js', {
        getLocalDateStr: d => `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`,
    });
    const now = new Date(2026, 11, 2, 11, 0);
    assert.equal(ctx._suggestionIsFuture('2026-12-02', '08:30 - 10:00', now), false);
    assert.equal(ctx._suggestionIsFuture('2026-12-02', '10:10 - 11:40', now), true);
    assert.equal(ctx._suggestionIsFuture('2026-12-03', '08:30 - 10:00', now), true);
});


test('suggestions: no 8-card cap and subjects without future pairs stay visible', async () => {
    const els = {};
    ['groupSelect', 'suggestionsContent', 'suggestionsNavRow', 'suggestionsCounter', 'widgetSuggestionsCard'].forEach(id => {
        els[id] = makeEl(id === 'groupSelect' ? 'G-1' : '');
    });
    const pad = n => String(n).padStart(2, '0');
    const subjects = Array.from({ length: 10 }, (_, i) => `S${i} (ЛЗ)`);
    const labItems = {};
    const cachedLabs = {};
    subjects.forEach(s => {
        labItems[s] = [{ idx: 1, completed: 0 }];
        cachedLabs[s] = { total: 5, completed: 0 };
    });
    const ctx = load('widgets-suggestions.js', {
        document: { getElementById: id => els[id] || null },
        apiLoadLabItems: async () => labItems,
        _computeDueDate: () => '2026-12-01',
        _datesForSubject: () => [],
        getLocalDateStr: d => `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`,
        formatDateRu: value => value,
        escapeHtml: value => String(value),
        ensureAllTeachersLoaded: async () => [],
        showUpdateNotification: () => {},
        alert: () => {},
    });
    ctx.cachedLabs = cachedLabs;
    ctx.cachedSubjectSettings = {};
    ctx.cachedSchedule = [
        { date: '2026-12-04', time_range: '08:30 - 10:00', lesson: 'OTHER', type_name: 'ЛЗ', n: 1 },
    ];
    ctx.trackedTeachers = [];

    await ctx.renderSuggestions(true, new Date(2026, 11, 2, 7, 0));
    const cached = vm.runInContext('_suggestionsCache', ctx);
    assert.equal(cached.length, 10);
    assert.equal(cached.every(s => s.noPairs === true), true);
    ctx.renderSuggestionsHtml(cached);
    assert.match(els.suggestionsContent.innerHTML, /Будущих пар по этому предмету больше нет/);
});


test('attendance: filters by semester selection and shows custom subject name', () => {
    const els = { proAttendanceDetails: { innerHTML: '' } };
    const ctx = load('moodle-pro.js', {
        window: {},
        document: {
            addEventListener() {},
            getElementById: id => els[id] || null,
            querySelectorAll: () => [],
            body: {},
        },
        localStorage: { getItem: () => null, setItem() {}, removeItem() {} },
        escapeHtml: value => String(value),
        Chart: class {},
    });
    const stats = [
        { id: '1', name: 'Subject (part 1)', assignments: [], attendance: [{ name: 'Посещаемость', url: 'https://do.sevsu.ru/mod/attendance/view.php?id=1' }] },
        { id: '2', name: 'Past subject', assignments: [], attendance: [{ name: 'Посещаемость', url: 'https://do.sevsu.ru/mod/attendance/view.php?id=2' }] },
    ];
    vm.runInContext(`moodleStats = ${JSON.stringify(stats)}`, ctx);
    vm.runInContext(`moodleSemesterConfig = ${JSON.stringify({ 1: 'current', 2: 'past' })}`, ctx);
    ctx.cachedSubjectSettings = { 'Subject (ЛЗ)': { custom_name: 'Мой предмет' } };
    ctx.cachedSchedule = [{ date: '2026-12-03', lesson: 'Subject', type_name: 'ЛЗ' }];
    ctx.renderProAttendance();
    assert.match(els.proAttendanceDetails.innerHTML, /Мой предмет/);
    assert.match(els.proAttendanceDetails.innerHTML, /view\.php\?id=1/);
    assert.doesNotMatch(els.proAttendanceDetails.innerHTML, /Past subject/);
});

test('suggestions: all teachers of the subject are checked', async () => {
    const els = {};
    ['groupSelect', 'suggestionsContent', 'suggestionsNavRow', 'suggestionsCounter', 'widgetSuggestionsCard'].forEach(id => {
        els[id] = makeEl(id === 'groupSelect' ? 'G-1' : '');
    });
    const pad = n => String(n).padStart(2, '0');
    const ctx = load('widgets-suggestions.js', {
        document: { getElementById: id => els[id] || null },
        apiLoadLabItems: async () => ({ 'X (ЛЗ)': [{ idx: 1, completed: 0 }] }),
        _computeDueDate: () => '2026-12-01',
        _datesForSubject: () => [],
        getLocalDateStr: d => `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`,
        formatDateRu: value => value,
        escapeHtml: value => String(value),
        loadTeacherSchedule: async () => [],
        showUpdateNotification: () => {},
        alert: () => {},
    });
    ctx.cachedLabs = { 'X (ЛЗ)': { total: 5 } };
    ctx.cachedSubjectSettings = {};
    ctx.cachedSchedule = [
        { date: '2026-12-03', time_range: '08:30 - 10:00', lesson: 'X', type_name: 'ЛЗ', n: 1, teacher: 'A', teacher_slug: 'a' },
        { date: '2026-12-05', time_range: '10:10 - 11:40', lesson: 'X', type_name: 'ЛЗ', n: 2, teacher: 'B', teacher_slug: 'b' },
    ];
    ctx.trackedTeachers = [];
    ctx.teacherSchedulesCache = {
        a: [],
        b: [{ date: '2026-12-04', time_range: '10:10 - 11:40', lesson: 'X', type_name: 'ЛЗ', n: 2, location: 'A', teacher: 'B' }],
    };
    await ctx.renderSuggestions(true, new Date(2026, 11, 2, 7, 0));
    const cached = vm.runInContext('_suggestionsCache', ctx);
    const extra = cached.find(s => s.date === '2026-12-04');
    assert.ok(extra);
    assert.equal(extra.teacher, 'B');
    assert.equal(cached.some(s => s.noPairs), false);
});


test('attendance: rendered even when a course has no graded assignments', () => {
    const els = {
        proAttendanceDetails: { innerHTML: '' },
    };
    const ctx = load('moodle-pro.js', {
        window: {},
        document: {
            addEventListener() {},
            getElementById: id => els[id] || null,
            querySelectorAll: () => [],
            body: {},
        },
        localStorage: { getItem: () => null, setItem() {}, removeItem() {} },
        escapeHtml: value => String(value),
        Chart: class {},
    });
    const stats = [{
        id: '1',
        name: 'Subject',
        assignments: [],
        attendance: [{ id: '1', name: 'Attendance', url: 'https://do.sevsu.ru/mod/attendance/view.php?id=1' }],
    }];
    vm.runInContext(`moodleStats = ${JSON.stringify(stats)}`, ctx);
    ctx.cachedSchedule = [];
    ctx.renderProWidgets();
    assert.match(els.proAttendanceDetails.innerHTML, /attendance\/view\.php\?id=1/);
});

test('suggestions: max 3 cards and subject header once', () => {
    const els = {};
    ['suggestionsContent', 'suggestionsNavRow', 'suggestionsCounter', 'widgetSuggestionsCard']
        .forEach(id => { els[id] = makeEl(); });
    const ctx = load('widgets-suggestions.js', {
        document: { getElementById: id => els[id] || null },
        formatDateRu: value => value,
        escapeHtml: value => String(value),
    });
    const suggestions = Array.from({ length: 5 }, (_, i) => ({
        date: `2026-12-0${i + 3}`, time: '08:30 - 10:00', subj: 'A (ЛЗ)',
        labs: [1], teacher: 'T', location: 'A', isOwn: false,
    }));
    vm.runInContext(`_suggestionsCache = ${JSON.stringify(suggestions)}`, ctx);
    ctx.cachedSubjectSettings = {};
    ctx.renderSuggestionsHtml(suggestions);
    const html = els.suggestionsContent.innerHTML;
    assert.equal((html.match(/class="suggestion-card"/g) || []).length, 3);
    assert.equal((html.match(/class="suggestion-subject-header"/g) || []).length, 1);
    assert.match(html, /suggestion-subject-header">A</);
});

test('suggestions: only the teacher of this lesson type is used', async () => {
    const els = {};
    ['groupSelect', 'suggestionsContent', 'suggestionsNavRow', 'suggestionsCounter', 'widgetSuggestionsCard']
        .forEach(id => { els[id] = makeEl(id === 'groupSelect' ? 'G-1' : ''); });
    const pad = n => String(n).padStart(2, '0');
    const ctx = load('widgets-suggestions.js', {
        document: { getElementById: id => els[id] || null },
        apiLoadLabItems: async () => ({ 'Y (ПЗ)': [{ idx: 1, completed: 0 }] }),
        _computeDueDate: () => '2026-12-01',
        _datesForSubject: () => [],
        getLocalDateStr: d => `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`,
        formatDateRu: value => value,
        escapeHtml: value => String(value),
        ensureAllTeachersLoaded: async () => [],
        loadTeacherSchedule: async () => [],
        showUpdateNotification: () => {},
        alert: () => {},
    });
    ctx.cachedLabs = { 'Y (ПЗ)': { total: 5 } };
    ctx.cachedSubjectSettings = {};
    ctx.cachedSchedule = [
        { date: '2026-12-03', time_range: '08:30 - 10:00', lesson: 'Y', type_name: 'ПЗ', n: 1, teacher: 'A', teacher_slug: 'a' },
        { date: '2026-12-05', time_range: '10:10 - 11:40', lesson: 'Y', type_name: 'ЛЗ', n: 2, teacher: 'B', teacher_slug: 'b' },
    ];
    ctx.trackedTeachers = [];
    ctx.teacherSchedulesCache = {
        a: [],
        b: [{ date: '2026-12-04', time_range: '10:10 - 11:40', lesson: 'Y', type_name: 'ПЗ', n: 2, location: 'B', teacher: 'B' }],
    };

    await ctx.renderSuggestions(true, new Date(2026, 11, 2, 7, 0));
    const cached = vm.runInContext('_suggestionsCache', ctx);
    assert.equal(cached.some(s => s.date === '2026-12-04'), false);
    assert.equal(cached.some(s => s.teacher === 'B'), false);
    assert.ok(cached.some(s => s.date === '2026-12-03' && s.teacher === 'A'));
});

test('calendar: pair number badge is rendered', () => {
    const ctx = load('calendar-cards.js', {
        cachedSubjectSettings: {},
        showTeacher: true,
        showLocation: true,
        isTeacherRole: () => false,
        _pairIsNow: () => false,
        getLocalDateStr: () => '2026-12-02',
        escapeHtml: value => String(value ?? ''),
        escapeAttr: value => String(value ?? ''),
        escapeJsString: value => String(value ?? ''),
        window: { location: { origin: 'http://127.0.0.1:5000' } },
    });

    const html = ctx._renderPairCard({
        date: '2026-12-02', time_range: '08:30 - 10:00', n: 2,
        lesson: 'Системное программирование', type_name: 'ЛЗ',
        teacher: 'Шалимова Е.М.', location: 'I-А-505',
    });
    assert.match(html, /class="pair-num-badge"[^>]*>2<\/span>/);
});

test('global search finds settings', () => {
    const ctx = load('search.js', { console });
    const weather = ctx._searchSettings('погод');
    assert.ok(weather.some(s => s.target === 'settingsToggleWidgetWeather' || s.target === 'settingsWeatherCityValue'));
    const theme = ctx._searchSettings('развёрнутый');
    assert.ok(theme.some(s => s.target === 'settingsToggleExpandPairs'));
    const sunday = ctx._searchSettings('воскресенье');
    assert.ok(sunday.some(s => s.target === 'settingsToggleHideSunday'));
});

test('settings search highlights the whole setting row', () => {
    const ctx = load('search.js', { console, setTimeout: () => {} });
    const highlight = {
        classes: [],
        classList: {
            add(c) { this.classes = this.classes || []; highlight.classes.push(c); },
            remove() {},
        },
        scrollIntoView() { this.scrolled = true; },
    };
    const checkbox = {
        matches: () => true,
        closest: selector => (selector === 'label.settings-row' ? highlight : null),
        focus() { this.focused = true; },
        classList: { add() {}, remove() {} },
        scrollIntoView() {},
    };
    ctx._flashSearchTarget(checkbox);
    assert.ok(highlight.classes.includes('search-target-flash'));
    assert.equal(checkbox.focused, true);
});

test('pro lock banner is hidden while Pro mode is active', () => {
    const lock = {
        hidden: false,
        style: {
            props: {},
            setProperty(key, value) { this.props[key] = value; },
        },
    };
    const grid = { style: { display: 'none' } };
    const ctx = load('moodle-pro.js', {
        window: {},
        document: {
            addEventListener() {},
            getElementById: id => (id === 'proWidgetsLockedMsg' ? lock : (id === 'proWidgetsGrid' ? grid : null)),
            querySelectorAll: () => [],
            body: {},
        },
        localStorage: { getItem: () => null, setItem() {}, removeItem() {} },
        Chart: class {},
    });

    ctx.syncProWidgetsLockUI(true);
    assert.equal(lock.hidden, true);
    assert.equal(lock.style.props.display, 'none');
    assert.equal(grid.style.display, '');

    ctx.syncProWidgetsLockUI(false);
    assert.equal(lock.hidden, false);
    assert.equal(lock.style.props.display, 'flex');
});

test('hide Sunday leaves six visible calendar days', () => {
    const normal = load('calendar.js', {});
    assert.equal(normal._calendarVisibleDays(), 7);

    const hidden = load('calendar.js', { hideSunday: true });
    assert.equal(hidden._calendarVisibleDays(), 6);
});

test('weather presets include Moscow and Saint Petersburg', () => {
    const ctx = load('weather.js', { document: { addEventListener() {} } });
    const presets = vm.runInContext(
        'WEATHER_CITY_PRESETS.map(p => p.name).join("|")',
        ctx
    );
    assert.equal(presets, 'Севастополь|Москва|Санкт-Петербург');
});

test('teaching load counts subjects for the current semester, not all years', () => {
    const ctx = load('teaching-load.js', {});
    const now = new Date(2026, 11, 5);
    const items = [
        { date: '2026-09-02', lesson: 'Математика' },
        { date: '2026-12-20', lesson: 'Математика' },
        { date: '2026-10-01', lesson: 'Физика' },
        { date: '2025-03-01', lesson: 'Химия' },
        { date: '2027-02-10', lesson: 'Информатика' },
    ];
    const range = ctx._teachingSemesterRange(now);
    assert.equal(range.start, '2026-09-01');
    assert.equal(range.end, '2026-12-31');
    assert.equal(ctx._teachingSubjectCount(ctx._teachingSemesterItems(items, now)), 2);
});

test('teaching load counts unique subjects', () => {
    const ctx = load('teaching-load.js', {});
    assert.equal(ctx._teachingSubjectCount([
        { lesson: 'Математика' },
        { lesson: ' математика ' },
        { lesson: 'Физика', is_event: 1 },
        { lesson: 'Физика' },
        { lesson: '' },
    ]), 2);
});

// ===== Виджет «Занятость аудиторий» =====
function roomOccContext(extra = {}) {
    return load('room-occupancy.js', Object.assign({
        getLocalDateStr: d => d.getFullYear() + '-' + String(d.getMonth() + 1).padStart(2, '0') + '-' + String(d.getDate()).padStart(2, '0'),
        parseTimeRangeToMins: tr => {
            const parts = String(tr || '').split('-');
            if (parts.length < 2) return [0, 0];
            const s = parts[0].trim().split(':');
            const e = parts[1].trim().split(':');
            return [(+s[0] || 0) * 60 + (+s[1] || 0), (+e[0] || 0) * 60 + (+e[1] || 0)];
        },
    }, extra));
}

test('room occupancy reports free when there are no pairs', () => {
    const ctx = roomOccContext();
    const now = new Date(2026, 11, 16, 12, 30);
    assert.equal(ctx._roomOccStatus({ days: [] }, now).label, 'Свободна сейчас');
});

test('room occupancy reports the next free pair when the room is busy now', () => {
    const ctx = roomOccContext();
    const now = new Date(2026, 11, 16, 10, 30);
    const data = { days: [{ date: '2026-12-16', pairs: [
        { n: 2, time: '10:10–11:40', start: '10:10', end: '11:40', lesson: 'Математика' },
    ] }] };
    const status = ctx._roomOccStatus(data, now);
    assert.equal(status.state, 'busy');
    assert.equal(status.label, 'Занята · свободна на 3 паре');
});

test('room occupancy shows the surname of the teacher occupying the room', () => {
    const ctx = roomOccContext();
    const now = new Date(2026, 11, 16, 10, 30);
    const data = { days: [{ date: '2026-12-16', pairs: [
        { n: 2, start: '10:10', end: '11:40', teacher: 'Малицкая Александра Александровна' },
    ] }] };
    assert.equal(ctx._roomOccStatus(data, now).label, 'Занята · Малицкая · свободна на 3 паре');
});

test('room occupancy says the room is yours when you teach there now', () => {
    const ctx = roomOccContext({
        getEzhTeacher: () => ({ name: 'Малицкая Александра Александровна' }),
    });
    const now = new Date(2026, 11, 16, 10, 30);
    const data = { days: [{ date: '2026-12-16', pairs: [
        { n: 2, start: '10:10', end: '11:40', teacher: 'Малицкая Александра Александровна' },
    ] }] };
    assert.equal(ctx._roomOccStatus(data, now).label, 'Аудитория ваша');
    assert.equal(ctx._roomOccStatus(data, now).state, 'own');
});

test('room occupancy says the room is busy all day when all eight pairs are occupied', () => {
    const ctx = roomOccContext();
    const now = new Date(2026, 11, 16, 9, 0);
    const pairs = [1, 2, 3, 4, 5, 6, 7, 8].map(n => ({ n, time: '', start: '', end: '' }));
    const status = ctx._roomOccStatus({ days: [{ date: '2026-12-16', pairs }] }, now);
    assert.equal(status.state, 'full');
    assert.equal(status.label, 'Сегодня аудитория занята');
});

test('room occupancy keeps the current pair busy until the end of the day', () => {
    const ctx = roomOccContext();
    const now = new Date(2026, 11, 16, 21, 0);
    const data = { days: [{ date: '2026-12-16', pairs: [
        { n: 8, time: '20:40–22:10', start: '20:40', end: '22:10' },
    ] }] };
    assert.equal(ctx._roomOccStatus(data, now).label, 'Занята до конца дня');
});

test('room occupancy widget loads saved rooms and renders their current status', async () => {
    const card = { style: {} };
    const body = { innerHTML: '' };
    const document = {
        hidden: false,
        addEventListener() {},
        getElementById: id => (id === 'widgetRoomOccupancyCard' ? card : (id === 'roomOccupancyBody' ? body : null)),
    };
    const ctx = load('room-occupancy.js', {
        document,
        isTeacherRole: () => true,
        showWidgetRoomOccupancy: true,
        getSavedRooms: () => [{ slug: 'i-a-505', name: 'А-505' }],
        getLocalDateStr: d => d.getFullYear() + '-' + String(d.getMonth() + 1).padStart(2, '0') + '-' + String(d.getDate()).padStart(2, '0'),
        parseTimeRangeToMins: () => [0, 0],
        escapeHtml: s => s,
        escapeJsString: s => s,
        _academicWeekForDate: () => 17,
        apiGet: async () => ({ week: 17, days: [] }),
    });
    await ctx.refreshRoomOccupancy(false);
    assert.equal(card.style.display, '');
    assert.match(body.innerHTML, /А-505/);
    assert.match(body.innerHTML, /Свободна сейчас/);
    assert.doesNotMatch(body.innerHTML, /🚪/);
    assert.match(body.innerHTML, /removeSavedRoom\('i-a-505'\)/);
});
