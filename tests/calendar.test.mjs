/** Calendar: day, week and month, the mini month, show and hide, the open event, making, changing, moving and
 *  deleting events (all-day and repeating), meeting notes, live updates, links to one event, and the clock. */

import assert from "node:assert/strict";
import { join } from "node:path";
import { pathToFileURL } from "node:url";
import { baseState, byText, calls, click, done, goTo, settle, sources, startPage, test, text } from "./_env.mjs";

const HOUR = 3_600_000;
const DAY = 86_400_000;

let calendars = [];
let events = [];
let nextId = 1;
let noteAnswer = null;

const routes = {
  "GET /api/state": () => baseState(),
  "GET /api/egress/summary": () => baseState().egress,
  "GET /api/chat/sessions": () => ({ sessions: [] }),
  "GET /api/calendar/agenda": (_, url) => ({ events, calendars, start: Number(url.searchParams.get("start")), end: Number(url.searchParams.get("end")) }),
  "PATCH /api/calendar/calendars/work": (body) => { calendars = calendars.map((c) => (c.id === "work" ? { ...c, ...body } : c)); return { calendar: calendars[0] }; },
  "POST /api/calendar/events": (body) => {
    const id = `n${nextId++}`;
    const made = { ...entry(id, body.title, body.startAt, body.endAt - body.startAt), allDay: body.allDay, location: body.location, description: body.description };
    events = [...events, made];
    return { event: made };
  },
  "PATCH /api/calendar/events/e1": (body) => ({ event: { ...events.find((e) => e.id === "e1"), ...body } }),
  "PATCH /api/calendar/events/s1": (body) => ({ event: { ...events.find((e) => e.id === "s1"), ...body } }),
  "DELETE /api/calendar/events/e1": () => { events = events.filter((e) => e.id !== "e1"); return { ok: true, title: "Supplier call", skipped: false }; },
  "DELETE /api/calendar/events/s1": () => ({ ok: true, title: "Standup", skipped: true }),
  "POST /api/calendar/events/e1/note": () => noteAnswer(),
  "GET /api/calendar/events/e2": () => ({ event: events.find((e) => e.id === "e2") }),
};

const { document, window } = await startPage({ routes, hash: "#/chat" });
const cal = await import(pathToFileURL(join(process.cwd(), "static", "js", "views", "calendar.js")).href);
const { clockTime } = await import(pathToFileURL(join(process.cwd(), "static", "js", "dom.js")).href);
const store = await import(pathToFileURL(join(process.cwd(), "static", "js", "store.js")).href);

const week = cal.startOfWeek(new Date());
const at = (dayIndex, hour, minute = 0) => new Date(week.getFullYear(), week.getMonth(), week.getDate() + dayIndex, hour, minute).getTime();
const utcDate = (dayIndex) => { const d = cal.addDays(week, dayIndex); return Date.UTC(d.getFullYear(), d.getMonth(), d.getDate()); };

function entry(id, title, startAt, length = HOUR, extra = {}) {
  return {
    id, key: `${id}:${startAt}`, occurrenceAt: null, startAt, endAt: startAt + length, allDay: false, title, location: "", description: "",
    url: "", sourceId: "work", calendar: "Work", kind: "caldav", readOnly: false, mine: true, repeats: false, rrule: "", repeatText: "",
    status: "confirmed", organizer: null, attendees: [], pending: null, note: null, tz: "", ...extra,
  };
}

function reset() {
  calendars = [
    { id: "work", name: "Work", kind: "caldav", enabled: true, readOnly: false, host: "caldav.nordvik.example", lastError: null },
    { id: "team", name: "Team", kind: "ics", enabled: true, readOnly: true, host: "feeds.example", lastError: null },
  ];
  events = [
    entry("e1", "Supplier call", at(1, 13), HOUR, {
      location: "Room 3 and https://meet.example/supplier", description: "Bring the October figures.",
      attendees: [{ name: "Lena Berg", address: "lena@nordvik.example", kind: "required", response: "accepted" },
        { name: "", address: "omar@nordvik.example", kind: "required", response: "none" }],
    }),
    entry("e2", "Logistics review", at(1, 13, 30), HOUR),
    entry("s1", "Standup", at(2, 9), 15 * 60_000, { repeats: true, occurrenceAt: at(2, 9), rrule: "FREQ=DAILY", repeatText: "Every day" }),
    entry("a1", "Offsite", utcDate(3), DAY, { allDay: true }),
    entry("r1", "Team lunch", at(4, 12), HOUR, { sourceId: "team", calendar: "Team", kind: "ics", readOnly: true }),
    entry("p1", "Planning block with a long title that runs on", at(5, 9), 2 * HOUR),
  ];
}
reset();

await test("the rail opens Calendar on the week, starting on the system's first day", async () => {
  await goTo("#/calendar");
  await settle(40);
  assert.equal(document.querySelector('.side [aria-current="page"]').dataset.area, "calendar");
  const heads = [...document.querySelectorAll(".wk-head .wd")];
  assert.equal(heads.length, 7);
  assert.equal(heads[0].querySelector("span").textContent, week.toLocaleDateString("en-US", { weekday: "short" }));
  assert.equal(document.querySelectorAll(".wk-head .wd.today").length, 1);
  assert.equal(document.querySelector('[aria-pressed="true"]').textContent, "Week");
  const query = calls.filter((c) => c.path === "/api/calendar/agenda").at(-1).query;
  assert.match(query, new RegExp(`start=${cal.addDays(week, -1).getTime()}&end=${cal.addDays(week, 8).getTime()}`));
  assert.equal(document.title, "Calendar · Project Athena");
});

await test("timed events sit at their time, side by side when they overlap, all-day ones in their own row", () => {
  const columns = [...document.querySelectorAll(".wk-body .day")];
  const call = columns[1].querySelector('[data-key^="e1:"]');
  const review = columns[1].querySelector('[data-key^="e2:"]');
  assert.equal(call.style.top, `${13 * 48}px`);
  assert.equal(call.style.height, "46px");
  assert.equal(review.style.top, `${13.5 * 48}px`);
  assert.ok(call.style.width.includes("50%") && review.style.left.includes("50%"), "two columns for the overlap");
  const block = columns[5].querySelector('[data-key^="p1:"]');
  assert.equal(text(block.querySelector("small")), clockTime(at(5, 9)), "a longer block shows its time on a line of its own");
  const allDay = [...document.querySelectorAll(".wk-head .alld")];
  assert.ok(allDay[3].querySelector('[data-key^="a1:"]'), "the all-day event is on its date");
  assert.equal(allDay[2].querySelector(".ev"), null);
  assert.ok(columns[4].querySelector(".ev.ro"), "a read-only event is drawn dashed");
});

await test("a timed block shows only whole lines of its title", () => {
  const call = document.querySelector('.wk-body [data-key^="e1:"]');
  assert.equal(call.style.getPropertyValue("--lines"), "2", "an hour fits two whole lines of title");
  assert.equal(call.querySelector("small"), null, "without a time line, which its place on the grid gives");
  assert.match(call.getAttribute("title"), /^Supplier call, /);
  assert.equal(cal.titleLines(46, true), 2);
  assert.equal(document.querySelector('.wk-body [data-key^="p1:"]').style.getPropertyValue("--lines"), "4");
  assert.equal(cal.titleLines(94), 4);
  assert.equal(cal.titleLines(22, true), 1, "a short block without the time still shows a line");
  assert.equal(cal.titleLines(10), 1);
});

await test("the hours follow the system clock", () => {
  const labels = [...document.querySelectorAll(".hours span")].map((s) => s.textContent);
  assert.equal(labels.length, 23);
  assert.equal(labels[12], clockTime(new Date(2000, 0, 1, 13).getTime()).replace(":00", ""));
});

await test("an open event shows its time, place, people, calendar, links and notes", async () => {
  click(document.querySelector('.wk-body [data-key^="e1:"]'));
  await settle();
  let panel = document.querySelector(".calside .evd");
  assert.equal(text(panel.querySelector("h2")), "Supplier call");
  assert.equal(text(panel.querySelector(".evd-when")), cal.whenText(events[0]));
  assert.match(text(panel.querySelector(".evd-when")), new RegExp(`${clockTime(at(1, 13))} to ${clockTime(at(1, 14))}`.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")));
  assert.match(text(panel), /Room 3 and https:\/\/meet\.example\/supplier/);
  const people = panel.querySelector(".fold");
  assert.equal(text(people.querySelector(".fold-line")), "Lena Berg, omar@nordvik.example", "two or more people keep to one line");
  assert.equal(panel.querySelector(".person"), null);
  const all = people.querySelector(".fold-btn");
  assert.equal(all.hidden, false, "shown because the open list says who accepted");
  assert.equal(text(all), "Show all 2");
  assert.equal(all.getAttribute("aria-label"), "Show all 2 people");
  click(all);
  await settle();
  panel = document.querySelector(".calside .evd");
  assert.match(text(panel), /Lena Berg accepted/);
  assert.match(text(panel), /omar@nordvik\.example/);
  assert.equal(panel.querySelectorAll(".people-all .person").length, 2);
  assert.equal(text(panel.querySelector(".fold-btn")), "Show less");
  assert.equal(panel.querySelector(".fold-btn").getAttribute("aria-expanded"), "true");
  const link = panel.querySelector(".evd-link");
  assert.equal(link.getAttribute("href"), "https://meet.example/supplier");
  assert.equal(link.getAttribute("rel"), "noopener noreferrer");
  assert.equal(text(panel.querySelector(".evd-desc")), "Bring the October figures.");
  assert.ok(byText(".calside .btn", "Meeting note") && byText(".calside .btn", "Edit") && byText(".calside .btn", "Delete"));
  assert.equal(text(panel.querySelector(".evd-note")), "The meeting note goes to Vault/Meetings.");
  assert.ok(document.querySelector('.wk-body [data-key^="e1:"]').classList.contains("sel"));
});

await test("a read-only event can be read but not changed", async () => {
  click(document.querySelector('.wk-body [data-key^="r1:"]'));
  await settle();
  const panel = document.querySelector(".calside .evd");
  assert.equal(byText(".calside .btn", "Edit"), null);
  assert.equal(byText(".calside .btn", "Delete"), null);
  assert.equal(text(panel.querySelector(".evd-note")), "From a calendar link. Read only.");
  assert.equal(document.querySelector('.wk-body [data-key^="r1:"]').getAttribute("draggable"), null);
});

await test("the calendar list shows and hides calendars", async () => {
  const rows = [...document.querySelectorAll(".calside .calrow")];
  assert.deepEqual(rows.map((r) => text(r.querySelector(".calrow-name"))), ["Work", "Team"]);
  assert.equal(text(rows[1].querySelector(".faint")), "read only");
  assert.ok(document.querySelector(".calside .calrow .sw.ro"));
  assert.equal(document.querySelector(".cal-manage").getAttribute("href"), "#/settings/calendar");
  click(document.querySelector('[aria-label="Show Work"]'));
  await settle(40);
  assert.deepEqual(calls.filter((c) => c.method === "PATCH" && c.path === "/api/calendar/calendars/work").at(-1).body, { enabled: false });
});

await test("Day, Month, previous, next and Today move the window", async () => {
  click(byText(".seg button", "Day"));
  await settle(40);
  assert.equal(document.querySelectorAll(".wk-head .wd").length, 1);
  assert.match(document.querySelector(".wk-body").style.gridTemplateColumns, /repeat\(1, /, "one column for one day");
  const today = cal.startOfDay(Date.now());
  assert.equal(text(document.querySelector(".cal-title")), today.toLocaleDateString("en-US", { weekday: "long", month: "long", day: "numeric", year: "numeric" }));
  click(document.querySelector('[aria-label="Next day"]'));
  await settle(40);
  assert.match(calls.filter((c) => c.path === "/api/calendar/agenda").at(-1).query, new RegExp(`start=${today.getTime()}&`));
  click(byText(".calhead .btn", "Today"));
  click(byText(".seg button", "Month"));
  await settle(40);
  const cells = document.querySelectorAll(".month .mday");
  assert.equal(cells.length, 42);
  assert.equal(document.querySelectorAll(".month .mday.today").length, 1);
  assert.equal(text(document.querySelector(".cal-title")), new Date().toLocaleDateString("en-US", { month: "long", year: "numeric" }));
  assert.equal(localStorage.getItem("athena-lite.calendar.view"), "month");
  const offsite = document.querySelector('.month [data-key^="a1:"]');
  assert.ok(offsite && offsite.closest(".mday").dataset.day === cal.addDays(week, 3).toLocaleDateString("sv-SE"));
  click(byText(".seg button", "Week"));
  await settle(40);
});

await test("only weekdays leaves the weekend out of week and month, and day by day steps over it", async () => {
  const off = cal.weekendFor(window.navigator.language);
  const workdays = Array.from({ length: 7 }, (_, i) => cal.addDays(week, i)).filter((d) => !off.has(d.getDay()));
  store.setPrefs({ calendarWeekdays: true });
  await settle(40);
  const heads = [...document.querySelectorAll(".wk-head .wd")];
  assert.equal(heads.length, workdays.length);
  assert.deepEqual(heads.map((d) => d.querySelector("b").textContent), workdays.map((d) => String(d.getDate())));
  assert.match(document.querySelector(".wk-body").style.gridTemplateColumns, new RegExp(`repeat\\(${workdays.length}, `));
  assert.equal(document.querySelectorAll(".wk-body .day.off").length, 0, "no weekend column");
  click(byText(".seg button", "Month"));
  await settle(40);
  assert.equal(document.querySelectorAll(".month .mday").length, 6 * workdays.length);
  assert.equal(document.querySelectorAll(".month .mhead").length, workdays.length);
  assert.match(document.querySelector(".month").style.gridTemplateColumns, new RegExp(`repeat\\(${workdays.length}, `));
  click(byText(".seg button", "Day"));
  await settle(40);
  // From the last workday of this week, Next day lands on the first workday of the next.
  click(document.querySelector(`.mini-day[data-day="${workdays.at(-1).toLocaleDateString("sv-SE")}"]`));
  await settle(40);
  click(document.querySelector('[aria-label="Next day"]'));
  await settle(40);
  const next = cal.addDays(workdays[0], 7);
  assert.equal(text(document.querySelector(".cal-title")), next.toLocaleDateString("en-US", { weekday: "long", month: "long", day: "numeric", year: "numeric" }));
  store.setPrefs({ calendarWeekdays: false });
  click(byText(".calhead .btn", "Today"));
  click(byText(".seg button", "Week"));
  await settle(40);
  assert.equal(document.querySelectorAll(".wk-head .wd").length, 7, "all seven days again");
});

await test("the mini month picks a day", async () => {
  const target = cal.addDays(week, 9);
  const button = [...document.querySelectorAll(".mini-day")].find((b) => b.dataset.day === target.toLocaleDateString("sv-SE"));
  click(button);
  await settle(40);
  assert.match(calls.filter((c) => c.path === "/api/calendar/agenda").at(-1).query, new RegExp(`start=${cal.addDays(cal.startOfWeek(target), -1).getTime()}&`));
  click(byText(".calhead .btn", "Today"));
  await settle(40);
});

await test("a new event is made in the right panel", async () => {
  click(byText(".calhead .btn", "New event"));
  await settle();
  const form = document.querySelector(".cal-form");
  assert.equal(text(form.querySelector("h2")), "New event");
  const set = (name, value) => { const input = form.querySelector(`[name=${name}]`); input.value = value; input.dispatchEvent(new window.Event("input")); };
  const day = cal.addDays(week, 5);
  set("title", "Q3 summary");
  set("date", day.toLocaleDateString("sv-SE"));
  set("start", "15:00");
  set("end", "16:30");
  set("location", "Room 3");
  set("people", "Lena Berg <lena@nordvik.example>, \"Haddad, Omar\" <omar@nordvik.example>, priya@nordvik.example");
  const repeat = form.querySelector("[name=rrule]");
  repeat.value = "FREQ=WEEKLY";
  repeat.dispatchEvent(new window.Event("change"));
  form.dispatchEvent(new window.Event("submit", { cancelable: true }));
  await settle(60);
  const sent = calls.filter((c) => c.method === "POST" && c.path === "/api/calendar/events").at(-1).body;
  assert.equal(sent.title, "Q3 summary");
  assert.equal(sent.startAt, at(5, 15));
  assert.equal(sent.endAt, at(5, 16, 30));
  assert.equal(sent.rrule, "FREQ=WEEKLY");
  assert.equal(sent.allDay, false);
  assert.deepEqual(sent.attendees, ["Lena Berg <lena@nordvik.example>", "\"Haddad, Omar\" <omar@nordvik.example>", "priya@nordvik.example"],
    JSON.stringify(sent.attendees));
  assert.equal(sent.sourceId, "work", "the first calendar that can be changed");
  assert.equal(text(document.querySelector(".toast")), "Event added.");
  assert.equal(text(document.querySelector(".calside .evd h2")), "Q3 summary");
});

await test("a live update waits while an event is being written", async () => {
  click(byText(".calhead .btn", "New event"));
  await settle();
  const before = calls.filter((c) => c.path === "/api/calendar/agenda").length;
  const title = document.querySelector(".cal-form [name=title]");
  sources[0].emit("calendar", {});
  await settle(400);
  assert.equal(calls.filter((c) => c.path === "/api/calendar/agenda").length, before);
  assert.equal(document.querySelector(".cal-form [name=title]"), title, "the form was not drawn again");
  click(byText(".cal-form .btn", "Cancel"));
  await settle(40);
  assert.equal(calls.filter((c) => c.path === "/api/calendar/agenda").length, before + 1, "it catches up after");
});

await test("an all-day event is sent as dates", async () => {
  click(byText(".calhead .btn", "New event"));
  await settle();
  const form = document.querySelector(".cal-form");
  form.querySelector("[name=title]").value = "Offsite 2";
  form.querySelector("[name=title]").dispatchEvent(new window.Event("input"));
  click(form.querySelector('[aria-label="All day"]'));
  await settle();
  const day = cal.addDays(week, 2).toLocaleDateString("sv-SE");
  const last = cal.addDays(week, 3).toLocaleDateString("sv-SE");
  const f = document.querySelector(".cal-form");
  f.querySelector("[name=date]").value = day;
  f.querySelector("[name=date]").dispatchEvent(new window.Event("input"));
  f.querySelector("[name=endDate]").value = last;
  f.querySelector("[name=endDate]").dispatchEvent(new window.Event("input"));
  assert.equal(f.querySelector("[name=start]"), null, "no times for a whole day");
  f.dispatchEvent(new window.Event("submit", { cancelable: true }));
  await settle(60);
  const sent = calls.filter((c) => c.method === "POST" && c.path === "/api/calendar/events").at(-1).body;
  assert.equal(sent.allDay, true);
  assert.equal(sent.startAt, utcDate(2));
  assert.equal(sent.endAt, utcDate(3) + DAY);
});

await test("editing a repeating event asks: this event or all events", async () => {
  reset();
  sources[0].emit("calendar", { count: 1 });
  await settle(400);
  click(document.querySelector('.wk-body [data-key^="s1:"]'));
  await settle();
  assert.match(text(document.querySelector(".calside .evd")), /Every day/);
  click(byText(".calside .btn", "Edit"));
  await settle();
  const form = document.querySelector(".cal-form");
  assert.equal(form.querySelector("[name=rrule]").value, "FREQ=DAILY");
  form.querySelector("[name=title]").value = "Standup (short)";
  form.querySelector("[name=title]").dispatchEvent(new window.Event("input"));
  form.dispatchEvent(new window.Event("submit", { cancelable: true }));
  await settle();
  assert.match(text(document.querySelector(".cal-ask")), /"Standup" repeats\. Change this event or all events\?/);
  click(byText(".cal-ask .btn", "This event"));
  await settle(60);
  const sent = calls.filter((c) => c.method === "PATCH" && c.path === "/api/calendar/events/s1").at(-1).body;
  assert.equal(sent.scope, "occurrence");
  assert.equal(sent.occurrenceAt, at(2, 9));
  assert.equal(sent.title, "Standup (short)");
  assert.equal(sent.attendees, undefined, "people unchanged are not sent");
});

await test("deleting: one event at once, a repeating one asks which", async () => {
  click(document.querySelector('.wk-body [data-key^="s1:"]'));
  await settle();
  click(byText(".calside .btn", "Delete"));
  await settle();
  assert.match(text(document.querySelector(".cal-ask")), /Delete "Standup"\? It repeats\./);
  click(byText(".cal-ask .btn", "This event"));
  await settle(60);
  const del = calls.filter((c) => c.method === "DELETE" && c.path === "/api/calendar/events/s1").at(-1);
  assert.equal(del.query, `?scope=occurrence&occurrenceAt=${at(2, 9)}`);
  click(document.querySelector('.wk-body [data-key^="e1:"]'));
  await settle();
  click(byText(".calside .btn", "Delete"));
  await settle();
  assert.match(text(document.querySelector(".cal-ask")), /The people invited are told by your calendar server\./);
  click(byText(".cal-ask .btn", "Delete"));
  await settle(60);
  assert.equal(calls.filter((c) => c.method === "DELETE" && c.path === "/api/calendar/events/e1").at(-1).query, "?scope=series");
  assert.equal(text(document.querySelector(".toast")), "Deleted.");
  assert.equal(document.querySelector('.wk-body [data-key^="e1:"]'), null);
});

await test("dragging an event to another day and time moves it", async () => {
  reset();
  sources[0].emit("calendar", {});
  await settle(400);
  const node = document.querySelector('.wk-body [data-key^="e1:"]');
  assert.equal(node.getAttribute("draggable"), "true");
  node.dispatchEvent(new window.Event("dragstart", { bubbles: true }));
  const target = document.querySelectorAll(".wk-body .day")[2];
  target.dispatchEvent(new window.MouseEvent("drop", { bubbles: true, cancelable: true, clientY: 14.25 * 48 }));
  await settle(60);
  const sent = calls.filter((c) => c.method === "PATCH" && c.path === "/api/calendar/events/e1").at(-1).body;
  assert.equal(sent.startAt, at(2, 14, 15));
  assert.equal(sent.endAt, at(2, 15, 15));
  assert.equal(sent.scope, "series");
});

await test("a meeting note is made, opened, and the second click opens the same note", async () => {
  noteAnswer = () => ({ path: "Meetings/2026-11-24 Supplier call.md", created: true });
  click(document.querySelector('.wk-body [data-key^="e1:"]'));
  await settle();
  click(byText(".calside .btn", "Meeting note"));
  await settle(60);
  assert.equal(window.location.hash, "#/vault/Meetings/2026-11-24%20Supplier%20call.md");
  assert.equal(text(document.querySelector(".toast")), "Meeting note made.");
  await goTo("#/calendar");
  await settle(40);
  events = events.map((e) => (e.id === "e1" ? { ...e, note: "Meetings/2026-11-24 Supplier call.md" } : e));
  sources[0].emit("calendar", {});
  await settle(400);
  click(document.querySelector('.wk-body [data-key^="e1:"]'));
  await settle();
  assert.match(text(document.querySelector(".calside .evd")), /2026-11-24 Supplier call/);
  const before = calls.filter((c) => c.path === "/api/calendar/events/e1/note").length;
  click(byText(".calside .btn", "Open note"));
  await settle(40);
  assert.equal(calls.filter((c) => c.path === "/api/calendar/events/e1/note").length, before, "no second note");
  assert.equal(window.location.hash, "#/vault/Meetings/2026-11-24%20Supplier%20call.md");
});

await test("a link to one event opens it", async () => {
  await goTo("#/calendar/event/e2");
  await settle(60);
  assert.equal(text(document.querySelector(".calside .evd h2")), "Logistics review");
});

await test("with no calendars the page says how to add one", async () => {
  calendars = [];
  events = [];
  await goTo("#/chat");
  await goTo("#/calendar");
  await settle(40);
  assert.match(text(document.querySelector(".cal-empty")), /No calendars yet\./);
  assert.equal(document.querySelector(".cal-add").getAttribute("href"), "#/settings/calendar");
  assert.ok(byText(".calhead .btn", "New event"), "an event can still be made here");
  reset();
});

await test("the week starts on the locale's first day, Monday when unknown", () => {
  const supported = typeof Intl.Locale.prototype.getWeekInfo === "function" || "weekInfo" in Intl.Locale.prototype;
  assert.equal(cal.weekStartFor("de-DE"), 1);
  if (supported) assert.equal(cal.weekStartFor("en-US"), 0);
  const saved = Object.getOwnPropertyDescriptor(Intl.Locale.prototype, "getWeekInfo");
  const savedInfo = Object.getOwnPropertyDescriptor(Intl.Locale.prototype, "weekInfo");
  Object.defineProperty(Intl.Locale.prototype, "getWeekInfo", { value: undefined, configurable: true, writable: true });
  Object.defineProperty(Intl.Locale.prototype, "weekInfo", { get: () => undefined, configurable: true });
  try {
    assert.equal(cal.weekStartFor("en-US"), 1);
    assert.deepEqual([...cal.weekendFor("en-US")].sort(), [0, 6]);
  } finally {
    if (saved) Object.defineProperty(Intl.Locale.prototype, "getWeekInfo", saved);
    else delete Intl.Locale.prototype.getWeekInfo;
    if (savedInfo) Object.defineProperty(Intl.Locale.prototype, "weekInfo", savedInfo);
    else delete Intl.Locale.prototype.weekInfo;
  }
  assert.equal(cal.startOfWeek(new Date(2026, 10, 27), 1).getDate(), 23);
  assert.equal(cal.startOfWeek(new Date(2026, 10, 27), 0).getDate(), 22);
});

await test("overlap layout and the people line", () => {
  const placed = cal.layoutDay([{ s: 0, e: 10 }, { s: 5, e: 15 }, { s: 12, e: 20 }, { s: 30, e: 40 }]);
  assert.deepEqual(placed.map((p) => [p.col, p.n]), [[0, 2], [1, 2], [0, 2], [0, 1]]);
  assert.deepEqual(cal.parsePeople("Lena Berg <lena@nordvik.example>; omar@nordvik.example, nonsense"),
    ["Lena Berg <lena@nordvik.example>", "omar@nordvik.example"]);
});

await test("an Outlook event: repeats stay in Outlook, and the delete note says who is told", async () => {
  calendars = [...calendars, { id: "out", name: "morgan.lee@contoso.example", kind: "outlook", enabled: true, readOnly: false, host: "", lastError: null }];
  const people = [{ name: "Priya Raman", address: "priya.raman@contoso.example", kind: "required", response: "accepted" }];
  events = [...events,
    entry("o1", "Team standup", at(3, 9), 15 * 60_000, { sourceId: "out", calendar: "morgan.lee@contoso.example", kind: "outlook", repeats: true,
      occurrenceAt: at(3, 9), mine: false, organizer: people[0], attendees: people }),
    entry("o2", "Design review", at(3, 13), HOUR, { sourceId: "out", calendar: "morgan.lee@contoso.example", kind: "outlook", attendees: people })];
  sources[0].emit("calendar", { count: 1 });
  await settle(400);
  click(document.querySelector('.wk-body [data-key^="o2:"]'));
  await settle();
  click(byText(".calside .btn", "Delete"));
  await settle();
  assert.match(text(document.querySelector(".cal-ask")), /Outlook tells the people invited\./);
  click(byText(".cal-ask .btn", "Cancel"));
  await settle();
  click(document.querySelector('.wk-body [data-key^="o1:"]'));
  await settle();
  click(byText(".calside .btn", "Delete"));
  await settle();
  assert.match(text(document.querySelector(".cal-ask")), /Nobody is told; it only leaves your calendar\./);
  click(byText(".cal-ask .btn", "Cancel"));
  await settle();
  click(document.querySelector('.wk-body [data-key^="o2:"]'));
  await settle();
  click(byText(".calside .btn", "Edit"));
  await settle();
  const form = document.querySelector(".cal-form");
  assert.equal(form.querySelector("[name=rrule]"), null, "Outlook keeps the repeat rules");
  assert.equal(form.querySelector(".cal-outlook-repeat"), null, "a single event says nothing about repeats");
  click(byText(".cal-form .btn", "Cancel"));
  await settle();
  reset();
  sources[0].emit("calendar", { count: 1 });
  await settle(400);
});

done();
