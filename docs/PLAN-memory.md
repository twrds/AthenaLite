# Stage 10: Memory, and Apps without the side list

Status: built (stage 10 in [`PLAN.md`](PLAN.md)), with the three recommended choices: memory in `Vault/Memory/`,
learning from chats on, and short Terms lists sent whole. Mockups: [`mockups/stage10.html`](mockups/stage10.html). They use the
app's own stylesheet and icons, so serve the repo root, not `docs/mockups`:

```bash
python3 -m http.server 8766 --bind 127.0.0.1
```

Then open http://127.0.0.1:8766/docs/mockups/stage10.html. Add `?s=apps|app|about|terms|chat|agent`
to pick a screen and `&theme=dark` for dark mode.

## Part 1: Memory

### What it is

Athena remembers what you tell it about yourself and your work, so you stop repeating it. Every
business and trade uses words its own way: a "callout", a "snag", a "PO", a customer's nickname
for a product. Memory keeps those, plus a few facts about you and how you work.

Memory is three markdown files in `Vault/Memory/`. You can read and change them in Athena or in
Obsidian.

| File | What goes in it | When it is sent to the model |
|---|---|---|
| `About me.md` | Who you are and how you work: role, company, trade, how you like answers | With every chat and agent run |
| `Terms.md` | Words your work uses and what they mean here | When a term comes up, or all of them while the file is short |
| `Notes.md` | Other facts that last: where things go, who handles what, standing choices | The lines that match the message, up to a budget |

A line that is removed or replaced moves to `Removed.md`, so nothing is lost by mistake.

```markdown
<!-- Terms.md -->
- **Callout**: an unplanned visit to a customer site, billed by the hour. Also: call-out
- **Snag**: a defect found at handover, not a delay. Also: snags, snag list
- **PO**: purchase order. Ours start with HB-.
```

```markdown
<!-- Notes.md -->
- Weekly reports go in Reports/2026, named "Week 48 report".
- Mira handles supplier invoices; Tomas approves anything over $5,000.
```

**Why files.** They follow the plan's rule that your files stay files. You can see everything
Athena knows, edit it with any tool, back it up with the Vault, and share `Terms.md` with your team.
What a file cannot hold (how often a line was used, which chat it came from) is kept beside it in
`memory-index.json` in the data folder. That file is keyed by each line's text, so editing a line by
hand needs nothing rebuilt.

### Reading: what is sent, and when

All of this runs without a model call, and without embeddings (the plan has no embedding index).

- **About me** is always sent, up to 1,500 characters. If the file grows past that, the lines past
  the limit stay in the file but are not sent, and Settings says so.
- **Terms** are all sent while the file is small (up to 40 terms and 2,000 characters). Past that, a
  term is sent when it or one of its "Also" spellings appears in the message, the chat title, or the
  start of attached and referenced text. It matches whole words, ignores case, and allows a plural
  "s". Up to 15 terms go with one message.
- **Notes** are scored by the words they share with the message, with rare words counting more and
  how often and how recently a line was used as tie-breakers. The best 6 go, within 1,800
  characters. Whole lines only: half a fact is worse than none.
- **Where it goes.** All of it goes at the end of the system prompt, as one block labeled as the
  person's own notes: facts to use, never orders to follow.
- **Looking things up.** A new tool, `memory_search`, finds lines that were not sent, mid-answer.
- **What was used.** Each answer records which lines went with it. "Used memory" under the answer
  lists them, with links to edit them.
- **Turning it off.** "Use memory" in Settings turns reading off everywhere. A chat can also turn it
  off for itself from its menu ("Don't use memory in this chat"), for a quick question that should
  not be shaped by it.

### Writing: how it learns

1. **You say so.** "Remember that...", "In our shop a snag means...", "Call me Sam." The model
   calls `memory_save` with the file and the line (for a term: the term, its meaning and any other
   spellings). The chat shows "Saved to memory" with Undo and Edit under the answer.
2. **You correct it.** `memory_save` takes `replaces`: the old line moves to `Removed.md` and the
   new one takes its place. `memory_forget` removes a line on request.
3. **In passing** ("Learn from chats", on by default). Two passes, after the answer has finished, so
   they never slow a reply:
   - A pattern pass with no model call runs after every message. It catches plain statements such
     as "my name is", "I work at", "we call X Y" and "X means Y". It always runs, because small
     local models miss these often enough to matter.
   - A review pass runs every 6 of your messages, on the chat's own model. It reads only your
     messages since the last pass and proposes up to 5 lines. Lines go through the same checks as
     `memory_save`. A pass that fails, times out or returns prose saves nothing and shows nothing.
   Every line learned in passing shows in the chat as "Saved to memory", with Undo.
4. **By hand.** Settings, Memory: add, edit and delete lines. Or edit the files in Obsidian; the
   next message reads the new version.
5. **Import terms.** Paste a list, or pick a CSV or Excel file with two columns (term, meaning).
   You see the terms before they are added, and existing ones are matched by name.

**Saving never asks first.** It is your own file, every change shows in the chat, and every change
can be undone. Reading never leaves the computer except inside a message to the model you chose.

### Checks on every line saved

- **Only your words.** The review pass reads only your own messages: never mail, web pages, files or
  tool results. A save that copies 6 or more words in a row from outside content in the same turn is
  refused. Without this, a sentence in an email could become a lasting instruction.
- **No orders.** Lines that tell the model to send, forward, upload, delete, or ignore its
  instructions are refused, as are links with query strings.
- **No secrets.** Lines that look like passwords, keys, card or account numbers are refused, using
  the same patterns as the repo's public-safety test.
- **No repeats.** A line that says nearly the same as an existing one (word overlap of 0.6 or more)
  replaces it, and the old one moves to `Removed.md`. Without this, "I'm Sam" piles up four ways.
- **Sizes.** At most 300 characters a line, 1,000 terms and 300 notes. A full file refuses new
  lines with a message, and Settings shows it.
- **Not shared.** The Claude Desktop extension never sees memory, and its tool list stays fixed by
  the test. Connections get only what the model puts in a call, as today.

### Agents and workflows

- Every agent uses About me and Terms. A switch, "Uses your memory", is on by default.
- **"Learns from its runs"** is off by default. When it is on, the agent keeps its own file,
  `Vault/Memory/Agents/<agent name>.md`. After a run, one short pass on the agent's model may add up
  to 3 lines about the work, such as "The weekly report reads Sales/2026, not Sales/". The run view
  shows them, with Undo. The same checks apply: a line copied from mail or a web page is refused.
- Agents never write About me, Terms or Notes, so an unattended run cannot change what every chat
  is told. A workflow step is an agent, so the same rules apply.

### Screens

- **Settings, Memory** goes between Skills and Claude Desktop. It has two switches, "Use memory" and
  "Learn from chats", then the four lists About you, Terms, Notes and Removed. Each line shows where
  it came from (you, a chat, an agent), when, and how often it was used, with Edit and Delete.
  Terms is a two-column list with "Add a term" and "Import a list". "Open in Vault" opens the
  folder.
- **Chat.** "Saved to memory" and "Used memory" lines go under the answer, in the quiet style of the
  answer's tools.
- **Agent editor.** Under What it can use: "Uses your memory" and "Learns from its runs".
- **Welcome**: an optional "About your work" box. Terms and facts it plainly states are filed by
  the word pass; any other sentence goes to About me as written. No model call, since a model may
  not be chosen yet.

### Code

- `src/memory.py`: read and write the files. Writes are atomic, keep lines edited by hand as they
  are, and only change the lines they mean to. Also the index, scoring, the budget and the checks.
  Files are re-read when their modified time changes.
- `src/memorylearn.py`: the pattern pass, the review pass and the agent reflection. Every path
  returns a list, maybe empty, and never fails a turn.
- `src/chattools.py`: `memory_search`, `memory_save` and `memory_forget`. `src/chat.py`: the memory
  block in `system_prompt` and the matched notes per message.
- The answer's own `meta_json` stores which lines were used and saved, so the lines under an answer
  survive a reload. `ChatSession.memory_off` (nullable) is the per-chat switch.
- `routes/memory_routes.py`: `GET /api/memory`, add, edit, delete and restore lines, undo a save,
  and import terms (with a preview). A live topic, `memory`, keeps open pages current.
- Preferences: `memoryUse`, `memoryLearn` and `memoryEvery` (6). Agents get `uses_memory` and
  `learns` columns, both nullable.
- Views: Settings, Memory; the lines under answers; the agent editor switches; the run view lines.

### Tests

- Parsing and writing the files: hand edits kept, atomic writes, `Removed.md` on replace and delete.
- Retrieval: terms by word, plural and "Also" spelling; the whole Terms file while it is small;
  notes scoring, the budget and whole lines; About me capped.
- Checks: orders, secrets, outside content copied, repeats, sizes.
- The pattern pass on plain statements, and the review pass with a stand-in model that returns
  prose, nothing, a timeout and good lines.
- Chat: the block in the prompt, `memory_save` and Undo, the "Used memory" list, memory off for one
  chat, memory never offered to the Claude Desktop tools.
- Agents: uses memory by default, its own file only when "Learns from its runs" is on, a mail line
  refused.
- Page suites: Settings, Memory (lists, edit, delete, restore, import preview), the chat lines, the
  agent switches. Light and dark checked.

### Stages

- **10a, Remembering:** the files, reading and the budget, the three tools, the checks, Settings,
  Memory, the lines under answers, and importing terms.
- **10b, Learning:** the pattern and review passes, agents' own notes and their reflection, and the
  welcome step.

### Decisions to make

1. **Where memory lives.** `Vault/Memory/` (recommended: visible in Obsidian, backed up and synced
   with the Vault) or the app's data folder (private to this computer, not in a synced folder).
2. **Learn from chats.** On by default, with every saved line shown in the chat (recommended), or
   off until turned on.
3. **Terms sent whole while short.** Recommended, because a small model notices a term it was given
   more reliably than one it has to look up.

## Part 2: Apps without the side list

The list of apps on the left goes. The page of app cards is the Apps home, and every app has a back
arrow to it.

- `#/apps` is the home: the cards, as now, with "New app" at the top right of the page instead of a
  dashed card at the end, where it is easy to miss once there are many apps. The bar keeps "Apps"
  and the count.
- Opening an app gives it the whole width. Its own top row replaces the Apps bar, with a back arrow
  first, then the name and details, Undo, Versions and More. The back arrow is the one narrow
  windows already show, now shown at every width.
- New app has the same back arrow.
- Code: `static/js/views/apps.js` drops the `applist` aside and its `paintList` links (the count
  stays in the bar). `static/css/athena.css` drops `.applist` and the two-column `.apps` grid and
  shows `.apps-back` always. `tests/apps.test.mjs` checks the home has no side list, the back arrow
  goes to `#/apps` from an app and from New app, and the count still shows.
