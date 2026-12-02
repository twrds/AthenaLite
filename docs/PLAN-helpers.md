# 0.4.0: Helpers

Status: built in 0.4.0 with the recommended choices (1A, 2A, 3A, 4A). Mockup: [`mockups/helpers.html`](mockups/helpers.html).
Left: the real-server checks in step 7 of the build order.
Serve the repo root, not `docs/mockups`:

```bash
python3 -m http.server 8766 --bind 127.0.0.1
```

Then open http://127.0.0.1:8766/docs/mockups/helpers.html (add `?theme=dark` for dark mode).

## Why

A model on your own computer has a small room, and every step of a long task stays in it. 0.3.8 made the chat smaller when
it fills up: it compacts at 60% down to 35%, and big results are read on request. Compacting still costs a summary request
and a full re-read, and it loses detail the model may need later.

A helper keeps that work out of the chat. The model hands one self-contained piece to a helper, such as "read these twelve
reports and list each one's revenue" or "compare these five tools on price and limits". The helper runs as a separate
request with a fresh, small context. It does the reading and the steps, and returns a short answer. The chat grows by
the brief and that answer, not by the twelve reports.

## What a helper is

- **A tool.** `helper` is a tool like the others. The model calls it with a brief, and the result is the helper's answer.
- **A hidden chat.** Each helper is a chat of kind `"helper"`, run by the same loop as every chat
  (`chat.run_turn`). Compaction, cut-off recovery, the stuck check, OK cards and Stop all work in it as they do in a chat.
  Like agent chats, it is kept out of Recent chats, search and @ mentions (`chatindex` lists only kind `None` and `"chat"`).
- **Tied to its chat.** A new nullable column `ChatSession.parent_id` links a helper to the chat that asked for it. It is
  added on start like every other new column. Deleting a chat deletes its helpers.

## When the model uses one

The instructions say so in a few lines, always the same words, so the start of the request does not change between
messages:

> For a piece of work that takes many steps or reads a lot (several files, many pages, a long search), use `helper`. It
> works in a fresh context and returns a short answer, so this chat stays small. It cannot see this chat: write its task
> so it stands on its own, with the paths and facts it needs. Do quick things (one read, one search) yourself.

On a model with a small room (131k tokens or less, the same line `step_line` uses), the one-step line added to the
message says it too: "...and hand work that reads a lot to a helper."

## The tool

```json
{
  "name": "helper",
  "parameters": {
    "task":   "What to do, complete and on its own: the helper cannot see this chat.",
    "files":  "Optional. Vault paths or attached files to start from.",
    "answer": "Optional. What to send back, e.g. 'a table: company, price, free tier'."
  }
}
```

- **`files`**: Obsidian's own folders are refused. A file outside the Vault and the attached folders asks first when the
  helper reads it, as any read does, so it is asked once, not twice. The helper gets their list in its brief. It reads
  them itself with its own tools, so their text never passes through the chat.
- **`answer`** goes into the helper's instructions as the shape of its answer. Without it, the helper is asked for a short
  answer: what it found or did, and the files it made.

## What the helper gets

| | Chat | Helper |
|---|---|---|
| Model and reasoning | the chat's | the same model and the same reasoning choice |
| Instructions | system.md, cards.md, skills, connections | system.md and a short helper part. No cards.md (it writes for the chat, not the person) |
| History | the chat | only its brief |
| Tools | the chat's | the same tools, minus `helper` itself, and minus `memory_save` and `memory_forget` |
| Tool areas | open as the chat goes | those open in the chat, plus any the brief asks for |
| Permissions | the chat's mode, web setting, folders, read-only roots | the same, taken from the chat's tool context, never wider |
| Memory | recalled and learned | `memory_search` only, no recall block, nothing learned |
| Rounds | no limit in a chat, 150 in an agent run | 40 |

- **It starts small.** A fresh chat request is about 5,800 tokens today with the core tools. Without cards.md, the helper
  starts at about 4,000 plus the brief.
- **Helpers start no helpers.** One level only.
- **The cap.** At most 8 helpers per answer. The 9th call gets "Do the rest yourself" as its result. With the stuck check
  (the same call a third time stops the answer), this keeps a model from looping on helpers.

## What comes back

The result the chat's model reads:

```
Helper finished (9 steps).
<the helper's answer>
Files it made: Reports/revenue-2025.xlsx
```

- **Stopped or failed:** the result says so, with the reason (out of rounds, stuck, an error) and what the helper had
  written by then, so the model can go on or try a smaller piece.
- **A long answer** goes through the same rule as any big result (`chattools.by_reference`). Over 12,000 characters, on a
  model's own server, the chat gets the start and reads the rest with `result_read`. The helper is asked to stay well under
  that.
- **Files, sources and app changes** the helper made show in the chat's answer as if the chat had made them: file cards,
  source chips, the app line with Undo.

## OK cards, Stop and errors

- **OK cards pass through.** A step in the helper that needs an OK (sending mail, a file outside the Vault, anything in
  Ask mode) shows the usual card in the chat. The answer goes to the helper's step. In an agent run, the run moves to
  Needs you as it does today. Nothing new is needed for this: the `confirm` event and its future are the same; only the
  events are handed up.
- **Stop stops both.** Stop in the chat stops the helper first (`request_stop` on its chat), then the chat.
- **A helper that errors** (the model server went away, say) ends its step as failed. The chat's model gets the reason as
  the result and decides what to do. The chat's own answer does not fail.

## In the chat

Mockup: [`mockups/helpers.html`](mockups/helpers.html).

- **While it works,** the helper is one step row with a spinner: "Helper: compare five note apps on price". Its own steps
  show beneath it, indented, as they happen.
- **When it is done,** its steps fold into one line: "Helper: compare five note apps on price · 9 steps". Clicking the line
  shows them again.
- **Saved with the chat.** Each step the helper took is saved in the chat answer's steps with `parent` set to the helper
  step's id, so a reloaded chat shows the same thing. The page only needs `stepRow` to group by `parent`.
- **Its text is not streamed** into the chat. Only its steps are, and its answer goes to the chat's model.

## Agents and workflows

Agent runs get `helper` too, with no new ability to turn on. A helper can only do what the agent can do: it gets the run's
tool context, already narrowed by the agent's abilities (`agents.shaper`). Agent runs are where local models struggle
most, with up to 150 rounds in one context. A workflow's agent step is an agent run, so it gets helpers the same way.

## Room and speed on your own computer

A helper costs one thing on a model server that keeps one conversation in memory at a time: llama.cpp with a single slot,
or Ollama and LM Studio set to one request at a time. The helper's request replaces the chat's cached start. When the chat goes on, the server
reads the whole chat again once: at about 300 tokens a second, a 40,000-token chat takes about two minutes.

Without the helper, the same work would have added its reads to the chat. That makes every later step longer, and brings
on compaction sooner, which costs a summary request and a full re-read too. So a helper pays off for big pieces and not for
small ones. The instructions say exactly that.

Two things keep the cost down:

- **A slot of its own where there is one.** llama.cpp started with more than one slot (`-np 2` or more) says how many in
  `/props` (`total_slots`). From the first helper of an answer on, the chat's requests are pinned to slot 0 and helpers to
  the last slot (`id_slot`), so the chat's cache survives the helper. Answers without a helper send nothing, so several
  chats and agent runs still share the slots as the server picks. With one slot, or on other servers, nothing is sent.
- **The server's own prompt cache.** Recent llama.cpp versions keep recent prompts in memory and bring them back
  (`--cache-ram`). The helper step then costs almost nothing. The app needs nothing for this; Settings, Models could say so
  in one line for llama.cpp.

Both need checking on a real server before release: whether `id_slot` is accepted on `/v1/chat/completions` in the
llama.cpp version people run, and how long the re-read takes on a real home server with and without a helper. The release notes will
give the measured numbers, not these estimates.

## Choices

1. **Which model a helper uses.**
   - **A. The chat's model (recommended).** Nothing to set. On one computer, a second model would push the first out of
     memory and both would load again.
   - B. A "Helper model" in Settings, Models, under advanced settings, defaulting to the chat's model.
2. **Helpers in agent runs.**
   - **A. On, with no new ability (recommended).** A helper cannot do anything the agent cannot.
   - B. A new ability, "Use helpers", off until turned on.
3. **How a helper shows in the chat.**
   - **A. One row, its steps beneath, folded when done (recommended).** The mockup shows this.
   - B. Its steps in the chat's own list, with "Helper:" in front of each.
4. **Several helpers at once.**
   - **A. One at a time in 0.4.0 (recommended).** The model can call several in one step and they run in turn.
   - B. At the same time, for cloud models and multi-slot servers. That needs per-helper OK cards and a limit per server,
     so it would be its own stage after this one.

## Not in this stage

- Helpers running at the same time (choice 4B).
- A helper that keeps going after the chat's answer ends (background work). Agents and schedules do that already.
- A page to read a helper's whole conversation. It is kept, with its chat, for `result_read` and for debugging. A "Show the
  helper's work" link can come later if the folded steps are not enough.

## Build order

1. **Backend.** `parent_id` column. `src/helpers.py`: the tool definition, the brief and the helper's instructions, the
   rules (no nesting, 8 per answer, 40 rounds), and the run (a hidden chat, `run_turn` with `system_extra` and `shape`,
   events handed up). `chat.run_turn` runs `helper` calls through it instead of `chattools.run`, the same way OK cards are
   handled there. Stop reaches the helper. Deleting a chat deletes its helpers.
2. **Instructions.** The lines in system.md and in `step_line`; a short helper part (`src/prompts/helper.md`); cards.md
   left out for helpers.
3. **Slots.** `total_slots` from `/props` in `providers`, `id_slot` on llama.cpp requests when there is more than one.
4. **Page.** `stepRow` groups steps by `parent`, folds a finished helper, and opens on click. Styles in athena.css, light
   and dark.
5. **Agents.** `helper` added to every agent run's tools. Its context comes from the run's.
6. **Fake server.** A trigger word in `tests/fake_model_server.py` that calls `helper`, and a helper that reads a file and
   answers.
7. **Real runs.** A home model server and llama.cpp: one chat that reads many files with and without helpers, timed; one agent run.

## Tests

- **pytest:**
  - The helper's request holds only its instructions and brief: none of the chat's history and no cards.md.
  - The same model and reasoning choice are sent.
  - Permissions carry over: a helper in a read-only agent cannot write; Ask mode asks; web off stays off.
  - An OK card from inside a helper shows in the chat, and the answer reaches it.
  - Agent runs move to Needs you and back.
  - Stop in the chat stops the helper.
  - No `helper` tool inside a helper; the 9th helper in an answer is turned away; the 40-round limit.
  - The result: answer, steps, files; a long answer is shown by reference; a failed helper's result says why.
  - Nested steps are saved with `parent`; deleting a chat deletes its helpers; helpers are not in Recent chats or search.
  - `id_slot` is sent only when `/props` says more than one slot.
- **Page tests:** a running helper with nested steps, folded when done, opened on click, the same after reload; an OK card
  from a helper.
- **Public-safety test** stays green.
