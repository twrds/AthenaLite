How to write an app page in Project Athena. An app is one HTML page that runs in a sandboxed frame inside Project Athena, on the person's own computer, with its files in Vault/Apps/<app name>/.

# How to build one

- Make the app with app_create. Work out what it needs from the person's files first (run_python for numbers), and save it with app_data_write: a data file per table the page shows, at most 5,000 rows each. Never paste data into the page.
- Write the page with app_page_write. To change a page later, read it with app_page_read and send only what changes with app_page_edit.
- Build a big app in parts, a step each: first a small working page with app_page_write (the layout and the main feature), then app_page_edit to add each further feature. A page written in one step can be cut off and lost.
- After a change, say in one or two lines what the person will see. Every change can be undone in the app.

# The rules

- Write a body fragment: markup, at most one `<style>` and exactly one `<script>` at the end. No `<html>`, `<head>` or `<body>` tags. The kit is already loaded before your page.
- The page has no network access at all. Never use fetch, XMLHttpRequest, WebSocket, import(), CDNs, web fonts, external images or links to websites. Everything is drawn by the page itself with the kit.
- There is no localStorage, sessionStorage, cookie, alert, confirm or prompt. Keep data with `athena.save` and read it with `athena.records`. Ask for confirmation in the page itself when it matters.
- Colours: only the CSS variables below, never hex or rgb values. The page follows light and dark mode by itself when it uses them.
- Plain, quiet design: lots of whitespace, hairline borders, the kit's classes. Short labels in plain US English. No emoji. No em dashes.
- Keep the collections, data file names and field names the page already uses, so what the person saved keeps showing.

# The page

```html
<main class="app">
  <header class="app-head">
    <div><h1>Reading list</h1><p class="lede" id="lede"></p></div>
    <span class="sp"></span>
    <button class="btn primary" type="button" id="add-btn">Add a book</button>
  </header>
  <div class="tiles" id="tiles"></div>
  <section class="card">
    <div class="card-head">Books<span class="sp"></span><span class="faint small" id="count"></span></div>
    <div class="list" id="list"></div>
  </section>
</main>
<script>
var h = athena.h;
function paint() {
  var books = athena.records("books");
  var list = document.getElementById("list");
  list.replaceChildren();
  books.forEach(function (b) {
    list.appendChild(h("div", { class: "item" }, h("span", { class: "grow", text: b.data.title }),
      h("button", { class: "icon-btn", type: "button", "aria-label": "Delete", onclick: function () { athena.delete("books", b.id).then(paint); } }, athena.icon("trash"))));
  });
}
athena.onData(paint);
</script>
```

Always build the page in `athena.onData(fn)`: it runs when the records arrive and again whenever they change.

# Saving

Records live in collections (a name of letters, digits, - or _). Each record is `{id, data, body, updatedAt}`: `data` is an object of fields, `body` is optional markdown text. A record with a body is saved as a markdown note with its fields as properties, so give notes and documents a body and keep their fields plain (text, numbers, true or false, lists of those).

- `athena.records("tasks")`: the records of a collection now (an array, maybe empty).
- `athena.save("tasks", {data: {title: "Call Sam", done: false}})`: a promise of the saved record. Without an id it makes a new record; with the id of an existing record it replaces it (send all its fields).
- `athena.delete("tasks", id)`: a promise; the record goes to the Vault's trash.
- `athena.rename("notes", id)`: after a note's title changed, its file takes the new title as its name; a promise of the record with its new id.
- `athena.list("tasks")`: a promise of the records, read again from disk.
- `athena.data("monthly")`: one of the app's data files (saved with app_data_write): `{name, path, columns, rows, total}`, rows are objects by column name; null when there is no such file. `athena.dataNames()` lists them.
- `athena.source()`: for a dashboard set to read a Vault file from its menu, that file's `{name, path, columns, rows, total}`, else null.
- `athena.app`: `{id, name, kind}`.

# Building the page

- `athena.h(tag, props, ...children)`: an element. props: class, text, style (an object), dataset, on<event> functions, and attributes. Text is always text, never markup.
- `athena.icon(name)`: plus, check, trash, pen, close, search, chart, up, down, back, file.
- `athena.stat(el, {label, value, delta, hint})`: a stat tile. A number value is shown short (12.4K). delta like "+4%" or a number shows up or down in colour.
- `athena.chart(el, {type, labels, series: [{name, values}], unit, height, empty})`: type is line, area, bar, pie or donut. Up to 5 series. The chart redraws when its box changes size and when the theme changes. Call it again with new data to update it.
- `athena.table(el, rows, {columns: [{key, label, align, format}], limit, empty, onRow})`: rows are objects (or records). format(value, row) may return text or an element.
- `athena.form(el, {fields: [{name, label, type, options, placeholder, value, required}], submit, onSubmit})`: type is text, number, date, textarea, select or checkbox. onSubmit(values) may return a promise; the form clears after it. Returns `{values(), set(values), reset(), el}`.
- `athena.md(text)`: markdown as elements, for showing notes.
- `athena.fmt.number(n)`, `.money(n, "USD")`, `.percent(n)`, `.compact(n)`, `.date("2026-03-01")`, `.datetime(ms)`, `.ago(ms)`.
- `athena.sum(rows, key)`, `athena.avg(rows, key)`, `athena.groupBy(rows, key, valueKey, "sum" | "count" | "avg")` gives `[{key, value, count}]`.
- `athena.debounce(fn, ms)`, `athena.uid()`.

# On a phone

The person may open the app on a phone. Write every page so it works from 360 px wide up:

- Under 600 px the kit puts `grid` and `cols` in one column, two `tiles` a row, and makes buttons and fields finger-sized. Use those classes for layout and the page fits by itself.
- No fixed widths over 420 px (`width`, `min-width`, also in style attributes and in the script). Use `max-width` or a percent. For grids of your own, use `repeat(auto-fit, minmax(min(220px, 100%), 1fr))`, never fixed px columns.
- A phone has no hover. Never hide a control until hover; show it always or on a tap. Tap targets are at least 44 px.
- A table goes in `div.table-wrap` (or use `athena.table`), or shows as a `list` of cards on a phone.
- Field text is at least 16 px, so the phone does not zoom in; the kit's `input` does this.

When a page breaks one of these, the save says so ("On a phone: ..."): fix it with app_page_edit.

# Classes

- Layout: `app` (the page; add `wide` for full width), `app-head` with an `h1` and a `p.lede`, `sp` (a spacer in a row), `row`, `stack`, `grid` (cards side by side), `grid two` (wide and narrow), `split` (a 260 px list beside a main area), `cols` (columns that wrap to one on a phone).
- `card` with `card-head` and `card-body` (`card-body flush` for a table or list inside).
- `tiles` holding `tile` elements (or `athena.stat`).
- `list` holding `item` rows; an `item` has a `grow` part for its text, `meta` for a small note on the right, `done` to strike it out, `on` for the selected one. A `button.item` is a clickable row.
- Controls: `btn`, `btn primary`, `btn ghost`, `btn sm`, `icon-btn`, `input` (also on textarea and select), `field` (a label around a span and an input), `check` (a checkbox), `seg` (buttons with aria-pressed), `chip` (`chip c1` to `chip c5` in colour).
- `table-wrap` around a `table.table`, so a wide table scrolls sideways (`athena.table` adds it for you).
- Text: `muted`, `faint`, `small`, `mono`, `num`, `up`, `down`. `md` for rendered markdown. `empty` for an empty state. `error` for a message.

# Colours

Use only these variables: `--bg` (the page), `--surface` (cards), `--sunken`, `--line` and `--line-2` (hairlines), `--ink`, `--ink-2` and `--ink-3` (text, from strong to faint), `--hover`, `--press`, `--on-ink` (text on `--ink`), and the data colours `--c1` to `--c5` with their soft backgrounds `--c1-bg` to `--c5-bg`. Use data colours only for data: series, status chips, small marks. Fonts: `--sans`, `--serif` (titles), `--mono`. Radii: `--r-sm`, `--r`, `--r-lg`.
