/**
 * The Markdown renderer and the answer cards (static/js/markdown.js and
 * static/js/chatui/). A bare jsdom, not the whole page: the renderer only
 * needs a document.
 */

import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";
import { JSDOM } from "jsdom";

const ROOT = join(dirname(fileURLToPath(import.meta.url)), "..");
const dom = new JSDOM("<!doctype html><html><body><div class=\"ai\"></div></body></html>", { url: "http://127.0.0.1:7300/" });
for (const key of ["window", "document", "Node", "HTMLElement", "Event", "MouseEvent", "navigator", "MutationObserver"]) {
  Object.defineProperty(globalThis, key, { value: key === "window" ? dom.window : dom.window[key], configurable: true, writable: true });
}

const { renderMarkdown, safeHref } = await import(pathToFileURL(join(ROOT, "static", "js", "markdown.js")).href);
const { parse, TYPES, balance } = await import(pathToFileURL(join(ROOT, "static", "js", "chatui", "registry.js")).href);

let passes = 0;
let failures = 0;
async function test(name, fn) {
  try {
    await fn();
    passes += 1;
    console.log(`  ok   ${name}`);
  } catch (error) {
    failures += 1;
    console.log(`  FAIL ${name}\n       ${error?.stack?.split("\n").slice(0, 3).join("\n       ")}`);
  }
}

const md = (text, opts) => renderMarkdown(text, opts);
const text = (node) => (node?.textContent ?? "").replace(/\s+/g, " ").trim();
const ui = (spec) => md("```ui\n" + JSON.stringify(spec) + "\n```");
const click = (node) => node.dispatchEvent(new dom.window.MouseEvent("click", { bubbles: true, cancelable: true }));

/* ---------- Markdown ---------- */

await test("returns a div.md", () => {
  const root = md("hello");
  assert.equal(root.tagName, "DIV");
  assert.ok(root.classList.contains("md"));
  assert.equal(root.querySelector("p").textContent, "hello");
  assert.ok(md("").classList.contains("md"));
  assert.ok(md(null).classList.contains("md"));
});

await test("headings one to six", () => {
  const root = md("# One\n## Two\n### Three\n#### Four\n##### Five\n###### Six ##");
  for (const [i, word] of ["One", "Two", "Three", "Four", "Five", "Six"].entries()) assert.equal(root.querySelector(`h${i + 1}`).textContent, word);
});

await test("paragraphs split at blank lines, single newlines are line breaks", () => {
  const root = md("first line\nsecond line\n\nnext paragraph");
  const ps = root.querySelectorAll("p");
  assert.equal(ps.length, 2);
  assert.equal(ps[0].querySelectorAll("br").length, 1);
  assert.equal(ps[1].textContent, "next paragraph");
});

await test("bold, italic, strike and inline code", () => {
  const p = md("**bold** and __also__, *em* and _also_, ~~gone~~, `x < y`").querySelector("p");
  assert.deepEqual([...p.querySelectorAll("strong")].map((n) => n.textContent), ["bold", "also"]);
  assert.deepEqual([...p.querySelectorAll("em")].map((n) => n.textContent), ["em", "also"]);
  assert.equal(p.querySelector("del").textContent, "gone");
  assert.equal(p.querySelector("code").textContent, "x < y");
});

await test("snake_case and 2*3*4 are not emphasis", () => {
  const p = md("use snake_case_name and 2*3*4").querySelector("p");
  assert.equal(p.querySelector("em"), null);
  assert.equal(p.textContent, "use snake_case_name and 2*3*4");
});

await test("nested emphasis and escapes", () => {
  const p = md("**bold *and em* here**, \\*not em\\*").querySelector("p");
  assert.equal(p.querySelector("strong em")?.textContent, "and em");
  assert.ok(p.textContent.endsWith("*not em*"));
});

await test("code block with a language label and a Copy button", async () => {
  const root = md("```python\nprint('<b>hi</b>')\n```");
  const block = root.querySelector(".md-code");
  assert.equal(block.querySelector(".md-code-lang").textContent, "python");
  assert.equal(block.querySelector("pre code").textContent, "print('<b>hi</b>')");
  assert.equal(block.querySelector("pre code").dataset.lang, "python");
  assert.equal(block.querySelector("b"), null);
  const copy = block.querySelector("button.md-code-copy");
  assert.equal(copy.textContent, "Copy");
  let copied = null;
  Object.defineProperty(dom.window.navigator, "clipboard", { value: { writeText: async (v) => { copied = v; } }, configurable: true });
  click(copy);
  await new Promise((r) => setTimeout(r, 5));
  assert.equal(copied, "print('<b>hi</b>')");
  assert.equal(copy.textContent, "Copied");
});

await test("code block without a language says code; tilde fences work", () => {
  const root = md("~~~\nplain\n~~~");
  assert.equal(root.querySelector(".md-code-lang").textContent, "code");
  assert.equal(root.querySelector("pre code").textContent, "plain");
});

await test("an unclosed code fence renders as code while streaming", () => {
  const root = md("```js\nlet a = 1;", { streaming: true });
  assert.equal(root.querySelector("pre code").textContent, "let a = 1;");
  assert.ok(root.classList.contains("is-streaming"));
});

await test("bullet, numbered and nested lists", () => {
  const root = md("- a\n- b\n  - b1\n  - b2\n- c\n\n3. three\n4. four");
  const ul = root.querySelector("ul");
  assert.equal(ul.children.length, 3);
  assert.equal(ul.children[1].querySelector("ul").children.length, 2);
  const ol = root.querySelector("ol");
  assert.equal(ol.getAttribute("start"), "3");
  assert.equal(ol.children.length, 2);
});

await test("a blank line between numbered items keeps one list", () => {
  const root = md("1. one\n\n2. two\n\n3. three");
  assert.equal(root.querySelectorAll("ol").length, 1);
  assert.equal(root.querySelector("ol").children.length, 3);
});

await test("task lists draw read-only boxes", () => {
  const root = md("- [ ] milk\n- [x] bread");
  const boxes = root.querySelectorAll("li.md-task input[type=checkbox]");
  assert.equal(boxes.length, 2);
  assert.equal(boxes[0].checked, false);
  assert.equal(boxes[1].checked, true);
  assert.ok(boxes[0].disabled);
  assert.ok(root.querySelectorAll("li.md-task")[1].classList.contains("is-done"));
});

await test("GFM table with header, rows and alignment", () => {
  const root = md("| Name | Mid | Amount |\n|:-----|:---:|-------:|\n| a | b | 1,200 |\n| c \\| d | e | 30 |");
  const table = root.querySelector(".aicard--table table.ui-table");
  assert.ok(table);
  const th = table.querySelectorAll("th");
  assert.deepEqual([...th].map((n) => n.textContent), ["Name", "Mid", "Amount"]);
  assert.equal(th[0].className, "");
  assert.ok(th[1].classList.contains("is-center"));
  assert.ok(th[2].classList.contains("is-right"));
  const rows = table.querySelectorAll("tbody tr");
  assert.equal(rows.length, 2);
  assert.ok(rows[0].children[1].classList.contains("is-center"));
  assert.ok(rows[0].children[2].classList.contains("is-right"));
  assert.equal(rows[1].children[0].textContent, "c | d");
});

await test("a table column of numbers lines up right when nothing is said", () => {
  const root = md("| Region | Q3 |\n| --- | --- |\n| North | 720 |\n| South | 526 |");
  assert.ok(root.querySelectorAll("th")[1].classList.contains("is-right"));
  assert.ok(!root.querySelectorAll("th")[0].classList.contains("is-right"));
});

await test("table cells keep inline Markdown", () => {
  const root = md("| a | b |\n|---|---|\n| **x** | ==green:+5%== |");
  assert.equal(root.querySelector("td strong").textContent, "x");
  assert.ok(root.querySelector("td mark.hl.hl-green"));
});

await test("table headers sort", () => {
  const root = md("| n |\n|--:|\n| 900 |\n| 1,200 |\n| 30 |");
  const button = root.querySelector("th button.ui-sort");
  click(button);
  assert.deepEqual([...root.querySelectorAll("tbody td")].map((n) => n.textContent), ["30", "900", "1,200"]);
  click(button);
  assert.deepEqual([...root.querySelectorAll("tbody td")].map((n) => n.textContent), ["1,200", "900", "30"]);
  assert.equal(root.querySelector("th").getAttribute("aria-sort"), "descending");
});

await test("blockquote and horizontal rule", () => {
  const root = md("> quoted **text**\n> - a list\n\n---\n\n***");
  const quote = root.querySelector("blockquote");
  assert.equal(quote.querySelector("strong").textContent, "text");
  assert.equal(quote.querySelector("li").textContent, "a list");
  assert.equal(root.querySelectorAll("hr").length, 2);
});

/* ---------- Safety ---------- */

await test("script and HTML in text stay inert", () => {
  const evil = '<script>alert(1)</script> <img src=x onerror="alert(1)"> <a href="javascript:alert(1)">x</a> <iframe src="https://example.com"></iframe>';
  for (const source of [evil, `**${evil}**`, `- ${evil}`, `| a |\n|---|\n| ${evil} |`, `> ${evil}`, `# ${evil}`]) {
    const root = md(source);
    assert.equal(root.querySelector("script, img, iframe"), null, source);
    assert.equal(root.querySelector("[onerror]"), null);
    assert.ok(root.textContent.includes("<script>alert(1)</script>"));
  }
  const html = md(evil).innerHTML;
  assert.ok(!/<script/i.test(html) && !/onerror=/i.test(html.replace(/&lt;[^]*?&gt;/g, "")));
});

await test("javascript: and data: links are not clickable", () => {
  const root = md("[click](javascript:alert(1)) [data](data:text/html,hi) [vb](vbscript:x) [rel](/etc/passwd) [js2]( JAVASCRIPT:alert(1))");
  assert.equal(root.querySelectorAll("a").length, 0);
  assert.ok(root.textContent.includes("[click](javascript:alert(1))"));
  for (const bad of ["javascript:alert(1)", "data:text/html,x", "file:///x", "//example.com", "#top", "https://exa mple.com"]) assert.equal(safeHref(bad), null, bad);
});

await test("http(s) and mailto links open in a new tab without an opener", () => {
  const root = md("[site](https://example.com/a?b=1) [mail](mailto:someone@example.com) and https://example.org/page.");
  const links = root.querySelectorAll("a");
  assert.equal(links.length, 3);
  for (const a of links) {
    assert.equal(a.getAttribute("target"), "_blank");
    assert.equal(a.getAttribute("rel"), "noopener noreferrer");
  }
  assert.equal(links[0].getAttribute("href"), "https://example.com/a?b=1");
  assert.equal(links[1].getAttribute("href"), "mailto:someone@example.com");
  assert.equal(links[2].getAttribute("href"), "https://example.org/page");
  assert.ok(root.textContent.endsWith("page."));
});

await test("images are never loaded: image syntax becomes a link", () => {
  const root = md("![a chart](https://example.com/chart.png) ![x](javascript:alert(1))");
  assert.equal(root.querySelector("img"), null);
  const link = root.querySelector("a.md-image");
  assert.equal(link.getAttribute("href"), "https://example.com/chart.png");
  assert.equal(link.textContent, "Image: a chart");
  assert.equal(root.querySelectorAll("a").length, 1);
});

await test("card text cannot inject markup either", () => {
  const root = ui({ type: "callout", title: "<img src=x onerror=alert(1)>", text: "<script>alert(1)</script>" });
  assert.equal(root.querySelector("script, img, [onerror]"), null);
  assert.ok(root.textContent.includes("<script>alert(1)</script>"));
});

/* ---------- Highlights ---------- */

await test("==text== is a blue highlight", () => {
  const mark = md("Revenue was ==2.41 M== this year").querySelector("mark");
  assert.equal(mark.className, "hl hl-blue");
  assert.equal(mark.textContent, "2.41 M");
});

await test("each highlight colour", () => {
  for (const tone of ["green", "red", "blue", "amber", "violet"]) {
    const mark = md(`a ==${tone}:value== b`).querySelector("mark");
    assert.equal(mark.className, `hl hl-${tone}`, tone);
    assert.equal(mark.textContent, "value");
  }
});

await test("an unknown colour word and a == b stay text-like", () => {
  const p = md("==pink:x== and a == b == c").querySelector("p");
  assert.equal(p.querySelector("mark").className, "hl hl-blue");
  assert.equal(p.querySelector("mark").textContent, "pink:x");
  assert.equal(p.querySelectorAll("mark").length, 1);
  assert.equal(md("`a==b==c`").querySelector("mark"), null);
});

/* ---------- Cards ---------- */

const SAMPLES = {
  chart: { type: "chart", kind: "bar", title: "Revenue", x: ["North", "South"], series: [{ name: "Q2", values: [610, 560] }] },
  table: { type: "table", columns: ["Region", "Q3"], rows: [["North", 720]] },
  stats: { type: "stats", items: [{ label: "Revenue", value: "2.41 M", delta: "+7.2%" }, { label: "Churn", value: "3%", delta: "-1%" }] },
  callout: { type: "callout", tone: "warning", text: "Back up first." },
  steps: { type: "steps", items: ["Install", { title: "Sign in", text: "Use your work email." }] },
  checklist: { type: "checklist", items: ["Passport", { text: "Hotel", checked: true }] },
  timeline: { type: "timeline", items: [{ date: "Mar", title: "Beta" }, { date: "Jun", title: "Launch" }] },
  compare: { type: "compare", items: [{ title: "Basic", value: "$9" }, { title: "Team", value: "$29", highlight: true }] },
  options: { type: "options", items: [{ title: "Rent", pros: ["Flexible"] }, { title: "Buy", cons: ["Cost"], recommended: true }] },
  tabs: { type: "tabs", items: [{ label: "One", content: "**first**" }, { label: "Two", content: "- second" }] },
  calc: { type: "calc", inputs: [{ name: "a", label: "A", min: 0, max: 10, value: 2 }, { name: "b", label: "B", min: 0, max: 10, value: 3 }], output: { label: "Sum", expr: "a + b" } },
};

await test("every card type has a sample here", () => {
  assert.deepEqual(Object.keys(SAMPLES).sort(), [...TYPES].sort());
});

for (const [type, spec] of Object.entries(SAMPLES)) {
  await test(`card renders: ${type}`, () => {
    const root = ui(spec);
    const card = root.querySelector(`.aicard[data-ui="${type}"]`);
    assert.ok(card, `no ${type} card`);
    assert.ok(card.classList.contains(`aicard--${type}`));
    assert.equal(root.querySelector(".aicard-fallback"), null);
  });
}

await test("a card is also read from a fence named after it", () => {
  const root = md('```chart\n{"kind": "line", "x": [1, 2, 3], "series": [{"values": [1, 4, 9]}]}\n```');
  assert.ok(root.querySelector(".aicard--chart svg"));
  const plain = md("```table\nnot json\n```");
  assert.ok(plain.querySelector(".md-code"));
});

await test("card header shows the title; caption sits below", () => {
  const card = ui({ ...SAMPLES.table, title: "By region", caption: "Source: ==blue:sales== file" }).querySelector(".aicard");
  assert.equal(card.querySelector(".aicard-head .aicard-title").textContent, "By region");
  assert.ok(card.querySelector(".aicard-caption mark.hl-blue"));
});

await test("stats show the delta with its trend", () => {
  const deltas = ui(SAMPLES.stats).querySelectorAll(".ui-delta");
  assert.ok(deltas[0].classList.contains("ui-delta--up"));
  assert.ok(deltas[1].classList.contains("ui-delta--down"));
});

await test("callout tones, and an unknown tone falls back to note", () => {
  assert.ok(ui(SAMPLES.callout).querySelector(".aicard--callout.ui-tone--warning svg"));
  assert.ok(ui({ type: "callout", tone: "loud", text: "x" }).querySelector(".ui-tone--note"));
  assert.ok(ui({ type: "callout", tone: "error", text: "x" }).querySelector(".ui-tone--danger"));
});

await test("checklist ticks and counts", () => {
  const card = ui(SAMPLES.checklist).querySelector(".aicard--checklist");
  assert.equal(card.querySelector(".ui-count").textContent, "1 of 2 done");
  const box = card.querySelector("input[type=checkbox]");
  box.checked = true;
  box.dispatchEvent(new dom.window.Event("change"));
  assert.equal(card.querySelector(".ui-count").textContent, "2 of 2 done");
});

await test("tabs switch and render Markdown, without cards inside", () => {
  const card = ui({ type: "tabs", items: [{ label: "One", content: "**first**" }, { label: "Two", content: '```ui\n{"type":"callout","text":"x"}\n```' }] }).querySelector(".aicard--tabs");
  const tabs = card.querySelectorAll("[role=tab]");
  assert.equal(tabs[0].getAttribute("aria-selected"), "true");
  assert.equal(card.querySelector("[role=tabpanel] strong").textContent, "first");
  click(tabs[1]);
  assert.equal(tabs[1].getAttribute("aria-selected"), "true");
  assert.equal(card.querySelector("[role=tabpanel] .aicard--callout"), null);
  assert.ok(card.querySelector("[role=tabpanel] .md-code"));
});

await test("calc evaluates and follows its sliders", () => {
  const card = ui(SAMPLES.calc).querySelector(".aicard--calc");
  assert.equal(card.querySelector(".ui-calc-value").textContent, "5");
  const slider = card.querySelector("input[type=range]");
  slider.value = "7";
  slider.dispatchEvent(new dom.window.Event("input"));
  assert.equal(card.querySelector(".ui-calc-value").textContent, "10");
});

await test("calc refuses a formula outside its grammar", () => {
  for (const expr of ["alert(1)", "a + constructor", "a; b", "window.x"]) {
    const root = ui({ ...SAMPLES.calc, output: { label: "x", expr } });
    assert.ok(root.querySelector(".aicard-fallback"), expr);
  }
});

await test("options mark the recommended one; compare the highlighted one", () => {
  assert.equal(ui(SAMPLES.options).querySelectorAll(".ui-option.is-picked .ui-badge").length, 1);
  assert.equal(ui(SAMPLES.compare).querySelectorAll(".ui-tile.is-picked").length, 1);
});

/* ---------- Charts ---------- */

await test("bar chart: one bar per value, series colours in order, a legend", () => {
  const root = ui({ type: "chart", kind: "bar", x: ["N", "S", "E", "W"], series: [{ name: "Q2", values: [610, 560, 590, 490] }, { name: "Q3", values: [720, 526, null, 524] }] });
  const svg = root.querySelector(".aicard--chart svg");
  assert.ok(svg);
  const bars = svg.querySelectorAll("path.ui-bar");
  assert.equal(bars.length, 7);
  assert.equal(svg.querySelectorAll(".ui-bar.ui-s1").length, 4);
  assert.equal(svg.querySelectorAll(".ui-bar.ui-s2").length, 3);
  const legend = root.querySelectorAll(".aicard-head .ui-legend-item");
  assert.deepEqual([...legend].map((n) => n.textContent), ["Q2", "Q3"]);
  assert.ok(legend[1].querySelector(".ui-key.ui-s2"));
  assert.ok(svg.querySelectorAll(".ui-chart-grid line").length >= 3);
});

await test("line chart: one point per value and a 2 px line path", () => {
  const root = ui({ type: "chart", kind: "line", x: ["Jan", "Feb", "Mar", "Apr", "May"], series: [{ name: "Visits", values: [1, 3, 2, 5, 4] }] });
  const svg = root.querySelector("svg");
  assert.equal(svg.querySelectorAll("circle.ui-point").length, 5);
  assert.equal(svg.querySelectorAll("path.ui-line").length, 1);
  assert.equal((svg.querySelector("path.ui-line").getAttribute("d").match(/[ML]/g) ?? []).length, 5);
  assert.equal(root.querySelector(".ui-legend"), null);
});

await test("area chart fills under the line; scatter draws its points", () => {
  const area = ui({ type: "chart", kind: "area", x: [1, 2, 3], series: [{ values: [2, 4, 3] }] }).querySelector("svg");
  assert.equal(area.querySelectorAll("path.ui-area").length, 1);
  assert.equal(area.querySelectorAll("circle.ui-point").length, 3);
  const scatter = ui({ type: "chart", kind: "scatter", series: [{ name: "A", points: [[1, 2], [2, 3], [3, 5]] }, { name: "B", points: [{ x: 1, y: 1 }] }] }).querySelector("svg");
  assert.equal(scatter.querySelectorAll("circle.ui-dot").length, 4);
  assert.equal(scatter.querySelectorAll(".ui-dot.ui-s2").length, 1);
});

await test("pie chart: one slice per value, more than five fold into Other", () => {
  const pie = ui({ type: "chart", kind: "pie", x: ["A", "B", "C"], series: [{ values: [50, 30, 20] }] });
  assert.equal(pie.querySelectorAll("path.ui-slice").length, 3);
  assert.equal(pie.querySelectorAll(".ui-legend--pie .ui-legend-item").length, 3);
  assert.ok(pie.querySelector(".ui-legend-item").textContent.includes("50%"));
  const big = ui({ type: "chart", kind: "pie", x: ["A", "B", "C", "D", "E", "F", "G"], series: [{ values: [7, 6, 5, 4, 3, 2, 1] }] });
  const slices = big.querySelectorAll("path.ui-slice");
  assert.equal(slices.length, 5);
  assert.ok(slices[4].classList.contains("ui-s0"));
  assert.ok(text(big.querySelector(".ui-legend--pie")).includes("Other"));
});

await test("six series cycle back to the first colour", () => {
  const series = Array.from({ length: 5 }, (_, i) => ({ name: `S${i}`, values: [i + 1] }));
  const svg = ui({ type: "chart", kind: "bar", x: ["a"], series }).querySelector("svg");
  assert.deepEqual([...svg.querySelectorAll(".ui-bar")].map((b) => b.classList[1]), ["ui-s1", "ui-s2", "ui-s3", "ui-s4", "ui-s5"]);
});

await test("chart readout and Show data hold the numbers", () => {
  const root = ui({ type: "chart", kind: "line", x: ["Q1", "Q2"], y: { unit: "%" }, series: [{ name: "Rate", values: [12.5, 14] }] });
  assert.ok(text(root.querySelector(".ui-readout")).includes("14%"));
  const cells = [...root.querySelectorAll(".ui-chart-data td")].map((n) => n.textContent);
  assert.deepEqual(cells, ["Q1", "12.5%", "Q2", "14%"]);
});

await test("chart without numbers falls back", () => {
  assert.ok(ui({ type: "chart", series: [{ values: ["a", "b"] }] }).querySelector(".aicard-fallback"));
});

/* ---------- Fallbacks and streaming ---------- */

await test("invalid JSON falls back to a small plain line", () => {
  const root = md("before\n\n```ui\n{not json\n```\n\nafter");
  const fallback = root.querySelector("details.aicard-fallback");
  assert.ok(fallback);
  assert.equal(fallback.querySelector("summary").textContent, "This card could not be shown.");
  assert.equal(fallback.querySelector("pre code").textContent, "{not json");
  assert.equal(root.querySelectorAll("p").length, 2);
});

await test("unknown type, wrong shapes and arrays fall back, never throw", () => {
  const bad = ['{"type":"rocket"}', "[1,2]", '"text"', "null", '{"type":"table","columns":[]}', '{"type":"steps","items":"x"}', '{"type":"chart","series":{"a":1}}', '{"type":"tabs","items":[{"label":"only"}]}', '{"type":"compare","items":[{"title":"one"}]}', "{}", ""];
  for (const body of bad) {
    const root = md("```ui\n" + body + "\n```");
    assert.ok(root.querySelector(".aicard-fallback"), body);
    assert.equal(root.querySelector(".aicard:not(.aicard--pending)"), null, body);
  }
  assert.equal(parse('{"type":"rocket"}').ok, false);
});

await test("lenient JSON: trailing commas are forgiven", () => {
  const root = md('```ui\n{"type": "steps", "items": ["a", "b",],}\n```');
  assert.ok(root.querySelector(".aicard--steps"));
});

await test("unknown keys are dropped and long text is capped", () => {
  const result = parse(JSON.stringify({ type: "callout", text: "x".repeat(5000), onclick: "alert(1)", html: "<b>" }));
  assert.ok(result.ok);
  assert.deepEqual(Object.keys(result.spec).sort(), ["text", "title", "tone", "type"]);
  assert.equal(result.spec.text.length, 1200);
});

await test("streaming: an unfinished ui block is a quiet placeholder", () => {
  const root = md('Here it is:\n\n```ui\n{"type": "chart", "kind": "bar", "series": [{"values": [1, 2', { streaming: true });
  const pending = root.querySelector(".aicard--pending");
  assert.ok(pending);
  assert.equal(pending.getAttribute("role"), "status");
  assert.equal(text(pending), "Drawing a chart");
  assert.equal(root.querySelector(".aicard-fallback, svg, .md-code"), null);
  assert.equal(root.querySelector("p").textContent, "Here it is:");
});

await test("streaming: before the type arrives the placeholder is generic", () => {
  const root = md("```ui\n{", { streaming: true });
  assert.equal(text(root.querySelector(".aicard--pending")), "Drawing a card");
  assert.ok(md("```chart\n", { streaming: true }).querySelector(".aicard--pending"));
});

await test("streaming: a closed block draws; not streaming, an unclosed one falls back", () => {
  assert.ok(md("```ui\n" + JSON.stringify(SAMPLES.steps) + "\n```\n\nmore", { streaming: true }).querySelector(".aicard--steps"));
  assert.ok(md('```ui\n{"type": "steps", "items": ["a"', { streaming: false }).querySelector(".aicard-fallback"));
});

/* ---------- The instructions for the model ---------- */

await test("every example in src/prompts/cards.md draws a card", () => {
  // A Windows checkout may have \r\n line endings; the model gets the text either way.
  const prompt = readFileSync(join(ROOT, "src", "prompts", "cards.md"), "utf8").replace(/\r\n/g, "\n");
  const blocks = [...prompt.matchAll(/^```ui\n([\s\S]*?)\n```$/gm)].map((m) => m[1]);
  assert.ok(blocks.length >= TYPES.length, `only ${blocks.length} examples`);
  const seen = new Set();
  for (const body of blocks) {
    const result = parse(body);
    assert.ok(result.ok, `${body.slice(0, 60)}: ${result.error}`);
    seen.add(result.spec.type);
    assert.equal(md("```ui\n" + body + "\n```").querySelector(".aicard-fallback"), null, body.slice(0, 60));
  }
  assert.deepEqual([...seen].sort(), [...TYPES].sort());
  // Diagrams and small apps (```widget) added about 300 words.
  assert.ok(prompt.split(/\s+/).filter(Boolean).length < 1200, "cards.md is 1200 words or more");
});

await test("the card styles are in the app stylesheet", () => {
  // Colour rules for the whole stylesheet are checked by tests/test_design.py.
  const css = readFileSync(join(ROOT, "static", "css", "athena.css"), "utf8");
  for (const name of [".aicard-head", ".md-code", ".hl-green", ".ui-s1"]) assert.ok(css.includes(name), `${name} missing from athena.css`);
});


/* ---------- Repairs, tables, diagrams and small apps ---------- */

await test("a card with a closing bracket too few is drawn, not shown as its source", () => {
  // A model wrote `"]]}` where `"]}]}` was meant (seen on a phone, Dec 2026).
  const source = '{"type": "compare", "items": [{"title": "Sony", "value": "~$800", "points": ["Real rears"], "highlight": true}, {"title": "Samsung", "points": ["True 5.1.2", "Rears cost extra"]]}';
  const result = parse(source);
  assert.ok(result.ok, result.error);
  assert.deepEqual(result.spec.items.map((i) => i.title), ["Sony", "Samsung"]);
  assert.deepEqual(result.spec.items[1].points, ["True 5.1.2", "Rears cost extra"]);
  const node = md("```ui\n" + source + "\n```");
  assert.equal(node.querySelector(".aicard-fallback"), null);
  assert.equal(node.querySelectorAll(".ui-tile").length, 2);
  // A line break inside a string is read as one.
  assert.equal(parse('{"type": "callout", "text": "one\ntwo"}').spec.text, "one\ntwo");
  // Brackets inside strings are left alone, and a stray closer is dropped.
  assert.equal(balance('{"a": "x]}"}'), '{"a": "x]}"}');
  assert.equal(balance('{"a": 1}]'), '{"a": 1}');
});

await test("a table keeps words whole, so a short first column is not squeezed to a letter", () => {
  const css = readFileSync(join(ROOT, "static", "css", "athena.css"), "utf8");
  assert.match(css, /\.ui-table th, \.ui-table td \{ overflow-wrap: normal; word-break: normal; \}/);
  assert.match(css, /\.ui-table td \{ min-width: 4\.5em; \}/);
});

const frameMod = await import(pathToFileURL(join(ROOT, "static", "js", "chatui", "answerframe.js")).href);

await test("a widget block is a sandboxed frame; while the answer arrives it is a placeholder", () => {
  const svg = '<svg viewBox="0 0 400 120"><rect class="box" x="10" y="10" width="100" height="40"/></svg>';
  const waiting = md("```widget\n" + svg + "\n```", { streaming: true });
  assert.equal(waiting.querySelector("iframe"), null);
  assert.equal(text(waiting.querySelector(".aicard-pending-label")), "Drawing a diagram");
  const app = md("```widget\n<button>Go</button><script>1</script>", { streaming: true });
  assert.equal(text(app.querySelector(".aicard-pending-label")), "Drawing a small app");
  const node = md("```widget\n" + svg + "\n```");
  const frame = node.querySelector(".aicard--widget iframe");
  assert.equal(frame.getAttribute("sandbox"), "allow-scripts");
  assert.equal(frame.getAttribute("src"), "/api/chat/answer-frame?theme=light");
  assert.equal(frame.getAttribute("title"), "Diagram");
  // The HTML is never put into the chat page itself.
  assert.equal(node.querySelector("svg rect.box"), null);
  // In the person's own message it is a code block, and so is a plain ```html block.
  assert.ok(md("```widget\n" + svg + "\n```", { cards: false }).querySelector("pre"));
  assert.equal(md("```html\n" + svg + "\n```").querySelector("iframe"), null);
});

await test("the frame gets the block's HTML when it is ready, and its height when it says it", () => {
  const html = "<p>Hello</p>";
  const node = md("```widget\n" + html + "\n```");
  document.body.append(node);
  const frame = node.querySelector("iframe");
  const sent = [];
  frame.contentWindow.postMessage = (message) => sent.push(message);
  const say = (data, source = frame.contentWindow) => window.dispatchEvent(new window.MessageEvent("message", { data, source }));
  say({ type: "athena:ready" });
  assert.deepEqual(sent, [{ type: "athena:widget", html }]);
  say({ type: "athena:size", height: 321 });
  assert.equal(frame.style.height, "321px");
  say({ type: "athena:size", height: 99999 });
  assert.equal(frame.style.height, "2400px");
  // Another window's messages are not this frame's.
  say({ type: "athena:size", height: 50 }, window);
  assert.equal(frame.style.height, "2400px");
  // Light and dark follow the app.
  document.documentElement.dataset.theme = "dark";
  return new Promise((resolve) => setTimeout(() => {
    assert.deepEqual(sent.at(-1), { type: "athena:theme", theme: "dark" });
    delete document.documentElement.dataset.theme;
    node.remove();
    resolve();
  }, 0));
});

await test("a widget too large or empty says so", () => {
  assert.equal(text(md("```widget\n\n```").querySelector("summary")), "This card is empty.");
  const big = "<p>" + "x".repeat(frameMod.MAX_WIDGET) + "</p>";
  assert.equal(text(md("```widget\n" + big + "\n```").querySelector("summary")), "This card is too large to show.");
});

await test("cards.md shows a diagram and a small app", () => {
  const prompt = readFileSync(join(ROOT, "src", "prompts", "cards.md"), "utf8").replace(/\r\n/g, "\n");
  const blocks = [...prompt.matchAll(/^```widget\n([\s\S]*?)\n```$/gm)].map((m) => m[1]);
  assert.equal(blocks.length, 2);
  assert.equal(frameMod.widgetLabel(blocks[0]), "a diagram");
  assert.equal(frameMod.widgetLabel(blocks[1]), "a small app");
  assert.ok(!/https?:/.test(blocks.join("")));
});

console.log(`${passes} passed, ${failures} failed`);
process.exit(failures ? 1 : 0);
