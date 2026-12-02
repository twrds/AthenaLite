# 0.4.2: Workflows in chat

Status: built for 0.4.2, with choices 1A to 4A. Mockup: [`mockups/workflow-chat.html`](mockups/workflow-chat.html).
Serve the repo root, not `docs/mockups`:

```bash
python3 -m http.server 8766 --bind 127.0.0.1
```

Then open http://127.0.0.1:8766/docs/mockups/workflow-chat.html (add `?theme=dark` for dark mode).

## What changes

1. **A bug fix.** A step's card on a workflow run page shows the agent's words twice ("I'll start start by by...").
2. **@ a workflow in chat.** The @ palette lists workflows. A message that names one runs it, with the message as its
   request.
3. **The run as a card in the chat.** The same canvas, step states and step card as the Workflows run page, in one big
   card in the chat's answer.
4. **Animations.** One when a run starts from the chat, one when it finishes.

## 1. The doubled text

**Why it happens.** The step card shows the agent run with `runThread` (`static/js/views/agents.js`). It loads the run,
and while the run is live, it opens the run's event stream. The run page calls `thread.refresh()` on every live update.
`refresh` skips only when a stream is open (`st.live`), but `st.live` is set only after `load()` returns. A live update
that comes while the first load is still under way starts a second load, and that opens a second stream. The server
sends each new stream every event of the run so far, then the new ones (`src/agentrun.py`, the backlog). Both streams
add their text to the same answer, so each piece of text arrives twice: " G", " G", "rist", "rist" shows as
" G Gristrist". Steps are not doubled because they are matched by id.

**The fix,** in `runThread` only:

- a load already under way is reused, not started again;
- opening a stream first closes any stream the card still has.

Nothing else changes. **Test:** a jsdom case where `refresh()` is called while the first load is pending. It must
open one stream, and the streamed text must show once.

## 2. @ a workflow

- **The palette.** `chatrefs.KINDS` gets `"workflow"`. `suggest()` adds a Workflows group: the workflows whose name
  matches, with their step count and when they last ran. A workflow that is off, or has a step that needs a fix, shows
  greyed with the reason and cannot be picked. The search box says "Search files, mail, chats and workflows".
- **One per message.** Once a workflow is picked, the Workflows group is greyed for that message. A second workflow
  reference sent anyway is refused with "One workflow per message."
- **The chip** looks like the other @ chips, with the workflow mark and a slightly stronger outline. The line under
  the composer says "Runs the workflow with this message as its request".
- **What sending does.** `chat.run_turn` sees the workflow reference and runs it instead of asking the chat's model:
  - The request is the message text. Other @ picks and attached files go into the request as their paths and names,
    the way a workflow is given files today.
  - It is started by the person (`started_by="person"`), so OK cards show and wait as on the run page.
  - The run is linked to the chat. `WorkflowRun.chat_id` is a new nullable column, added on start. The run page then
    says "Started from a chat", with a link back.
  - The answer message keeps `{"workflowRun": <run id>}` in its meta. The turn ends at once; the run goes on by itself,
    like a run started on the Workflows page. Leaving the chat, or closing the app window, does not stop it.
- **What the model reads later.** When the history is built, a workflow answer becomes text: "Ran the workflow
  <name> (<status>). Its answer: <Answer.md, cut at 6,000 characters>. Files it made: <paths>." Follow-up questions
  work like any other.

## 3. The card

Mockup sections 3 and 4.

- **A shared run view.** The body of the run page (`runScreen` in `workflows.js`) moves to a new
  `static/js/views/flowrun.js`, as `workflowRun(runId, { compact })`. The run page uses it with the step card on the
  right, as now. The chat card uses it with the step card under the canvas. One piece of code, so the two never drift
  apart, and the bug fix in step 1 holds for both.
- **The card** has:
  - its head: the workflow's name, the state ("Working · step 2 of 4", "Needs you", "Done in 3 min",
    "Failed at Get the sheet"), Stop or Run again, and Open (the full run page);
  - the request, two lines at most;
  - a hairline that fills as steps finish;
  - the canvas, read-only, 300 px high, fitted to the card, with zoom and Fit;
  - under it, the picked step: its agent run live (the same `runThread`), Python output, answer fields, and Open the
    agent run. While a step works or needs you, it is picked by itself, until the person picks another;
  - when it ends: the answer and its files, or the error;
  - its facts: "2 of 4 done · started 19:53 · the run folder".
- **Live.** The card listens to `live:workflows` as the run page does, and repaints only the card.
- **After a reload,** the card loads the run and shows it as it is, finished or still going.
- **An OK card** from a step shows in the card's step section. Not built: the chat's own Needs you mark does not
  light up for a workflow that waits on an OK; the card's head says "Needs you".

## 4. Animations

They play only when the start or the end happens while the card is on screen. A reload, or opening an older chat,
plays nothing. With reduced motion turned on, the card only fades in.

- **Start (about 2 seconds).** The card unfolds from below. The steps land one at a time, left to right, a third of
  a second apart: each drops in from just above, settles with a small bounce, and its link draws in after it. The Request line runs for a moment. The first working step gets one soft ring.
- **While it runs.** A step that starts working gets the same soft ring once.
- **Finish, done (about 2 seconds).** The done steps tick one after another. Each step's dot pops. The hairline
  fills. One ring goes out around the whole card, and the spinner in the head turns into a check.
- **Finish, failed.** The failed step gives a small shake. No ring.
- **Canvas repaints** replace the steps, so the animation classes are put on the card for a fixed time, not on
  the steps: 2.6 s at the start, 2.2 s at the finish. Steps get their place in the order as `--i` at each paint.

Colors stay in the app's ink tokens, as the rest of the canvas does.

## Choices

1. **What a message that names a workflow does.**
   - **A. Runs it at once, with the message as the request (recommended).** No model call, so it is fast and the same
     on every model.
   - B. The model reads the message, writes the request itself, and starts the run with a new tool. It is slower, and
     small models may get it wrong.
2. **When it finishes.**
   - **A. The card shows the answer; the chat's model is not asked (recommended).** The answer is in the history for the
     next message.
   - B. The chat's model also writes a short reply under the card.
3. **How wide the card is.**
   - **A. As wide as the chat column, with Open for the full page (recommended).** A 4-step workflow fits at about
     60% zoom.
   - B. Wider than the column (up to 1,040 px) when the window has room.
4. **Workflows per message.**
   - **A. One (recommended).**
   - B. Several, run one after another.

## Build order

Each stage is tested and handed over on its own, uncommitted.

1. **Bug fix** (needs the person's OK first): `runThread`'s load and stream guard, with its jsdom test.
2. **Shared run view:** `flowrun.js` from `runScreen`; the run page uses it. No visible change; `workflows.test.mjs`
   stays green.
3. **@ workflows:** `chatrefs` and the palette; `run_turn` starts the run; `WorkflowRun.chat_id`; the meta and the
   history text; refusals (off, needs a fix, two workflows).
4. **The card:** `renderAssistant` shows a `workflowRun` message as the card; live updates; OK cards; reload.
5. **Animations:** start, step, finish and failed; reduced motion; nothing on reload.
6. **Docs:** README (Chat), docs/PLAN.md entry, version 0.4.2.

## Tests

- **pytest:**
  - `suggest()` lists workflows; off and broken ones come back marked and cannot be sent.
  - A message with a workflow starts one run with the message as its request, started by the person, linked to the
    chat. The chat's model gets no request.
  - Two workflows are refused. An empty message is refused, as on the run page ("Say what it should work on.").
  - The history text for a finished, a failed and a running workflow; a long answer is cut.
  - Deleting the chat leaves the run and its folder. The run page's link back says the chat is gone.
- **jsdom:**
  - The doubled-stream case from step 1.
  - The palette's Workflows group and its greyed rows.
  - The card: head words for each state, the canvas states, the picked step, an OK card, Stop, Run again, Open,
    the answer, and the same card after a reload.
  - The animation classes go on at start and finish, not on reload, and not with reduced motion.
- **Public-safety test** stays green.
