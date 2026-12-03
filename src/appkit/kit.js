/* The app kit: the `athena` object an app page talks to.
 *
 * The page runs in a sandboxed frame with no network and no origin. Its
 * records arrive from Project Athena by message, and it saves the same way.
 * There is no fetch, no storage and no cookie: athena.save is how an app
 * keeps anything, as files in Vault/Apps/<app name>/.
 *
 * Data
 *   athena.onData(fn)                 fn({records, data, source, app}) when data arrives, and again when it changes
 *   athena.records(collection)        the records of a collection: [{id, data, body, updatedAt}]
 *   athena.data(name)                 one of the app's data files (_data/<name>.json or .csv): {name, columns, rows, total} or null
 *   athena.dataNames()                the names of the app's data files
 *   athena.source()                   a dashboard's data file: {name, columns, rows, total} or null
 *   athena.save(collection, {id, data, body})   a promise of the saved record (no id: a new one)
 *   athena.delete(collection, id)     a promise; the record goes to the Vault's trash
 *   athena.rename(collection, id)     a promise of the record, its file now named after its title
 *   athena.list(collection)           a promise of the records, read again
 *   athena.app                        {id, name, kind}
 *
 * Building the page
 *   athena.h(tag, props, ...children) an element (text is always text, never markup)
 *   athena.icon(name)                 an icon: plus, check, trash, pen, close, search, chart, up, down
 *   athena.stat(el, {label, value, delta, hint})   a stat tile; delta "+4%" or a number shows up or down
 *   athena.chart(el, {type, labels, series: [{name, values}], unit, height})
 *                                     type: line, area, bar, pie or donut; drawn as SVG, follows the theme
 *   athena.table(el, rows, {columns: [{key, label, align, format}], empty, limit})
 *   athena.form(el, {fields: [{name, label, type, options, placeholder, value, required, grow}], submit, onSubmit})
 *                                     type: text, number, date, textarea, select, checkbox; returns {values, set, reset}
 *   athena.md(text)                   markdown as elements (headings, lists, tasks, quotes, code, tables)
 *   athena.fmt.number(n) .money(n, "USD") .percent(n) .compact(n) .date(iso) .datetime(ms) .ago(ms)
 *   athena.sum(rows, key) .avg(rows, key) .groupBy(rows, key, valueKey, "sum" | "count" | "avg")
 *   athena.debounce(fn, ms), athena.uid()
 *   athena.theme                      "light" or "dark"; athena.onTheme(fn)
 */
(function () {
  "use strict";
  var SVG = "http://www.w3.org/2000/svg";
  var parentWindow = window.parent;
  var records = {};
  var dataFiles = {};
  var source = null;
  var hasData = false;
  var dataListeners = [];
  var themeListeners = [];
  var waiting = {};
  var seq = 0;
  var started = false;

  function post(message) {
    if (parentWindow && parentWindow !== window) parentWindow.postMessage(message, "*");
  }

  function offline() { throw new Error("Apps have no network access. Save with athena.save."); }

  // Nothing reaches out: the policy forbids it, and these say so plainly.
  ["fetch", "XMLHttpRequest", "WebSocket", "EventSource", "RTCPeerConnection", "webkitRTCPeerConnection", "Worker", "SharedWorker"].forEach(function (name) {
    try { Object.defineProperty(window, name, { value: offline, writable: false, configurable: false }); } catch (e) { /* already fixed */ }
  });
  try { window.open = offline; } catch (e) { /* read only */ }
  try { if (navigator.sendBeacon) navigator.sendBeacon = function () { return false; }; } catch (e) { /* read only */ }

  /* Browser storage does not exist in a sandboxed frame. A page that uses
   * it anyway gets this, which forgets everything on reload. */
  var memoryItems = {};
  var memory = {
    getItem: function (k) { return Object.prototype.hasOwnProperty.call(memoryItems, k) ? memoryItems[k] : null; },
    setItem: function (k, v) { memoryItems[String(k)] = String(v); },
    removeItem: function (k) { delete memoryItems[k]; },
    clear: function () { memoryItems = {}; },
    key: function (i) { return Object.keys(memoryItems)[i] || null; },
    get length() { return Object.keys(memoryItems).length; },
  };

  function fail(error, where) {
    var message = error && error.message ? String(error.message) : String(error || "error");
    try { console.error(error); } catch (e) { /* no console */ }
    post({ type: "athena:error", message: (where ? where + ": " : "") + message.slice(0, 500) });
  }

  /* Forms. The frame may not submit forms (its sandbox has no allow-forms,
   * and its policy says form-action 'none'), so a browser never fires
   * "submit". The kit fires it instead, for a submit button and for Enter in
   * a field, after the form's own checks. The event only runs the page's
   * handler; nothing is sent anywhere. */
  function submitForm(form, submitter) {
    if (!form.noValidate && !(submitter && submitter.formNoValidate) && typeof form.checkValidity === "function" && !form.checkValidity()) {
      if (typeof form.reportValidity === "function") form.reportValidity();
      return;
    }
    var event;
    try { event = new SubmitEvent("submit", { bubbles: true, cancelable: true, submitter: submitter || null }); }
    catch (e) { event = new Event("submit", { bubbles: true, cancelable: true }); }
    form.dispatchEvent(event);
  }
  document.addEventListener("click", function (event) {
    var button = event.target && event.target.closest ? event.target.closest("button, input[type=submit], input[type=image]") : null;
    if (!button || !button.form || button.disabled) return;
    var type = (button.getAttribute("type") || "submit").toLowerCase();
    if (type !== "submit" && type !== "image") return;
    event.preventDefault();
    submitForm(button.form, button);
  });
  document.addEventListener("keydown", function (event) {
    var field = event.target;
    if (event.key !== "Enter" || event.isComposing || event.defaultPrevented || !field || !field.form) return;
    if (field.tagName !== "INPUT" || /^(button|submit|checkbox|radio|file|image|reset)$/i.test(field.type)) return;
    event.preventDefault();
    var submitter = field.form.querySelector("button:not([type]), button[type=submit], input[type=submit]");
    if (submitter && submitter.disabled) return;
    submitForm(field.form, submitter);
  });
  try {
    HTMLFormElement.prototype.requestSubmit = function (submitter) { submitForm(this, submitter); };
    HTMLFormElement.prototype.submit = function () { submitForm(this, null); };
  } catch (e) { /* read only */ }

  window.addEventListener("error", function (event) {
    // Browsers report a harmless resize note as an error; it is not the page's.
    if (/ResizeObserver loop/.test(String(event.message || ""))) return;
    fail(event.error || event.message, "page");
  });
  window.addEventListener("unhandledrejection", function (event) { fail(event.reason, "page"); });

  function request(type, body) {
    return new Promise(function (resolve, reject) {
      seq += 1;
      var id = "r" + seq;
      var timer = setTimeout(function () { delete waiting[id]; reject(new Error("Project Athena did not answer.")); }, 30000);
      waiting[id] = { resolve: resolve, reject: reject, timer: timer };
      var message = { type: type, id: id };
      for (var key in body) if (Object.prototype.hasOwnProperty.call(body, key)) message[key] = body[key];
      post(message);
    });
  }

  function copy(value) { return value == null ? value : JSON.parse(JSON.stringify(value)); }

  function notifyData() {
    var payload = { records: copy(records), data: copy(dataFiles), source: copy(source), app: athena.app };
    dataListeners.forEach(function (fn) { try { fn(payload); } catch (error) { fail(error, "onData"); } });
  }

  function applyTheme(theme) {
    athena.theme = theme === "dark" ? "dark" : "light";
    document.documentElement.setAttribute("data-theme", athena.theme);
    themeListeners.forEach(function (fn) { try { fn(athena.theme); } catch (error) { fail(error, "onTheme"); } });
    redrawCharts();
  }

  window.addEventListener("message", function (event) {
    if (event.source !== parentWindow) return;
    var m = event.data;
    if (!m || typeof m !== "object" || typeof m.type !== "string") return;
    if (m.type === "athena:data") {
      records = m.records && typeof m.records === "object" ? m.records : {};
      dataFiles = m.data && typeof m.data === "object" ? m.data : {};
      source = m.source || null;
      if (m.app) athena.app = m.app;
      hasData = true;
      notifyData();
    } else if (m.type === "athena:theme") {
      applyTheme(m.theme);
    } else if (m.type === "athena:reply") {
      var wait = waiting[m.id];
      if (!wait) return;
      delete waiting[m.id];
      clearTimeout(wait.timer);
      if (m.ok) wait.resolve(m.result);
      else wait.reject(new Error(m.error || "That did not work."));
    }
  });

  function checkCollection(name) {
    if (typeof name !== "string" || !/^[A-Za-z0-9][A-Za-z0-9_-]{0,39}$/.test(name)) {
      throw new Error("A collection name is 1 to 40 letters, digits, - or _.");
    }
    return name;
  }

  /* ---------- Building elements ---------- */

  function append(node, children) {
    children.forEach(function (child) {
      if (Array.isArray(child)) { append(node, child); return; }
      if (child === null || child === undefined || child === false || child === true) return;
      node.appendChild(child instanceof Node ? child : document.createTextNode(String(child)));
    });
    return node;
  }

  function h(tag, props) {
    var node = document.createElement(tag);
    if (props) {
      Object.keys(props).forEach(function (key) {
        var value = props[key];
        if (value === null || value === undefined || value === false) return;
        if (key === "class" || key === "className") node.className = value;
        else if (key === "text") node.textContent = String(value);
        else if (key === "style" && typeof value === "object") Object.assign(node.style, value);
        else if (key === "dataset") Object.assign(node.dataset, value);
        else if (key.slice(0, 2) === "on" && typeof value === "function") node.addEventListener(key.slice(2).toLowerCase(), value);
        else if (key === "value" && "value" in node) node.value = value;
        else if (key === "checked" && "checked" in node) node.checked = Boolean(value);
        else if (value === true) node.setAttribute(key, "");
        else node.setAttribute(key, String(value));
      });
    }
    return append(node, Array.prototype.slice.call(arguments, 2));
  }

  function s(tag, attrs, text) {
    var node = document.createElementNS(SVG, tag);
    Object.keys(attrs || {}).forEach(function (k) { if (attrs[k] !== null && attrs[k] !== undefined) node.setAttribute(k, String(attrs[k])); });
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }

  var ICONS = {
    plus: "M12 5v14M5 12h14",
    check: "m5 12.5 4.5 4.5L19 7",
    trash: "M4 7h16M9 7V4h6v3M6 7l1 13h10l1-13",
    pen: "M4 20h4L19 9l-4-4L4 16zM13.5 6.5l4 4",
    close: "M6 6l12 12M18 6 6 18",
    search: "M11 4.5a6.5 6.5 0 1 0 0 13 6.5 6.5 0 0 0 0-13zM16 16l4 4",
    chart: "M4 20V4M4 20h16M8 16v-4M12 16V8M16 16v-6",
    up: "M12 19V5M6 11l6-6 6 6",
    down: "m6 9 6 6 6-6",
    back: "m15 6-6 6 6 6",
    file: "M7 3h7l5 5v13H7zM14 3v5h5",
  };

  function icon(name, size) {
    var svg = s("svg", { class: "i", viewBox: "0 0 24 24", width: size || 16, height: size || 16, "aria-hidden": "true" });
    svg.appendChild(s("path", { d: ICONS[name] || "" }));
    return svg;
  }

  function target(el) {
    var node = typeof el === "string" ? document.querySelector(el) : el;
    if (!node) throw new Error("No element " + el);
    return node;
  }

  /* ---------- Numbers ---------- */

  var plainFmt = new Intl.NumberFormat("en-US", { maximumFractionDigits: 2 });
  var compactFmt = new Intl.NumberFormat("en-US", { notation: "compact", maximumFractionDigits: 1 });
  var fmt = {
    number: function (n, digits) {
      var v = Number(n);
      if (!isFinite(v)) return "-";
      return digits == null ? plainFmt.format(v) : new Intl.NumberFormat("en-US", { minimumFractionDigits: digits, maximumFractionDigits: digits }).format(v);
    },
    compact: function (n) { var v = Number(n); return isFinite(v) ? (Math.abs(v) >= 10000 ? compactFmt.format(v) : plainFmt.format(v)) : "-"; },
    money: function (n, currency) {
      var v = Number(n);
      if (!isFinite(v)) return "-";
      try { return new Intl.NumberFormat("en-US", { style: "currency", currency: currency || "USD" }).format(v); } catch (e) { return plainFmt.format(v); }
    },
    percent: function (n) { var v = Number(n); return isFinite(v) ? plainFmt.format(v) + "%" : "-"; },
    date: function (value) {
      if (!value) return "";
      var d = /^\d{4}-\d{2}-\d{2}$/.test(String(value)) ? new Date(value + "T00:00:00") : new Date(value);
      return isNaN(d) ? String(value) : d.toLocaleDateString("en-US", { month: "short", day: "numeric", year: d.getFullYear() === new Date().getFullYear() ? undefined : "numeric" });
    },
    datetime: function (value) {
      var d = new Date(value);
      return isNaN(d) ? "" : d.toLocaleString("en-US", { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" });
    },
    ago: function (ms) {
      var diff = (Date.now() - Number(ms)) / 1000;
      if (!isFinite(diff)) return "";
      if (diff < 60) return "just now";
      if (diff < 3600) return Math.round(diff / 60) + " min ago";
      if (diff < 86400) return Math.round(diff / 3600) + " h ago";
      return fmt.date(Number(ms));
    },
  };

  function num(v) { var n = typeof v === "number" ? v : parseFloat(String(v == null ? "" : v).replace(/,/g, "")); return isFinite(n) ? n : null; }
  function sum(rows, key) { return (rows || []).reduce(function (t, r) { var v = num(r && (r.data ? r.data[key] : r[key])); return t + (v || 0); }, 0); }
  function avg(rows, key) {
    var vals = (rows || []).map(function (r) { return num(r && (r.data ? r.data[key] : r[key])); }).filter(function (v) { return v !== null; });
    return vals.length ? vals.reduce(function (a, b) { return a + b; }, 0) / vals.length : 0;
  }
  function groupBy(rows, key, valueKey, how) {
    var order = [];
    var groups = {};
    (rows || []).forEach(function (r) {
      var row = r && r.data ? r.data : r;
      var k = row && row[key] != null && row[key] !== "" ? String(row[key]) : "(blank)";
      if (!groups[k]) { groups[k] = []; order.push(k); }
      groups[k].push(row);
    });
    return order.map(function (k) {
      var list = groups[k];
      var value = how === "count" || !valueKey ? list.length : how === "avg" ? avg(list, valueKey) : sum(list, valueKey);
      return { key: k, value: value, count: list.length };
    });
  }

  /* ---------- Stat tiles ---------- */

  function stat(el, spec) {
    var node = target(el);
    node.classList.add("tile");
    var delta = spec.delta;
    var dir = "";
    if (typeof delta === "number") { dir = delta > 0 ? "up" : delta < 0 ? "down" : ""; delta = (delta > 0 ? "+" : "") + fmt.number(delta) + "%"; }
    else if (typeof delta === "string") dir = /^\s*\+/.test(delta) ? "up" : /^\s*[-−]/.test(delta) ? "down" : "";
    var value = typeof spec.value === "number" ? (spec.format ? spec.format(spec.value) : fmt.compact(spec.value)) : spec.value;
    while (node.firstChild) node.removeChild(node.firstChild);
    append(node, [
      h("small", { text: spec.label || "" }),
      h("div", { class: "v", text: value == null || value === "" ? "-" : value, title: String(value == null ? "" : value) }),
      delta || spec.hint ? h("div", { class: "d" + (dir ? " " + dir : ""), text: delta || spec.hint }) : null,
    ]);
    return node;
  }

  /* ---------- Charts ---------- */

  var charts = [];

  function niceTicks(min, max, count) {
    count = count || 5;
    if (min === max) { var pad = Math.abs(min) || 1; min -= pad / 2; max += pad / 2; }
    var rough = (max - min) / Math.max(1, count - 1);
    var power = Math.pow(10, Math.floor(Math.log10(rough)));
    var step = [1, 2, 2.5, 5, 10].map(function (m) { return m * power; }).filter(function (v) { return v >= rough; })[0] || 10 * power;
    var start = Math.floor(min / step) * step;
    var end = Math.ceil(max / step) * step;
    var ticks = [];
    for (var v = start; v <= end + step / 2; v += step) ticks.push(Number(v.toPrecision(12)));
    return ticks;
  }

  function tickLabel(v) { return Math.abs(v) >= 1000 ? compactFmt.format(v) : plainFmt.format(Number(v.toPrecision(6))); }

  function shown(v, unit) {
    if (v === null || v === undefined || !isFinite(v)) return "-";
    var t = fmt.compact(v);
    if (!unit) return t;
    return unit === "%" ? t + "%" : /^[$€£¥]$/.test(unit) ? unit + t : t + " " + unit;
  }

  function seriesClass(i) { return "s" + ((i % 5) + 1); }

  function normalise(spec) {
    var type = ["line", "area", "bar", "pie", "donut"].indexOf(spec.type) >= 0 ? spec.type : "line";
    var labels = (spec.labels || []).map(function (l) { return l == null ? "" : String(l); });
    var series = (spec.series || []).slice(0, 5).map(function (ser, i) {
      return { name: ser && ser.name ? String(ser.name) : (i ? "Series " + (i + 1) : ""), values: labels.map(function (_, k) { return num(ser && ser.values ? ser.values[k] : null); }) };
    });
    return { type: type, labels: labels, series: series, unit: spec.unit || "", height: Math.max(140, Math.min(480, Number(spec.height) || 220)) };
  }

  function paintCartesian(svg, spec, W, H, readout) {
    var PAD = { top: 12, right: 16, bottom: 32, left: 48 };
    var plotW = W - PAD.left - PAD.right;
    var plotH = H - PAD.top - PAD.bottom;
    var values = [];
    spec.series.forEach(function (ser) { ser.values.forEach(function (v) { if (v !== null) values.push(v); }); });
    var lo = Math.min.apply(null, values);
    var hi = Math.max.apply(null, values);
    if (spec.type !== "line" || lo <= 0 || lo < (hi - lo) * 0.6) { lo = Math.min(0, lo); hi = Math.max(0, hi); }
    var ticks = niceTicks(lo, hi);
    var y0 = ticks[0], y1 = ticks[ticks.length - 1];
    var y = function (v) { return PAD.top + plotH - ((v - y0) / (y1 - y0 || 1)) * plotH; };
    var n = spec.labels.length;
    var band = plotW / Math.max(1, n);
    var xs = spec.labels.map(function (_, i) { return spec.type === "bar" ? PAD.left + band * (i + 0.5) : PAD.left + (n === 1 ? plotW / 2 : (i / (n - 1)) * plotW); });
    var grid = s("g", { class: "chart-grid" });
    ticks.forEach(function (v) {
      var at = Math.round(y(v)) + 0.5;
      grid.appendChild(s("line", { class: v === 0 ? "zero" : null, x1: PAD.left, x2: W - PAD.right, y1: at, y2: at }));
      grid.appendChild(s("text", { x: PAD.left - 8, y: at, "text-anchor": "end", "dominant-baseline": "middle", class: "chart-tick" }, tickLabel(v)));
    });
    var every = Math.ceil(n / Math.max(2, Math.floor(plotW / 72)));
    spec.labels.forEach(function (label, i) {
      if (i % every !== 0 && i !== n - 1) return;
      var text = label.length > 12 ? label.slice(0, 11) + "..." : label;
      grid.appendChild(s("text", { x: xs[i], y: H - PAD.bottom + 18, "text-anchor": "middle", class: "chart-tick" }, text));
    });
    svg.appendChild(grid);
    var marks = s("g");
    var base = y(Math.max(y0, Math.min(0, y1)));
    if (spec.type === "bar") {
      var m = spec.series.length;
      var thick = Math.max(2, Math.min(28, (band * 0.7 - (m - 1) * 3) / m));
      var group = thick * m + (m - 1) * 3;
      spec.series.forEach(function (ser, si) {
        ser.values.forEach(function (v, i) {
          if (v === null) return;
          var x0 = xs[i] - group / 2 + si * (thick + 3);
          var top = y(v);
          var r = Math.min(3, thick / 2, Math.abs(base - top));
          var dir = top <= base ? 1 : -1;
          var d = "M" + x0 + "," + base + "V" + (top + dir * r) + "Q" + x0 + "," + top + " " + (x0 + r) + "," + top + "H" + (x0 + thick - r) +
            "Q" + (x0 + thick) + "," + top + " " + (x0 + thick) + "," + (top + dir * r) + "V" + base + "Z";
          marks.appendChild(s("path", { d: d, class: "chart-bar " + seriesClass(si), "data-i": i }));
        });
      });
    } else {
      spec.series.forEach(function (ser, si) {
        var pts = ser.values.map(function (v, i) { return v === null ? null : [xs[i], y(v)]; });
        var d = "";
        var pen = false;
        pts.forEach(function (p) { if (!p) { pen = false; return; } d += (pen ? "L" : "M") + p[0].toFixed(1) + "," + p[1].toFixed(1); pen = true; });
        var real = pts.filter(Boolean);
        if (spec.type === "area" && real.length > 1) {
          marks.appendChild(s("path", { d: d + "L" + real[real.length - 1][0].toFixed(1) + "," + base + "L" + real[0][0].toFixed(1) + "," + base + "Z", class: "chart-area " + seriesClass(si) }));
        }
        marks.appendChild(s("path", { d: d, class: "chart-line " + seriesClass(si) }));
        if (pts.length <= 40) real.forEach(function (p) { marks.appendChild(s("circle", { cx: p[0].toFixed(1), cy: p[1].toFixed(1), r: 2.5, class: "chart-point " + seriesClass(si) })); });
      });
    }
    svg.appendChild(marks);
    var guide = s("line", { class: "chart-guide", y1: PAD.top, y2: PAD.top + plotH, x1: 0, x2: 0, visibility: "hidden" });
    var focus = s("g");
    svg.appendChild(guide);
    svg.appendChild(focus);
    function show(i, hovering) {
      while (focus.firstChild) focus.removeChild(focus.firstChild);
      if (spec.type !== "bar") {
        guide.setAttribute("x1", xs[i]); guide.setAttribute("x2", xs[i]);
        guide.setAttribute("visibility", hovering ? "visible" : "hidden");
        if (hovering) spec.series.forEach(function (ser, si) { if (ser.values[i] !== null) focus.appendChild(s("circle", { cx: xs[i], cy: y(ser.values[i]), r: 4.5, class: "chart-ring " + seriesClass(si) })); });
      }
      Array.prototype.forEach.call(svg.querySelectorAll(".chart-bar"), function (bar) { bar.classList.toggle("dim", Boolean(hovering) && Number(bar.getAttribute("data-i")) !== i); });
      while (readout.firstChild) readout.removeChild(readout.firstChild);
      append(readout, [h("span", { class: "faint", text: spec.labels[i] || "" })].concat(spec.series.map(function (ser, si) {
        return h("span", { class: "legend-item" }, spec.series.length > 1 ? h("i", { class: "key " + seriesClass(si) }) : null, h("b", { text: shown(ser.values[i], spec.unit) }),
          spec.series.length > 1 ? h("span", { class: "faint", text: ser.name }) : null);
      })));
    }
    var last = n - 1;
    while (last > 0 && spec.series.every(function (ser) { return ser.values[last] === null; })) last -= 1;
    show(Math.max(0, last), false);
    svg.addEventListener("pointermove", function (event) {
      var box = svg.getBoundingClientRect();
      var vx = ((event.clientX - box.left) / (box.width || W)) * W;
      var best = 0;
      xs.forEach(function (at, k) { if (Math.abs(at - vx) < Math.abs(xs[best] - vx)) best = k; });
      show(best, true);
    });
    svg.addEventListener("pointerleave", function () { show(Math.max(0, last), false); });
  }

  function arc(cx, cy, r0, r1, a0, a1) {
    var p = function (r, a) { return [(cx + r * Math.sin(a)).toFixed(2), (cy - r * Math.cos(a)).toFixed(2)]; };
    var large = a1 - a0 > Math.PI ? 1 : 0;
    var o0 = p(r1, a0), o1 = p(r1, a1), i1 = p(r0, a1), i0 = p(r0, a0);
    if (r0 <= 0) return "M" + cx + "," + cy + "L" + o0 + "A" + r1 + "," + r1 + " 0 " + large + " 1 " + o1 + "Z";
    return "M" + o0 + "A" + r1 + "," + r1 + " 0 " + large + " 1 " + o1 + "L" + i1 + "A" + r0 + "," + r0 + " 0 " + large + " 0 " + i0 + "Z";
  }

  function paintPie(svg, spec, W, H, readout, legend) {
    var entries = spec.labels.map(function (label, i) { return { label: label, value: spec.series[0] ? spec.series[0].values[i] : null }; })
      .filter(function (e) { return e.value !== null && e.value > 0; });
    if (entries.length > 5) {
      var sorted = entries.slice().sort(function (a, b) { return b.value - a.value; });
      var rest = sorted.slice(4).reduce(function (t, e) { return t + e.value; }, 0);
      entries = sorted.slice(0, 4).concat([{ label: "Other", value: rest, other: true }]);
    }
    var total = entries.reduce(function (t, e) { return t + e.value; }, 0);
    var cx = W / 2, cy = H / 2, r1 = H / 2 - 8, r0 = spec.type === "donut" ? r1 * 0.62 : 0;
    var angle = 0;
    var paths = entries.map(function (e, k) {
      var a1 = angle + (e.value / total) * Math.PI * 2;
      var path = s("path", { d: arc(cx, cy, r0, r1, angle, Math.min(a1, angle + Math.PI * 2 - 0.0001)), class: "chart-slice " + (e.other ? "s0" : seriesClass(k)) });
      path.addEventListener("pointerenter", function () { show(k, true); });
      path.addEventListener("pointerleave", function () { show(0, false); });
      angle = a1;
      svg.appendChild(path);
      return path;
    });
    var pct = function (v) { return plainFmt.format(Math.round((v / total) * 1000) / 10) + "%"; };
    if (r0 > 0) {
      svg.appendChild(s("text", { x: cx, y: cy - 2, "text-anchor": "middle", class: "chart-centre" }, shown(total, spec.unit)));
      svg.appendChild(s("text", { x: cx, y: cy + 16, "text-anchor": "middle", class: "chart-centre-label" }, "Total"));
    }
    function show(k, hovering) {
      var e = entries[k];
      paths.forEach(function (p, j) { p.classList.toggle("dim", Boolean(hovering) && j !== k); });
      while (readout.firstChild) readout.removeChild(readout.firstChild);
      if (e) append(readout, [h("span", { class: "faint", text: e.label }), h("b", { text: shown(e.value, spec.unit) }), h("span", { class: "faint", text: pct(e.value) })]);
    }
    show(0, false);
    append(legend, entries.map(function (e, k) {
      return h("span", { class: "legend-item" }, h("i", { class: "key " + (e.other ? "s0" : seriesClass(k)) }), h("span", { text: e.label + " " + pct(e.value) }));
    }));
  }

  function drawChart(entry) {
    var spec = entry.spec;
    var node = entry.node;
    var width = Math.round(node.getBoundingClientRect().width) || 560;
    var W = Math.max(240, width);
    var H = spec.height;
    while (node.firstChild) node.removeChild(node.firstChild);
    var hasValues = spec.series.some(function (ser) { return ser.values.some(function (v) { return v !== null; }); });
    if (!spec.labels.length || !hasValues) {
      node.appendChild(h("div", { class: "chart-empty", text: entry.empty || "No numbers to show yet." }));
      entry.width = W;
      return;
    }
    var readout = h("div", { class: "readout", "aria-live": "polite" });
    var legend = h("div", { class: "legend" });
    var pie = spec.type === "pie" || spec.type === "donut";
    var svg = s("svg", { class: "chart-svg", viewBox: "0 0 " + W + " " + H, width: W, height: H, role: "img", "aria-label": entry.label || "Chart" });
    if (pie) paintPie(svg, spec, W, H, readout, legend);
    else {
      paintCartesian(svg, spec, W, H, readout);
      if (spec.series.length > 1) append(legend, spec.series.map(function (ser, si) {
        return h("span", { class: "legend-item" }, h("i", { class: "key " + seriesClass(si) }), h("span", { text: ser.name }));
      }));
    }
    append(node, [readout, svg, legend.childNodes.length ? legend : null]);
    if (pie) legend.style.justifyContent = "center";
    entry.width = W;
  }

  function redrawCharts() {
    charts = charts.filter(function (entry) { return entry.node.isConnected; });
    charts.forEach(drawChart);
  }

  function chart(el, spec) {
    var node = target(el);
    node.classList.add("chart");
    var entry = charts.filter(function (c) { return c.node === node; })[0];
    if (!entry) { entry = { node: node }; charts.push(entry); }
    entry.spec = normalise(spec || {});
    entry.empty = spec && spec.empty;
    entry.label = spec && spec.title;
    drawChart(entry);
    if (!entry.observer && typeof ResizeObserver === "function") {
      entry.observer = new ResizeObserver(function () {
        // Drawn on the next frame, so the drawing does not resize what is being watched.
        cancelAnimationFrame(entry.frame);
        entry.frame = requestAnimationFrame(function () {
          var width = Math.round(node.getBoundingClientRect().width);
          if (width > 0 && Math.abs(width - (entry.width || 0)) > 4) drawChart(entry);
        });
      });
      entry.observer.observe(node);
    }
    return node;
  }

  /* ---------- Tables ---------- */

  function table(el, rows, options) {
    var node = target(el);
    options = options || {};
    var list = (rows || []).map(function (r) { return r && r.data && !Array.isArray(r.data) ? r.data : r; });
    var columns = (options.columns || Object.keys(list[0] || {}).map(function (k) { return { key: k }; })).map(function (c) {
      return typeof c === "string" ? { key: c, label: c } : { key: c.key, label: c.label == null ? c.key : c.label, align: c.align, format: c.format };
    });
    var limit = options.limit || 500;
    while (node.firstChild) node.removeChild(node.firstChild);
    if (!list.length) {
      node.appendChild(h("div", { class: "empty", text: options.empty || "Nothing here yet." }));
      return node;
    }
    var numeric = {};
    columns.forEach(function (c) { numeric[c.key] = c.align ? c.align === "right" : list.slice(0, 30).every(function (r) { return r[c.key] === "" || r[c.key] == null || typeof r[c.key] === "number"; }); });
    var body = h("tbody", null, list.slice(0, limit).map(function (row, i) {
      return h("tr", { onclick: options.onRow ? function () { options.onRow(rows[i], i); } : null, style: options.onRow ? { cursor: "pointer" } : null },
        columns.map(function (c) {
          var v = row[c.key];
          var text = c.format ? c.format(v, row) : typeof v === "number" ? fmt.number(v) : v == null ? "" : String(v);
          return h("td", { class: numeric[c.key] ? "right" : null }, text instanceof Node ? text : String(text));
        }));
    }));
    node.appendChild(h("div", { class: "table-wrap" }, h("table", { class: "table" },
      h("thead", null, h("tr", null, columns.map(function (c) { return h("th", { class: numeric[c.key] ? "right" : null, text: c.label }); }))), body)));
    if (list.length > limit) node.appendChild(h("p", { class: "faint small", style: { padding: "8px 14px" }, text: "Showing " + limit + " of " + list.length + " rows." }));
    return node;
  }

  /* ---------- Forms ---------- */

  function form(el, spec) {
    var node = target(el);
    var inputs = {};
    var fields = (spec.fields || []).map(function (f) {
      var type = f.type || "text";
      var input;
      if (type === "textarea") input = h("textarea", { class: "input", name: f.name, placeholder: f.placeholder || null, rows: f.rows || 4 });
      else if (type === "select") input = h("select", { class: "input", name: f.name }, (f.options || []).map(function (o) {
        var opt = typeof o === "object" ? o : { value: o, label: o };
        return h("option", { value: opt.value, text: opt.label == null ? opt.value : opt.label });
      }));
      else if (type === "checkbox") input = h("input", { class: "check", type: "checkbox", name: f.name });
      else input = h("input", { class: "input", type: type, name: f.name, placeholder: f.placeholder || null, step: type === "number" ? (f.step || "any") : null });
      if (f.required) input.required = true;
      if (f.value !== undefined) setValue(input, f.value);
      inputs[f.name] = input;
      if (type === "checkbox") return h("label", { class: "field check-field" }, input, h("span", { text: f.label || f.name, style: { marginLeft: "8px", fontSize: "13px", color: "var(--ink)" } }));
      return h("label", { class: "field" + (type === "textarea" || f.wide ? " wide" : ""), style: f.grow ? { flexGrow: String(f.grow) } : null },
        h("span", { text: f.label || f.name }), input);
    });
    var button = h("button", { class: "btn primary", type: "submit", text: spec.submit || "Save" });
    var errorNode = h("div", { class: "error", hidden: true, role: "alert", style: { flexBasis: "100%" } });
    var formNode = h("form", { class: "form", novalidate: true }, fields, h("div", { class: "row" }, button, spec.extra || null), errorNode);
    function setValue(input, value) {
      if (input.type === "checkbox") input.checked = Boolean(value);
      else input.value = value == null ? "" : String(value);
    }
    function values() {
      var out = {};
      (spec.fields || []).forEach(function (f) {
        var input = inputs[f.name];
        if (f.type === "checkbox") out[f.name] = input.checked;
        else if (f.type === "number") out[f.name] = input.value === "" ? null : Number(input.value);
        else out[f.name] = input.value.trim();
      });
      return out;
    }
    formNode.addEventListener("submit", function (event) {
      event.preventDefault();
      var missing = (spec.fields || []).filter(function (f) { return f.required && (inputs[f.name].value || "").trim() === ""; });
      if (missing.length) { errorNode.textContent = "Fill in " + (missing[0].label || missing[0].name) + "."; errorNode.hidden = false; inputs[missing[0].name].focus(); return; }
      errorNode.hidden = true;
      button.disabled = true;
      Promise.resolve().then(function () { return spec.onSubmit && spec.onSubmit(values()); }).then(function (result) {
        if (result !== false && spec.reset !== false) api.reset();
      }, function (error) {
        errorNode.textContent = error && error.message ? error.message : String(error);
        errorNode.hidden = false;
      }).then(function () { button.disabled = false; });
    });
    while (node.firstChild) node.removeChild(node.firstChild);
    node.appendChild(formNode);
    var api = {
      el: formNode,
      inputs: inputs,
      values: values,
      set: function (vals) { Object.keys(vals || {}).forEach(function (k) { if (inputs[k]) setValue(inputs[k], vals[k]); }); },
      reset: function () { (spec.fields || []).forEach(function (f) { setValue(inputs[f.name], f.value === undefined ? "" : f.value); }); },
    };
    return api;
  }

  /* ---------- Markdown ---------- */

  function inline(text) {
    var out = [];
    var re = /(`[^`]+`)|(\*\*[^*]+\*\*)|(\*[^*\s][^*]*\*)|(_[^_\s][^_]*_)|(\[[^\]]+\]\([^)]+\))|(\[\[[^\]]+\]\])/g;
    var at = 0;
    var m;
    while ((m = re.exec(text))) {
      if (m.index > at) out.push(text.slice(at, m.index));
      var t = m[0];
      if (m[1]) out.push(h("code", { text: t.slice(1, -1) }));
      else if (m[2]) out.push(h("strong", null, inline(t.slice(2, -2))));
      else if (m[3] || m[4]) out.push(h("em", null, inline(t.slice(1, -1))));
      else if (m[5]) out.push(h("span", { class: "muted", text: t.slice(1, t.indexOf("]")) }));
      else out.push(h("span", { class: "muted", text: t.slice(2, -2).split("|").pop() }));
      at = m.index + t.length;
    }
    if (at < text.length) out.push(text.slice(at));
    return out;
  }

  function md(text) {
    var root = h("div", { class: "md" });
    var lines = String(text || "").replace(/\r\n?/g, "\n").split("\n");
    var i = 0;
    var para = [];
    function flush() { if (para.length) { root.appendChild(h("p", null, inline(para.join(" ")))); para = []; } }
    while (i < lines.length) {
      var line = lines[i];
      var fence = line.match(/^\s*(```|~~~)/);
      if (fence) {
        flush();
        var code = [];
        i += 1;
        while (i < lines.length && !lines[i].trim().startsWith(fence[1])) { code.push(lines[i]); i += 1; }
        root.appendChild(h("pre", null, h("code", { text: code.join("\n") })));
        i += 1;
        continue;
      }
      var head = line.match(/^(#{1,6})\s+(.*)$/);
      if (head) { flush(); root.appendChild(h("h" + Math.min(3, head[1].length), null, inline(head[2]))); i += 1; continue; }
      if (/^\s*(---|\*\*\*|___)\s*$/.test(line)) { flush(); root.appendChild(h("hr")); i += 1; continue; }
      if (/^\s*>/.test(line)) {
        flush();
        var quote = [];
        while (i < lines.length && /^\s*>/.test(lines[i])) { quote.push(lines[i].replace(/^\s*>\s?/, "")); i += 1; }
        root.appendChild(h("blockquote", null, inline(quote.join(" "))));
        continue;
      }
      if (/^\s*\|.*\|\s*$/.test(line) && i + 1 < lines.length && /^\s*\|?[\s:|-]+\|?\s*$/.test(lines[i + 1])) {
        flush();
        var cells = function (l) { return l.trim().replace(/^\||\|$/g, "").split("|").map(function (c) { return c.trim(); }); };
        var headCells = cells(line);
        i += 2;
        var bodyRows = [];
        while (i < lines.length && /^\s*\|.*\|\s*$/.test(lines[i])) { bodyRows.push(cells(lines[i])); i += 1; }
        root.appendChild(h("table", null, h("thead", null, h("tr", null, headCells.map(function (c) { return h("th", null, inline(c)); }))),
          h("tbody", null, bodyRows.map(function (r) { return h("tr", null, r.map(function (c) { return h("td", null, inline(c)); })); }))));
        continue;
      }
      var bullet = line.match(/^\s*([-*+]|\d+[.)])\s+(.*)$/);
      if (bullet) {
        flush();
        var ordered = /\d/.test(bullet[1]);
        var listNode = h(ordered ? "ol" : "ul");
        while (i < lines.length) {
          var b = lines[i].match(/^\s*([-*+]|\d+[.)])\s+(.*)$/);
          if (!b) break;
          var task = b[2].match(/^\[( |x|X)\]\s+(.*)$/);
          if (task) listNode.appendChild(h("li", { class: "task" }, h("input", { class: "check", type: "checkbox", disabled: true, checked: task[1] !== " " }), h("span", null, inline(task[2]))));
          else listNode.appendChild(h("li", null, inline(b[2])));
          i += 1;
        }
        root.appendChild(listNode);
        continue;
      }
      if (!line.trim()) { flush(); i += 1; continue; }
      para.push(line.trim());
      i += 1;
    }
    flush();
    return root;
  }

  /* ---------- Saving ---------- */

  function cache(collection, record) {
    var list = records[collection] || (records[collection] = []);
    var at = -1;
    list.forEach(function (r, i) { if (r.id === record.id) at = i; });
    if (at >= 0) list[at] = record; else list.push(record);
  }

  var athena = {
    app: { id: "", name: "", kind: "" },
    theme: document.documentElement.getAttribute("data-theme") === "dark" ? "dark" : "light",
    memory: memory,
    cookie: "",
    offlineValue: {},
    offline: offline,
    fail: fail,
    h: h,
    icon: icon,
    fmt: fmt,
    sum: sum,
    avg: avg,
    groupBy: groupBy,
    stat: stat,
    chart: chart,
    table: table,
    form: form,
    md: md,
    uid: function () { return Date.now().toString(36) + Math.random().toString(36).slice(2, 8); },
    debounce: function (fn, ms) {
      var timer = 0;
      return function () { var args = arguments; var self = this; clearTimeout(timer); timer = setTimeout(function () { fn.apply(self, args); }, ms || 400); };
    },
    onData: function (fn) {
      dataListeners.push(fn);
      if (hasData) { try { fn({ records: copy(records), data: copy(dataFiles), source: copy(source), app: athena.app }); } catch (error) { fail(error, "onData"); } }
    },
    onTheme: function (fn) { themeListeners.push(fn); },
    records: function (collection) { return copy(records[checkCollection(collection)] || []); },
    data: function (name) {
      var key = String(name || "").replace(/\.(json|csv)$/i, "");
      return Object.prototype.hasOwnProperty.call(dataFiles, key) ? copy(dataFiles[key]) : null;
    },
    dataNames: function () { return Object.keys(dataFiles); },
    source: function () { return copy(source); },
    save: function (collection, record) {
      checkCollection(collection);
      var payload = { data: (record && record.data) || {} };
      if (record && record.id) payload.id = String(record.id);
      if (record && typeof record.body === "string") payload.body = record.body;
      return request("athena:save", { collection: collection, record: payload }).then(function (saved) { cache(collection, saved); return copy(saved); });
    },
    delete: function (collection, id) {
      checkCollection(collection);
      return request("athena:delete", { collection: collection, recordId: String(id) }).then(function (result) {
        records[collection] = (records[collection] || []).filter(function (r) { return r.id !== String(id); });
        return result;
      });
    },
    rename: function (collection, id, to) {
      checkCollection(collection);
      return request("athena:rename", { collection: collection, recordId: String(id), to: to ? String(to) : "" }).then(function (moved) {
        records[collection] = (records[collection] || []).filter(function (r) { return r.id !== String(id); });
        cache(collection, moved);
        return copy(moved);
      });
    },
    list: function (collection) {
      checkCollection(collection);
      return request("athena:list", { collection: collection }).then(function (list) { records[collection] = list || []; return copy(records[collection]); });
    },
    start: function () {
      if (started) return;
      started = true;
      post({ type: "athena:ready" });
    },
  };
  window.athena = athena;
})();
