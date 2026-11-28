/**
 * Calendar: day, week and month, with a mini month, the calendar list (show
 * and hide) and the open event on the right. Events are made, changed and
 * deleted in the right panel; in day and week they can also be dragged.
 *
 * Route: #/calendar, or #/calendar/event/<id>[/<occurrence start>] to open one.
 *
 * Times come from the server as UTC milliseconds. A timed event is shown in
 * this computer's time; an all-day event is a date (midnight UTC) and is
 * read with UTC getters, so it stays on its day in every time zone. The
 * clock follows the system's 12 or 24 hours (dom.js clockTime) and the week
 * starts on the system's first day of the week.
 */

import { api } from "../api.js";
import { clockTime, h, mount } from "../dom.js";
import { icon } from "../icons.js";
import * as store from "../store.js";
import { errorLine, foldLine, seg, switchEl, toast } from "../ui.js";

const DAY = 86_400_000;
const HOUR_PX = 48;
const MIN_PX = HOUR_PX / 60;
const VIEW_KEY = "athena-lite.calendar.view";
const VIEWS = [{ value: "day", label: "Day" }, { value: "week", label: "Week" }, { value: "month", label: "Month" }];
const REPEATS = [
  { value: "", label: "Does not repeat" },
  { value: "FREQ=DAILY", label: "Every day" },
  { value: "FREQ=WEEKLY", label: "Every week" },
  { value: "FREQ=WEEKLY;INTERVAL=2", label: "Every 2 weeks" },
  { value: "FREQ=MONTHLY", label: "Every month" },
  { value: "FREQ=YEARLY", label: "Every year" },
];

/* ---------- Dates ---------- */

function weekInfo(locale) {
  try {
    const loc = new Intl.Locale(locale || "en-US");
    return (typeof loc.getWeekInfo === "function" ? loc.getWeekInfo() : loc.weekInfo) ?? null;
  } catch {
    return null;
  }
}

/** The first day of the week for a locale, as a JS day (0 is Sunday). Monday when unknown. */
/**
 * How many lines of its title a timed block of `height` px can show: 12 px
 * text at line height 1.3, inside 4 px padding and a 1 px border, under the
 * 10.5 px time line unless the time has no line of its own (`noTimeLine`).
 */
export function titleLines(height, noTimeLine = false) {
  const room = height - 10 - (noTimeLine ? 0 : 14);
  return Math.max(1, Math.floor(room / 15.6));
}

export function weekStartFor(locale) {
  const first = Number(weekInfo(locale)?.firstDay);
  return first >= 1 && first <= 7 ? first % 7 : 1;
}

/** The weekend days for a locale, as JS days. Saturday and Sunday when unknown. */
export function weekendFor(locale) {
  const days = weekInfo(locale)?.weekend;
  return new Set(Array.isArray(days) && days.length ? days.map((d) => Number(d) % 7) : [6, 0]);
}

const locale = () => globalThis.navigator?.language || "en-US";

export function startOfDay(value) {
  const d = new Date(value);
  d.setHours(0, 0, 0, 0);
  return d;
}

export function addDays(value, n) {
  const d = new Date(value);
  d.setDate(d.getDate() + n);
  return d;
}

export function startOfWeek(value, first = weekStartFor(locale())) {
  const d = startOfDay(value);
  return addDays(d, -((d.getDay() - first + 7) % 7));
}

const pad = (n) => String(n).padStart(2, "0");
const localKey = (d) => `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
const utcKey = (ms) => { const d = new Date(ms); return `${d.getUTCFullYear()}-${pad(d.getUTCMonth() + 1)}-${pad(d.getUTCDate())}`; };
const sameDay = (a, b) => localKey(a) === localKey(b);
const dateOf = (key) => { const [y, m, d] = key.split("-").map(Number); return new Date(y, m - 1, d); };

/** "9 AM" or "09", the hour labels down the side. */
function hourLabel(hour) {
  const d = new Date(2000, 0, 1, hour);
  return clockTime(d.getTime()).replace(":00", "");
}

/** Whether an entry falls on a local day. */
function onDay(entry, day) {
  if (entry.allDay) {
    const key = localKey(day);
    return utcKey(entry.startAt) <= key && key < utcKey(Math.max(entry.endAt, entry.startAt + DAY));
  }
  const start = day.getTime();
  const end = addDays(day, 1).getTime();
  return entry.startAt < end && entry.endAt > start;
}

/** "Fri, Nov 27 · 3:00 PM to 4:00 PM", or "Fri, Nov 27, all day". */
export function whenText(entry) {
  const day = (ms, utc) => new Date(ms).toLocaleDateString("en-US", { weekday: "long", month: "short", day: "numeric", timeZone: utc ? "UTC" : undefined });
  if (entry.allDay) {
    const lastDay = entry.endAt - DAY > entry.startAt ? ` to ${day(entry.endAt - DAY, true)}` : "";
    return `${day(entry.startAt, true)}${lastDay}, all day`;
  }
  const end = sameDay(new Date(entry.startAt), new Date(entry.endAt - 1))
    ? clockTime(entry.endAt) : `${day(entry.endAt)} ${clockTime(entry.endAt)}`;
  return `${day(entry.startAt)} · ${clockTime(entry.startAt)} to ${end}`;
}

/** Side by side for overlapping events: each gets a column and the number of columns in its cluster. */
export function layoutDay(items) {
  const sorted = [...items].sort((a, b) => a.s - b.s || (b.e - b.s) - (a.e - a.s));
  const out = [];
  let cluster = [];
  let clusterEnd = -Infinity;
  let columns = [];
  const finish = () => { for (const item of cluster) item.n = columns.length; };
  for (const item of sorted) {
    if (item.s >= clusterEnd) {
      finish();
      cluster = [];
      columns = [];
    }
    let col = columns.findIndex((end) => end <= item.s);
    if (col === -1) {
      col = columns.length;
      columns.push(item.e);
    } else {
      columns[col] = item.e;
    }
    const placed = { ...item, col };
    cluster.push(placed);
    out.push(placed);
    clusterEnd = Math.max(clusterEnd, item.e);
  }
  finish();
  return out;
}

function readView() {
  try {
    const value = localStorage.getItem(VIEW_KEY);
    return VIEWS.some((v) => v.value === value) ? value : "week";
  } catch {
    return "week";
  }
}

function writeView(value) {
  try {
    localStorage.setItem(VIEW_KEY, value);
  } catch {
    /* only a convenience */
  }
}

const quoted = (name) => (/[,;"]/.test(name) ? `"${name.replace(/"/g, "'")}"` : name);
const peopleText = (people) => (people ?? []).map((p) => (p.name ? `${quoted(p.name)} <${p.address}>` : p.address)).filter(Boolean).join(", ");

/** Addresses typed in one line: "Lena Berg <lena@x>, omar@x". A quoted name may hold a comma. */
export function parsePeople(text) {
  return [...String(text || "").matchAll(/"[^"]*"\s*<[^<>]+>|[^,;<>"]*<[^<>]+>|[^\s,;<>"]+@[^\s,;<>"]+/g)].map((m) => m[0].trim()).filter(Boolean);
}

function vaultHash(path) {
  return `#/vault/${String(path).split("/").map(encodeURIComponent).join("/")}`;
}

function linksIn(text) {
  return [...new Set([...String(text || "").matchAll(/https?:\/\/[^\s<>"')]+/g)].map((m) => m[0].replace(/[.,;:!?]+$/, "")))].slice(0, 5);
}

/* ---------- The page ---------- */

export function renderCalendar(route) {
  const st = {
    view: readView(),
    anchor: startOfDay(Date.now()),
    mini: startOfDay(Date.now()),
    events: [],
    calendars: [],
    loaded: false,
    error: "",
    selectedKey: "",
    selected: null,
    draft: null,
    saving: false,
    formError: "",
    confirm: null,
    busy: false,
    // Events whose people are opened past their one line, by key.
    openPeople: new Set(),
  };
  const first = weekStartFor(locale());
  const weekend = weekendFor(locale());
  let dragging = null;
  let scrolled = false;
  let loadSeq = 0;

  const range = () => {
    if (st.view === "day") return { start: st.anchor, days: 1 };
    if (st.view === "week") return { start: startOfWeek(st.anchor, first), days: 7 };
    const firstOfMonth = new Date(st.anchor.getFullYear(), st.anchor.getMonth(), 1);
    return { start: startOfWeek(firstOfMonth, first), days: 42 };
  };
  // Week and month leave out the weekend when "Only show weekdays" is on (Settings, Calendar).
  const noWeekends = () => store.state.boot?.prefs?.calendarWeekdays === true && weekend.size < 7;
  const weekdaysOnly = () => st.view !== "day" && noWeekends();
  const dayList = () => {
    const r = range();
    const days = Array.from({ length: r.days }, (_, i) => addDays(r.start, i));
    return weekdaysOnly() ? days.filter((d) => !weekend.has(d.getDay())) : days;
  };

  const load = async () => {
    const seq = ++loadSeq;
    const r = range();
    const start = addDays(r.start, -1).getTime();
    const end = addDays(r.start, r.days + 1).getTime();
    try {
      const data = await api.get(`/api/calendar/agenda?start=${start}&end=${end}`);
      if (seq !== loadSeq) return;
      st.events = data.events ?? [];
      st.calendars = data.calendars ?? [];
      st.error = "";
      if (st.selectedKey) st.selected = st.events.find((e) => e.key === st.selectedKey) ?? st.selected;
    } catch (error) {
      if (seq !== loadSeq) return;
      st.error = error.message;
    }
    st.loaded = true;
    render();
  };

  const go = (view, anchor) => {
    if (view) {
      st.view = view;
      writeView(view);
    }
    if (anchor) {
      st.anchor = startOfDay(anchor);
      st.mini = new Date(st.anchor);
    }
    scrolled = false;
    render();
    load();
  };

  const step = (direction) => {
    const a = st.anchor;
    if (st.view === "day") {
      // Day by day steps over the weekend too when it is hidden.
      let next = addDays(a, direction);
      while (noWeekends() && weekend.has(next.getDay())) next = addDays(next, direction);
      go(null, next);
    }
    else if (st.view === "week") go(null, addDays(a, 7 * direction));
    else go(null, new Date(a.getFullYear(), a.getMonth() + direction, 1));
  };

  const select = (entry) => {
    st.selectedKey = entry?.key ?? "";
    st.selected = entry ?? null;
    st.draft = null;
    st.confirm = null;
    st.formError = "";
    render();
  };

  /* Header */

  const title = () => {
    const a = st.anchor;
    if (st.view === "day") return a.toLocaleDateString("en-US", { weekday: "long", month: "long", day: "numeric", year: "numeric" });
    if (st.view === "week") {
      const days = dayList();
      const s = days[0];
      const e = days[days.length - 1];
      if (s.getMonth() === e.getMonth()) return s.toLocaleDateString("en-US", { month: "long", year: "numeric" });
      const left = s.toLocaleDateString("en-US", { month: "short", year: s.getFullYear() === e.getFullYear() ? undefined : "numeric" });
      return `${left} and ${e.toLocaleDateString("en-US", { month: "short", year: "numeric" })}`;
    }
    return a.toLocaleDateString("en-US", { month: "long", year: "numeric" });
  };

  const header = () => {
    const unit = st.view === "day" ? "day" : st.view === "week" ? "week" : "month";
    return h("div", { class: "calhead" },
      h("h1", { class: "title cal-title", id: "view-title", text: title() }),
      h("button", { class: "icon-btn cal-prev", type: "button", title: `Previous ${unit}`, "aria-label": `Previous ${unit}`, onclick: () => step(-1) }, icon("chevron")),
      h("button", { class: "icon-btn", type: "button", title: `Next ${unit}`, "aria-label": `Next ${unit}`, onclick: () => step(1) }, icon("chevron")),
      h("button", { class: "btn sm", type: "button", text: "Today", onclick: () => go(null, Date.now()) }),
      h("span", { class: "sp" }),
      seg(VIEWS, st.view, (value) => go(value), "View"),
      h("button", { class: "btn primary", type: "button", onclick: () => newEvent() }, icon("plus"), "New event"));
  };

  /* Week and day */

  const eventButton = (entry, { top, height, col = 0, n = 1, compact = false } = {}) => {
    const canDrag = !entry.readOnly && entry.mine;
    const short = height !== undefined && height < 34;
    const snug = height !== undefined && !short && !compact && !entry.allDay && height < 60;
    const node = h("button", {
      class: `ev${entry.readOnly ? " ro" : ""}${entry.key === st.selectedKey ? " sel" : ""}${entry.allDay ? " allday" : ""}${compact ? " pill" : ""}${entry.pending ? " pending" : ""}`,
      type: "button",
      dataset: { key: entry.key },
      draggable: canDrag ? "true" : null,
      title: `${entry.title}, ${whenText(entry)}`,
      style: top !== undefined ? { top: `${top}px`, height: `${height}px`, left: `calc(${(col / n) * 100}% + 3px)`, width: `calc(${100 / n}% - 6px)` } : null,
      onclick: (event) => { event.stopPropagation(); select(entry); },
      ondragstart: (event) => {
        dragging = entry;
        try {
          event.dataTransfer?.setData("text/plain", entry.key);
        } catch {
          /* the drag still works from `dragging` */
        }
      },
      ondragend: () => { dragging = null; },
    },
    !entry.allDay && !short && !compact && !snug ? h("small", { text: clockTime(entry.startAt) }) : null,
    !entry.allDay && compact ? h("small", { class: "inline", text: clockTime(entry.startAt) }) : null,
    // An hour or less has room for two lines of title only without the time line;
    // its place on the grid and the tooltip still say when it is.
    h("span", { class: "ev-t", text: entry.title }));
    // Whole lines of the title that fit, so a long title never shows half a line.
    if (height !== undefined && !compact) node.style.setProperty("--lines", String(titleLines(height, short || snug)));
    return node;
  };

  const dropOnColumn = (day, event, column) => {
    if (!dragging) return;
    event.preventDefault();
    const entry = dragging;
    dragging = null;
    const rect = column.getBoundingClientRect?.() ?? { top: 0 };
    const minutes = Math.max(0, Math.min(24 * 60 - 15, Math.round(((event.clientY ?? 0) - rect.top) / MIN_PX / 15) * 15));
    const length = entry.allDay ? 60 * 60_000 : entry.endAt - entry.startAt;
    const startAt = new Date(day.getFullYear(), day.getMonth(), day.getDate(), Math.floor(minutes / 60), minutes % 60).getTime();
    move(entry, { startAt, endAt: startAt + length, allDay: false });
  };

  const dropOnDay = (day, event) => {
    if (!dragging) return;
    event.preventDefault();
    const entry = dragging;
    dragging = null;
    if (entry.allDay) {
      const startAt = Date.UTC(day.getFullYear(), day.getMonth(), day.getDate());
      move(entry, { startAt, endAt: startAt + (entry.endAt - entry.startAt), allDay: true });
      return;
    }
    const was = new Date(entry.startAt);
    const startAt = new Date(day.getFullYear(), day.getMonth(), day.getDate(), was.getHours(), was.getMinutes()).getTime();
    move(entry, { startAt, endAt: startAt + (entry.endAt - entry.startAt), allDay: false });
  };

  const timeGrid = () => {
    const days = dayList();
    const today = new Date();
    const cols = { gridTemplateColumns: `52px repeat(${days.length}, minmax(0, 1fr))` };
    const head = h("div", { class: "wk-head", style: cols },
      h("div", { class: "gut" }),
      days.map((d) => h("button", {
        class: `wd${sameDay(d, today) ? " today" : ""}${weekend.has(d.getDay()) ? " off" : ""}`, type: "button",
        "aria-label": d.toLocaleDateString("en-US", { weekday: "long", month: "long", day: "numeric" }),
        onclick: () => go("day", d),
      }, h("span", { text: d.toLocaleDateString("en-US", { weekday: "short" }) }), h("b", { text: String(d.getDate()) }))),
      h("div", { class: "gut allday-label", text: "all day" }),
      days.map((d) => h("div", {
        class: `alld${weekend.has(d.getDay()) ? " off" : ""}`, dataset: { day: localKey(d) },
        ondragover: (event) => { if (dragging) event.preventDefault(); },
        ondrop: (event) => dropOnDay(d, event),
      }, st.events.filter((e) => e.allDay && onDay(e, d)).map((e) => eventButton(e, { compact: true })))));

    const hours = h("div", { class: "hours", "aria-hidden": "true" },
      Array.from({ length: 23 }, (_, i) => h("span", { style: { top: `${(i + 1) * HOUR_PX}px` }, text: hourLabel(i + 1) })));
    const columns = days.map((d) => {
      const start = d.getTime();
      const end = addDays(d, 1).getTime();
      const items = st.events.filter((e) => !e.allDay && onDay(e, d))
        .map((e) => ({ entry: e, s: Math.max(e.startAt, start), e: Math.min(e.endAt, end) }));
      const column = h("div", {
        class: `day${weekend.has(d.getDay()) ? " off" : ""}`, dataset: { day: localKey(d) },
        ondragover: (event) => { if (dragging) event.preventDefault(); },
        ondblclick: (event) => {
          if (event.target !== column) return;
          const rect = column.getBoundingClientRect?.() ?? { top: 0 };
          const minutes = Math.max(0, Math.floor(((event.clientY ?? 0) - rect.top) / MIN_PX / 30) * 30);
          newEvent(new Date(d.getFullYear(), d.getMonth(), d.getDate(), Math.floor(minutes / 60), minutes % 60));
        },
      }, layoutDay(items).map((item) => eventButton(item.entry, {
        top: ((item.s - start) / 60_000) * MIN_PX,
        height: Math.max(18, ((item.e - item.s) / 60_000) * MIN_PX - 2),
        col: item.col, n: item.n,
      })), sameDay(d, today) ? h("div", { class: "now", style: { top: `${((Date.now() - start) / 60_000) * MIN_PX}px` } }) : null);
      column.addEventListener("drop", (event) => dropOnColumn(d, event, column));
      return column;
    });
    const body = h("div", { class: "wk-body", style: cols }, hours, columns);
    if (!scrolled) {
      scrolled = true;
      requestAnimationFrame(() => {
        const shown = el.querySelector(".wk-body");
        if (shown) shown.scrollTop = 7 * HOUR_PX;
      });
    }
    return h("div", { class: `week fade${st.view === "day" ? " one" : ""}` }, head, body);
  };

  /* Month */

  const monthGrid = () => {
    const days = dayList();
    const today = new Date();
    const month = st.anchor.getMonth();
    const perWeek = days.length / 6;
    return h("div", { class: "month fade", style: { gridTemplateColumns: `repeat(${perWeek}, minmax(0, 1fr))` } },
      days.slice(0, perWeek).map((d) => h("div", { class: "mhead", text: d.toLocaleDateString("en-US", { weekday: "short" }) })),
      days.map((d) => {
        const items = st.events.filter((e) => onDay(e, d));
        const shown = items.slice(0, 3);
        return h("div", {
          class: `mday${d.getMonth() !== month ? " out" : ""}${weekend.has(d.getDay()) ? " off" : ""}${sameDay(d, today) ? " today" : ""}`,
          dataset: { day: localKey(d) },
          ondragover: (event) => { if (dragging) event.preventDefault(); },
          ondrop: (event) => dropOnDay(d, event),
        },
        h("button", { class: "mnum", type: "button", text: String(d.getDate()), "aria-label": d.toLocaleDateString("en-US", { weekday: "long", month: "long", day: "numeric" }),
          onclick: () => go("day", d) }),
        shown.map((e) => eventButton(e, { compact: true })),
        items.length > shown.length ? h("button", { class: "mmore", type: "button", text: `${items.length - shown.length} more`, onclick: () => go("day", d) }) : null);
      }));
  };

  /* Side: mini month, calendars, the event */

  const miniMonth = () => {
    const m = st.mini;
    const firstOfMonth = new Date(m.getFullYear(), m.getMonth(), 1);
    const startDay = startOfWeek(firstOfMonth, first);
    const days = Array.from({ length: 42 }, (_, i) => addDays(startDay, i));
    const shown = new Set(st.view === "month" ? [] : dayList().map(localKey));
    const today = new Date();
    const shift = (n) => { st.mini = new Date(m.getFullYear(), m.getMonth() + n, 1); render(); };
    return h("div", { class: "mini" },
      h("div", { class: "mini-head" },
        h("span", { class: "mini-title", text: m.toLocaleDateString("en-US", { month: "long", year: "numeric" }) }),
        h("button", { class: "icon-btn mini-btn cal-prev", type: "button", "aria-label": "Previous month", onclick: () => shift(-1) }, icon("chevron")),
        h("button", { class: "icon-btn mini-btn", type: "button", "aria-label": "Next month", onclick: () => shift(1) }, icon("chevron"))),
      h("div", { class: "mini-grid" },
        days.slice(0, 7).map((d) => h("span", { class: "mini-wd", text: d.toLocaleDateString("en-US", { weekday: "narrow" }) })),
        days.map((d) => h("button", {
          class: `mini-day${d.getMonth() !== m.getMonth() ? " out" : ""}${sameDay(d, today) ? " today" : ""}${shown.has(localKey(d)) ? " in" : ""}`,
          type: "button", text: String(d.getDate()), dataset: { day: localKey(d) },
          "aria-label": d.toLocaleDateString("en-US", { weekday: "long", month: "long", day: "numeric", year: "numeric" }),
          onclick: () => go(st.view === "month" ? "month" : null, d),
        }))));
  };

  const toggleCalendar = async (calendar, on) => {
    await api.patch(`/api/calendar/calendars/${calendar.id}`, { enabled: on });
    calendar.enabled = on;
    await load();
  };

  const calendarList = () => h("div", { class: "cal-list" },
    h("div", { class: "cal-list-head" }, h("h3", { text: "Calendars" }), h("a", { class: "more cal-manage", href: "#/settings/calendar", text: "Manage" })),
    st.calendars.length
      ? st.calendars.map((c) => h("div", { class: "calrow" },
        h("span", { class: `sw${c.readOnly ? " ro" : ""}`, "aria-hidden": "true" }),
        h("span", { class: "calrow-name", text: c.name }),
        c.readOnly ? h("span", { class: "faint small", text: "read only" }) : null,
        c.lastError ? h("span", { class: "cal-warn", title: c.lastError, text: "!" }) : null,
        h("span", { class: "sp" }),
        switchEl({ on: c.enabled, label: `Show ${c.name}`, onChange: (on) => toggleCalendar(c, on) })))
      : h("p", { class: "faint small cal-none", text: st.loaded ? "No calendars yet." : "Loading..." }));

  const meta = (name, ...content) => [icon(name), h("div", { class: "meta-v" }, ...content)];

  const openNote = async (entry) => {
    if (entry.note) {
      location.hash = vaultHash(entry.note);
      return;
    }
    st.busy = true;
    render();
    try {
      const made = await api.post(`/api/calendar/events/${entry.id}/note`, { occurrenceAt: entry.occurrenceAt });
      entry.note = made.path;
      st.busy = false;
      toast(made.created ? "Meeting note made." : "Opened the meeting note.");
      location.hash = vaultHash(made.path);
    } catch (error) {
      st.busy = false;
      toast(error.message);
      render();
    }
  };

  const personRow = (p) => h("div", { class: "person", title: p.address },
    h("span", { text: p.name || p.address }),
    p.response && p.response !== "none" ? h("span", { class: "faint small", text: ` ${p.response}` }) : null);

  // One person shows as is; more keep to one line of names until opened,
  // and the open list adds who said yes or no.
  const peopleList = (entry, people) => {
    if (people.length === 1) return personRow(people[0]);
    return foldLine({
      names: people.map((p) => p.name || p.address),
      open: st.openPeople.has(entry.key), label: "people",
      more: people.some((p) => p.response && p.response !== "none"),
      full: h("div", { class: "people-all" }, people.map(personRow)),
      onToggle: (next) => { if (next) st.openPeople.add(entry.key); else st.openPeople.delete(entry.key); render(); },
    });
  };

  const details = (entry) => {
    const links = linksIn(`${entry.url} ${entry.location} ${entry.description}`);
    const people = entry.attendees ?? [];
    const canEdit = !entry.readOnly && entry.mine;
    const noteName = entry.note ? entry.note.split("/").pop().replace(/\.md$/i, "") : "";
    return h("div", { class: "evd fade" },
      h("h2", { text: entry.title }),
      h("div", { class: "faint evd-when", text: whenText(entry) }),
      h("div", { class: "meta" },
        entry.location ? meta("pin", h("span", { text: entry.location })) : null,
        people.length ? meta("people", peopleList(entry, people)) : null,
        entry.organizer && !entry.mine ? meta("mail", h("span", { text: `From ${entry.organizer.name || entry.organizer.address}` })) : null,
        meta("calendar", h("span", { text: entry.calendar })),
        entry.repeatText ? meta("repeat", h("span", { text: entry.repeatText })) : null,
        links.length ? meta("link", links.map((url) => h("a", { class: "evd-link", href: url, target: "_blank", rel: "noopener noreferrer", text: url }))) : null,
        entry.note ? meta("file", h("a", { class: "evd-link", href: vaultHash(entry.note), text: noteName })) : null),
      entry.description ? h("p", { class: "evd-desc", text: entry.description }) : null,
      entry.pending ? h("p", { class: "faint small", text: "Waiting to reach the calendar server." }) : null,
      h("div", { class: "evd-acts" },
        h("button", { class: "btn sm", type: "button", disabled: st.busy || null, onclick: () => openNote(entry) }, icon("pen"), entry.note ? "Open note" : "Meeting note"),
        canEdit ? h("button", { class: "btn sm ghost", type: "button", text: "Edit", onclick: () => edit(entry) }) : null,
        !entry.readOnly ? h("button", { class: "btn sm ghost", type: "button", text: "Delete", onclick: () => { st.confirm = { kind: "delete", entry }; render(); } }) : null),
      entry.readOnly ? h("p", { class: "faint small evd-note", text: entry.kind === "ics" ? "From a calendar link. Read only." : "Read only on its server." })
        : !entry.mine ? h("p", { class: "faint small evd-note", text: `${entry.organizer?.name || entry.organizer?.address || "Someone else"} sent this invite. Only they can change it.` })
          : entry.note ? null : h("p", { class: "faint small evd-note", text: "The meeting note goes to Vault/Meetings." }));
  };

  const confirmBox = () => {
    const { kind, entry, change } = st.confirm;
    const cancel = h("button", { class: "btn sm ghost", type: "button", text: "Cancel", onclick: () => { st.confirm = null; render(); } });
    if (kind === "delete") {
      return h("div", { class: "evd cal-ask", role: "alertdialog", "aria-label": "Delete" },
        h("p", { class: "cal-ask-t", text: entry.repeats ? `Delete "${entry.title}"? It repeats.` : `Delete "${entry.title}"?` }),
        people(entry) ? h("p", { class: "faint small", text: entry.kind === "caldav" ? "The people invited are told by your calendar server."
          : entry.kind === "outlook" ? (entry.mine ? "Outlook tells the people invited." : "Nobody is told; it only leaves your calendar.")
            : "Nobody is told; this calendar is on this computer." }) : null,
        h("div", { class: "evd-acts" },
          entry.repeats ? [
            h("button", { class: "btn sm", type: "button", text: "This event", onclick: () => remove(entry, "occurrence") }),
            h("button", { class: "btn sm", type: "button", text: "All events", onclick: () => remove(entry, "series") })]
            : h("button", { class: "btn sm primary", type: "button", text: "Delete", onclick: () => remove(entry, "series") }),
          cancel));
    }
    return h("div", { class: "evd cal-ask", role: "alertdialog", "aria-label": "Change a repeating event" },
      h("p", { class: "cal-ask-t", text: `"${entry.title}" repeats. Change this event or all events?` }),
      h("div", { class: "evd-acts" },
        h("button", { class: "btn sm", type: "button", text: "This event", onclick: () => save(entry, change, "occurrence") }),
        h("button", { class: "btn sm", type: "button", text: "All events", onclick: () => save(entry, change, "series") }),
        cancel));
  };

  const people = (entry) => (entry.attendees ?? []).length > 0;

  /* Editing */

  const writable = () => st.calendars.filter((c) => !c.readOnly);

  const draftOf = (entry, at) => {
    const start = entry ? new Date(entry.startAt) : at;
    const end = entry ? new Date(entry.endAt) : new Date(at.getTime() + 60 * 60_000);
    const allDay = Boolean(entry?.allDay);
    const lastDay = allDay ? utcKey(entry.endAt - DAY) : localKey(end);
    const shownCalendars = writable().filter((c) => c.enabled);
    return {
      entry,
      title: entry?.title ?? "",
      allDay,
      date: allDay ? utcKey(entry.startAt) : localKey(start),
      endDate: lastDay,
      start: `${pad(start.getHours())}:${pad(start.getMinutes())}`,
      end: `${pad(end.getHours())}:${pad(end.getMinutes())}`,
      rrule: entry?.rrule ?? "",
      sourceId: entry?.sourceId ?? (shownCalendars[0] ?? writable()[0])?.id ?? "",
      location: entry?.location ?? "",
      people: peopleText(entry?.attendees),
      description: entry?.description ?? "",
    };
  };

  const newEvent = (at) => {
    let when = at;
    if (!when) {
      const now = new Date();
      const base = st.view === "month" || !dayList().some((d) => sameDay(d, now)) ? new Date(st.anchor) : now;
      when = new Date(base.getFullYear(), base.getMonth(), base.getDate(), sameDay(base, now) ? now.getHours() + 1 : 9, 0);
    }
    st.selectedKey = "";
    st.selected = null;
    st.confirm = null;
    st.formError = "";
    st.draft = draftOf(null, when);
    render();
    document.querySelector(".cal-form input[name=title]")?.focus();
  };

  const edit = (entry) => {
    st.draft = draftOf(entry);
    st.confirm = null;
    st.formError = "";
    render();
  };

  const payloadOf = (d) => {
    const [y, m, day] = d.date.split("-").map(Number);
    const out = { title: d.title.trim() || "Untitled", location: d.location.trim(), description: d.description, rrule: d.rrule,
      allDay: d.allDay, tz: Intl.DateTimeFormat().resolvedOptions().timeZone || "" };
    if (d.allDay) {
      const [ey, em, ed] = (d.endDate || d.date).split("-").map(Number);
      out.startAt = Date.UTC(y, m - 1, day);
      out.endAt = Math.max(Date.UTC(ey, em - 1, ed) + DAY, out.startAt + DAY);
    } else {
      const [sh, sm] = (d.start || "09:00").split(":").map(Number);
      const [eh, emin] = (d.end || d.start || "10:00").split(":").map(Number);
      out.startAt = new Date(y, m - 1, day, sh, sm).getTime();
      let endAt = new Date(y, m - 1, day, eh, emin).getTime();
      if (endAt <= out.startAt) endAt = addDays(new Date(endAt), 1).getTime(); // past midnight
      out.endAt = endAt;
    }
    if (!d.entry || d.people !== peopleText(d.entry.attendees)) out.attendees = parsePeople(d.people);
    if (!d.entry || d.sourceId !== d.entry.sourceId) out.sourceId = d.sourceId;
    return out;
  };

  const submit = async (event) => {
    event.preventDefault();
    const d = st.draft;
    if (!d.date) {
      st.formError = "Pick a date.";
      render();
      return;
    }
    const change = payloadOf(d);
    if (!d.entry) {
      await create(change);
      return;
    }
    if (d.entry.repeats && !change.sourceId) {
      st.confirm = { kind: "save", entry: d.entry, change };
      render();
      return;
    }
    await save(d.entry, change, "series");
  };

  const create = async (change) => {
    st.saving = true;
    st.formError = "";
    render();
    try {
      const { event } = await api.post("/api/calendar/events", change);
      st.saving = false;
      st.draft = null;
      st.selectedKey = event.key;
      st.selected = event;
      toast(event.pending ? "Saved here. It goes to the server when it can be reached." : "Event added.");
      go(null, event.allDay ? dateOf(utcKey(event.startAt)) : new Date(event.startAt));
    } catch (error) {
      st.saving = false;
      st.formError = error.message;
      render();
    }
  };

  const save = async (entry, change, scope) => {
    st.saving = true;
    st.formError = "";
    st.confirm = null;
    render();
    try {
      const body = { ...change, scope };
      if (entry.occurrenceAt !== null && entry.occurrenceAt !== undefined) body.occurrenceAt = entry.occurrenceAt;
      const { event } = await api.patch(`/api/calendar/events/${entry.id}`, body);
      st.saving = false;
      st.draft = null;
      st.selectedKey = event.key;
      st.selected = event;
      await load();
    } catch (error) {
      st.saving = false;
      if (st.draft) st.formError = error.message;
      else toast(error.message);
      render();
    }
  };

  const move = (entry, change) => {
    if (entry.readOnly || !entry.mine) return;
    if (entry.repeats) {
      st.selectedKey = entry.key;
      st.selected = entry;
      st.draft = null;
      st.confirm = { kind: "save", entry, change };
      render();
      return;
    }
    save(entry, change, "series");
  };

  const remove = async (entry, scope) => {
    st.confirm = null;
    try {
      const query = entry.occurrenceAt !== null && entry.occurrenceAt !== undefined ? `&occurrenceAt=${entry.occurrenceAt}` : "";
      await api.del(`/api/calendar/events/${entry.id}?scope=${scope}${query}`);
      st.selectedKey = "";
      st.selected = null;
      toast("Deleted.");
      await load();
    } catch (error) {
      toast(error.message);
      render();
    }
  };

  const editor = () => {
    const d = st.draft;
    const bind = (key) => (event) => { d[key] = event.target.value; };
    const field = (label, input) => h("label", { class: "field" }, h("span", { text: label }), input);
    const repeatOptions = REPEATS.some((r) => r.value === d.rrule) ? REPEATS
      : [...REPEATS, { value: d.rrule, label: d.entry?.repeatText || d.rrule }];
    const calendars = writable();
    return h("form", { class: "evd cal-form fade", onsubmit: submit, "aria-label": d.entry ? "Edit event" : "New event" },
      h("h2", { text: d.entry ? "Edit event" : "New event" }),
      field("Title", h("input", { class: "input", name: "title", value: d.title, placeholder: "Title", oninput: bind("title"), autocomplete: "off" })),
      h("div", { class: "cal-allday" }, h("span", { text: "All day" }),
        switchEl({ on: d.allDay, label: "All day", onChange: (on) => { d.allDay = on; render(); } })),
      h("div", { class: "field-pair" },
        field(d.allDay ? "From" : "Date", h("input", { class: "input", type: "date", name: "date", value: d.date, oninput: bind("date"), required: true })),
        d.allDay ? field("To", h("input", { class: "input", type: "date", name: "endDate", value: d.endDate, oninput: bind("endDate") })) : null),
      d.allDay ? null : h("div", { class: "field-pair" },
        field("Starts", h("input", { class: "input", type: "time", name: "start", value: d.start, step: 300, oninput: bind("start") })),
        field("Ends", h("input", { class: "input", type: "time", name: "end", value: d.end, step: 300, oninput: bind("end") }))),
      // Outlook keeps its own repeat rules: set them up there.
      calendars.find((c) => c.id === d.sourceId)?.kind === "outlook"
        ? (d.entry?.repeats ? h("p", { class: "faint small cal-outlook-repeat", text: "Repeats in Outlook. Change the repeat there." }) : null)
        : field("Repeat", h("select", { class: "input", name: "rrule", onchange: bind("rrule") },
          repeatOptions.map((r) => h("option", { value: r.value, selected: r.value === d.rrule || null, text: r.label })))),
      field("Calendar", h("select", { class: "input", name: "sourceId", onchange: bind("sourceId") },
        calendars.length ? calendars.map((c) => h("option", { value: c.id, selected: c.id === d.sourceId || null, text: c.name }))
          : h("option", { value: "", text: "A new one on this computer" }))),
      field("Place", h("input", { class: "input", name: "location", value: d.location, placeholder: "Room or address", oninput: bind("location") })),
      field("People", h("input", { class: "input", name: "people", value: d.people, placeholder: "Email addresses", oninput: bind("people"), spellcheck: "false" })),
      field("Notes", h("textarea", { class: "input cal-notes", name: "description", rows: 4, oninput: bind("description") }, d.description)),
      st.formError ? errorLine(st.formError) : null,
      h("div", { class: "actions" },
        h("button", { class: "btn ghost sm", type: "button", text: "Cancel", onclick: () => {
          st.draft = null;
          st.formError = "";
          render();
          if (stale) {
            stale = false;
            load();
          }
        } }),
        h("button", { class: "btn primary sm", type: "submit", disabled: st.saving || null, text: st.saving ? "Saving..." : d.entry ? "Save" : "Add event" })));
  };

  const side = () => h("aside", { class: "calside", "aria-label": "Calendar details" },
    miniMonth(),
    calendarList(),
    st.confirm ? confirmBox() : st.draft ? editor() : st.selected ? details(st.selected) : null);

  const main = () => {
    if (st.loaded && !st.calendars.length && !st.events.length) {
      return h("div", { class: "calmain" }, header(), h("div", { class: "empty cal-empty" }, h("div", null,
        h("i", { class: "mark", "aria-hidden": "true" }),
        h("p", { text: "No calendars yet." }),
        h("p", { class: "sub", text: "Add a CalDAV account or a calendar link, or just make an event here." }),
        h("p", null, h("a", { class: "btn sm cal-add", href: "#/settings/calendar", text: "Add a calendar" })))));
    }
    return h("div", { class: "calmain" }, header(), st.error ? errorLine(st.error) : null, st.view === "month" ? monthGrid() : timeGrid());
  };

  const el = h("section", { class: "view cal-view", "aria-labelledby": "view-title" });
  const render = () => {
    const keep = el.querySelector(".wk-body")?.scrollTop;
    mount(el, h("div", { class: "calwrap" }, main(), side()));
    if (keep !== undefined && scrolled) {
      const body = el.querySelector(".wk-body");
      if (body) body.scrollTop = keep;
    }
  };

  const openFromRoute = async (r) => {
    const match = /^event\/([^/]+)(?:\/(\d+))?$/.exec(r?.sub || "");
    if (!match) return;
    try {
      const query = match[2] ? `?occurrenceAt=${match[2]}` : "";
      const { event } = await api.get(`/api/calendar/events/${encodeURIComponent(match[1])}${query}`);
      st.selectedKey = event.key;
      st.selected = event;
      go(st.view === "month" ? "week" : null, event.allDay ? dateOf(utcKey(event.startAt)) : new Date(event.startAt));
    } catch (error) {
      toast(error.message);
    }
  };

  let liveTimer = null;
  // Not while an event is being written: a redraw would take the cursor away.
  let stale = false;
  const offLive = store.on("live:calendar", () => {
    clearTimeout(liveTimer);
    if (st.draft) {
      stale = true;
      return;
    }
    liveTimer = setTimeout(load, 250);
  });
  const onKey = (event) => {
    if (event.key === "Escape" && (st.draft || st.confirm || st.selected)) {
      if (st.draft || st.confirm) { st.draft = null; st.confirm = null; } else select(null);
      render();
    }
  };
  document.addEventListener("keydown", onKey);
  let weekdaysWas = noWeekends();
  const offPrefs = store.on("prefs", () => {
    if (noWeekends() === weekdaysWas) return;
    weekdaysWas = noWeekends();
    render();
  });

  render();
  load();
  openFromRoute(route);

  return {
    el,
    update: (r) => openFromRoute(r),
    dispose: () => { offLive(); offPrefs(); clearTimeout(liveTimer); document.removeEventListener("keydown", onKey); },
  };
}
