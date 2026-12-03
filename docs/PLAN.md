# Athena Lite: plan

Status: stages 0 (foundation), 1 (chat), 2 (vault), 3 (mail), 4 (calendar), 5a (agents), 5b (workflows), 5c (Home and schedules), 6 (apps), 7 (Settings: connections and skills), 8 (Claude Desktop), 9 (release: desktop app, installers, release workflow) 10 (memory, and Apps without the side list) and 11 (skills from chat, looking at PDF pages, chat titles) built. Nothing is released yet. Mockups are in [`mockups/`](mockups/index.html). To view them, serve
the folder (the logo is a CSS mask and does not load from `file://`):

```bash
python3 -m http.server 8765 --directory docs/mockups
```

Then open http://127.0.0.1:8765. Add `?s=chat|mail|calendar|agents|apps|vault|settings|welcome`
to pick a screen, `&theme=dark` for dark mode, `&sec=privacy` for a Settings section, and
`&still=1` to turn off the entry animation.

## What it is

A free, open-source desktop app for office work with AI. It runs on your computer, works with
local models or cloud APIs, keeps files in an Obsidian vault, and is easy to use for people who
have never set up an AI tool.

| Rail | What it does |
|---|---|
| Chat | Chat with cards (tables, charts, files, sources), web search, files and folders, office documents, code |
| Mail | A normal IMAP inbox |
| Calendar | CalDAV calendars, calendar links (.ics) and a local calendar |
| Agents | Agents, workflows and schedules |
| Apps | Interfaces you build by describing them: dashboards, tasks, notes, trackers, docs |
| Vault | Your Obsidian folder, mapped with Graphify |
| Settings | Models, Mail, Calendar, Connections, Skills, Claude Desktop, Privacy, General |

## Principles

- **Plain and quiet.** The app is monochrome in light and dark. Colour is only for AI answers
  (highlights, data series, sources) and for data inside apps.
- **Short text.** A label or one line, never a paragraph.
- **Works without asking.** The default permission mode is Auto. It always asks before it sends
  mail or invites, deletes outside the trash, pays or buys, installs software, writes outside the
  vault and folders you attached, or runs code outside the sandbox.
- **You can see what leaves.** Every outbound request goes through one guard and is listed in
  Settings, Privacy.
- **Your files stay files.** Notes are markdown in your vault. App data lives in `Vault/Apps/`.
  Obsidian and Graphify see everything.

## Decisions

1. **Stack.** Python 3.11+ with FastAPI and SQLite, a vanilla JS frontend with no framework and no
   bundler for app code, Tauri for the desktop shell, PyInstaller for the backend. Licence-safe
   dependencies only (no GPL or AGPL in what ships).
2. **Vault.** An Obsidian folder. Athena cannot bundle Obsidian (its terms forbid it), so it reads
   and writes the folder: markdown, YAML front matter, `[[wikilinks]]`, and "Open in Obsidian"
   through `obsidian://`. First run finds vaults (folders with `.obsidian/`) or makes a new one.
   Athena has a rendered view and a plain markdown editor. Rich editing stays in Obsidian.
3. **Graphify.** Installed with the app (PyPI `graphifyy`, Apache-2.0, pinned). A background worker
   runs `graphify update` a short while after changes. The default, "Links only", needs no model
   and sends nothing anywhere. "With AI" lets the default model read each note (`graphify
   extract`); the two modes keep separate output folders. `GRAPHIFY_BACKEND` is always set
   explicitly, the process starts from an empty environment with its own home folder, its query
   log is off, and its traffic goes through Athena's egress proxy so it shows in Privacy. The AI can query the
   graph, find paths and explain nodes. Until Graphify finishes, the graph panel uses the wikilink
   graph and search uses SQLite full-text search. No embedding index.
4. **Chat.** One model per chat, picked in the composer. Cards for tables, charts, files, sources,
   steps and confirmations. Reads and writes docx, xlsx, pptx, pdf, csv, markdown and code. Runs
   code in a sandbox (Docker if available, else a contained Python environment). Unattended runs
   never get a shell. Web search: DuckDuckGo by default, SearXNG or Brave optional.
5. **Mail.** IMAP and SMTP with an app password; server settings are guessed from the address.
   Three panes. Images shown, tracking pixels removed, attachments kept, "Save to Vault". No
   automatic sorting or AI summaries in the inbox. Chat can search, read and draft mail; sending
   asks first.
6. **Calendar.** Day, week and month views. CalDAV accounts with an app password (two-way), calendar
   links (.ics, read-only) and a local calendar. "Meeting note" makes a note in `Vault/Meetings` and
   links it to the event. Agents can read and add events. Sending an invite asks first.
7. **Agents and workflows.** One page: Home (needs you, working now, finished today, schedule),
   Library, a canvas editor and a run view. Schedules replace a separate automations page.
8. **Apps.** Model-written pages in a sandboxed frame with no network access, built from a small
   kit (stat tiles, charts, tables, lists, forms). Data reaches the page by message passing, and
   the page saves through `athena:save`, `athena:list` and `athena:delete`. Templates: Dashboard,
   Tasks, Notes, Tracker, Docs. "Change this app" edits it with AI and keeps a version for undo.
9. **Models.** Ollama and LM Studio on this computer are found on their own. Any other server is
   added by address (an API key is optional; `/v1` is found on its own), and cloud providers
   (Anthropic, OpenAI, Gemini) by key. Several servers at once; one default model, and each chat
   can pick another.
10. **Connections.** One paste box for an MCP link, an MCP command or an API address. Keys are
    encrypted on disk.
11. **Skills.** The Agent Skills format: a folder with `SKILL.md`. Stored as folders on disk. Paste a
    GitHub link in Settings or in chat to install one. Skill scripts run only in the sandbox.
12. **Privacy.** Outbound traffic is open by default and every request is logged for 7 days.
    "Only allow places I turned on" is one switch. Cloud metadata addresses and known trackers are
    always blocked. Helper processes (Graphify, the sandbox, MCP servers) go through a local proxy
    with the same rules and the same log. No telemetry, no analytics, no remote fonts.
13. **Claude Desktop.** A small `.mcpb` extension, installed with one click from Settings, relays
    to Athena on this computer. Claude can create and edit agents, workflows, schedules and app
    definitions. It never sees mail, calendar, chats, vault files, app data, connections, keys, or
    run results. Its changes wait under Needs you until the user turns them on. The tool list is
    fixed in code and pinned by a test. Since 0.3.10, while "Claude can run agents and workflows"
    is on (the default; Settings, Claude Desktop, advanced), its agents and workflows are ready at
    once, its changes to them apply at once, and five more tools run them and read their runs,
    failures included. Schedules and apps still wait under Needs you. Since 0.4.3 it can export a
    workflow's file, which carries the scripts its Python steps name in the Vault, and check a file it
    wrote; the person imports it.
14. **Design.** Monochrome tokens for light and dark; colour tokens `--c1` to `--c5` only inside AI
    output and app content (a test checks this). System fonts: a sans for UI, a serif for page
    titles, a mono for times and code. A drawn icon set with one stroke weight. Hairlines, 8 and 12 px
    radii, no shadows, at least 8 px between stacked rows. Explicit hover, active, focus and disabled
    states.
15. **Logo.** The owl and profile mark in ink, drawn as a mask so it follows the theme. The vector
    `static/img/mark.svg` (traced once from `mockups/assets/mark.png` by `tools/trace_logo.py`) is
    the source of every icon (`tools/make_icons.py`).
16. **Nothing private in the repo.** A test and gitleaks in CI fail on personal names, personal
    emails, LAN addresses, OAuth secrets, key patterns and absolute home paths. Test data uses
    `.example` domains and invented names. Signing secrets live only in GitHub secrets.
17. **Platforms.** macOS, Windows and Linux. CI runs the tests on all three from the first stage.
18. **Licence.** Apache-2.0.

## Stages

Each stage ends with its tests passing on all three platforms.

0. **Foundation.** Built. Repo layout, notices, the public-safety, licence and design tests,
   gitleaks, CI, the backend core (config, database, egress guard and log, encrypted secrets,
   live updates, security middleware), the shell (rail, routing, tokens, icons, logo, light and
   dark), first run, and Settings for Models, Privacy and General. The vector logo is moved to
   stage 9 (installers and app icons).
1. **Chat.** Built. Models (Ollama, LM Studio and other OpenAI-compatible servers, Anthropic,
   Gemini), the chat loop with native tool calling, Auto and Ask first, the OK card, cards and
   highlights, web search (DuckDuckGo, SearXNG, Brave), file and office tools (read, create and
   edit Word, Excel, PowerPoint, CSV, text and code), Python in a contained process, uploads into
   `Vault/Attachments`, attached folders, Stop, and several chats at once. A Docker sandbox for
   unattended agents comes with stage 5.
2. **Vault.** Built. Tree, notes with clickable [[links]] and properties, a plain editor with a
   conflict check, images and PDFs, Open in Obsidian, rename (links updated), trash, full-text
   search over notes and office files, backlinks and a link graph, Graphify in the background
   behind the egress proxy, and the Vault tools for chat. Model servers by address (any
   OpenAI-compatible server, key optional) also landed here.
3. **Mail.** Built. IMAP sync with push (IDLE) where the server offers it, folders, search, read and
   star, move, archive, delete, attachments (download, read as text, save to the Vault), images
   shown through the app with tracking pixels removed, compose with reply, reply all and forward,
   drafts, an undo window on send, and Settings, Mail (accounts by address and app password with
   the servers guessed). Chat can search, read and draft mail; sending from chat always asks.
4. **Calendar.** 4a built: calendars on this computer, calendar links (.ics, read only, read again in
   the background) and CalDAV with an app password (two-way, through the network guard); day, week
   and month with a mini month, show and hide, and making, changing, dragging and deleting events
   (all-day and repeating, "this event" or "all events"); meeting notes in `Vault/Meetings`;
   Settings, Calendar; and chat tools that read, add and change events (an event with people and
   any delete always ask first). 4b built: Outlook calendars through the Outlook bridge (each
   occurrence copied for about 3 months back and 13 months ahead; changes go to Outlook first;
   meetings you organize are sent, updated and cancelled by Outlook; repeats stay in Outlook).
   4c built: times and day dividers in chats, search across all chats in the rail, @ to bring a Vault
   file, an email or another chat into a message, and Retry under a failed or stopped answer.
5. **Agents and workflows.** In three parts: 5a agents, 5b workflows (canvas editor and engine), 5c Home
   and schedules. 5a built: agents run on the chat engine (`src/agentrun.py`), each run on a chat of its
   own that is kept out of Recent chats, chat search and @ mentions, on a loop of its own so no window is
   needed and several run at once. An agent (`src/agents.py`, tables `agents` and `agent_runs`) has a
   name, description, instructions, a model (the default or one from the composer's list), what it can
   use (Vault read, Vault write, its folders, office files, web, Python, mail read and drafts, mail send,
   calendar read, calendar add and change), Auto or Ask first, folders, where results go (the run only,
   a note in `Vault/Agents/<name>/` named with the date and task, or an email draft, never sent), a star
   and on or off. The tools a run is offered are filtered to its abilities, other calls are refused,
   an agent that only reads the Vault cannot change it, and every chat consent rule still applies. A
   step that needs an OK pauses the run under Needs you with the chat's OK card and waits without a
   time limit until answered or stopped; a run that was working when the app closed shows as
   interrupted, with Run again. Pages at `#/agents`: the library (search, `+` with Blank, templates and
   Import, starred first then by last run, a dot while running, what it can use in plain words,
   recent runs, Run, Edit, More: star, duplicate, on or off, export, delete), Needs you at the top, the
   editor (Identity and Abilities), and the run view, live through `GET /api/agents/runs/<id>/events`
   and the `agents` live topic. Templates: Weekly summary, Inbox digest, Meeting prep, each offered
   when what it needs is set up. Export and import as one JSON file, without folders or recipients.
   Connections and skills as abilities, and "From a skill", came with stage 7.
   5b built: workflows (`src/workflows.py` for the graph, `src/workflowrun.py` for runs, tables `workflows` and
   `workflow_runs`). A workflow is a graph of steps with a layout. An agent step is a 5a agent run (a hidden chat,
   its agent's abilities and model) given "What to do" with inserts for the request, the previous answer, feedback
   when sent back, the run folder, today's date and the current task; a Python step runs in the contained sandbox
   (never a shell) with a time limit, the run folder copied in and `workflow.json` beside it, and a JSON object it
   prints gives its answer fields. Steps report answer fields (text, number, yes or no, one of some words) in a JSON
   block at the end of their answer. Links: Then, Only when (an answer equals a word, otherwise, or a Python step
   succeeded or failed), Send back (the checking step's `decision` is again; at most N times, then the work goes on
   and the run says it was not accepted), Pick one (the chooser's `pick`), and For each task (a box of steps runs once
   per task on the list the step before it writes, one task at a time). Steps run one at a time in stage order; a step
   runs when nothing links into it or a link into it was taken, else it is skipped. Every step may read and write in
   the run folder, `Vault/Workflows/<name>/<date time>/`, where the final answer is saved as `Answer.md`. A step's OK
   pauses the workflow under Needs you (named by workflow and step) until answered; Stop, Run again, interrupted after
   a restart and several runs at once work as for agents. Saving refuses only graphs that make no sense (a circle, a
   link to nothing); everything half done is a problem the editor lists ("1 thing to fix") and Run refuses. Pages
   under `#/agents/workflows`: the switch Agents | Workflows in the library sidebar, search and `+` (Blank, the
   Notes to report example, Copy an existing workflow, Import from a file), starred first then by last run, a dot
   while running, a picture of the steps with sentences for the links, recent runs, Run, Edit and More (star,
   duplicate, on or off, export, delete); the canvas editor (`flowedit.js`, `flowcanvas.js`, `flowcard.js`, and the
   pure model `flowmodel.js`) with pan, zoom, Fit, the Request pill, the floating tools (Select, Add a step, Then, Only
   when, Send back, Pick one, For each task; keys V A L I B P T; a tool goes back to Select after one use, double-click
   keeps it, Esc returns), linking by dragging, from a step's handle or by keyboard (pick one step, then the other), the
   fixes that apply themselves (a Then drawn backwards becomes a Send back and gives the checker accept or again; Only
   when asks for the words), Basics and Advanced cards, Save (Cmd or Ctrl S), Undo and Redo; and the run view: the
   canvas with each step's state and a card with the step's output, its Python output or its agent run, live. Export
   carries the agents a workflow uses, without their folders; import uses an agent of the same name or makes it.
   Live updates use the `agents` topic.
   5c built: Home and schedules. `#/agents` is Home (`views/agentshome.js`, `GET /api/home` from `src/home.py`); the library
   moved to `#/agents/library` with the Agents | Workflows switch, and `#/agents/<id>`, its edit and run links and
   `#/agents/workflows/...` still work. Home has one sentence ("2 working now. 1 needs you.") and All agents and workflows;
   Needs you (moved from the library: OK cards from agent and workflow runs and interrupted runs, answered in place);
   Working now (agent and workflow runs together: a workflow row has a strip with one segment per step and "Step 2 of 3 ·
   Write the report", an agent row what it is doing now from its live feed; elapsed time and Stop; a click opens the run);
   Finished today (outcome, time and a link to the note, answer or Mail, or See why); and the Schedule card, on the right
   or under the rest on a narrow window. Schedules (`src/scheduler.py`, table `schedules`) run an agent or a workflow at a
   time (every day, weekdays, one day a week, once a month, or any cron, read in local time by `src/cron.py`, no
   dependency), when an email arrives (optionally only when it mentions some words; new inbox mail from
   `mailsync.sync_folder`, IMAP and Outlook, never an account's first sync, never mail older than a day), or when a run of
   another agent or workflow finishes well (its answer is handed on). Each has what it works on, where results go (as the
   agent or workflow says, or a Vault note), a switch, and Run now; the card has `+` (a popover form), Pause all and Edit
   as cron. The worker (started in `app.py`, `ATHENA_LITE_SCHEDULER=0` turns it off, the tests set it) looks every 30 s; a
   time missed while the app was closed runs once when it opens if it was missed in the last 12 hours, older ones are
   skipped and the card says so; resuming, switching on or changing a time counts from then. Loop guard: a run-finished
   schedule cannot wait for its own target, runs that start each other stop after 3 links, and a schedule starts at most 12
   runs an hour. Scheduled runs are ordinary runs with `started_by="schedule"` (agent runs and workflow runs carry
   `schedule_id`); an OK they need waits under Needs you. Their Python (a workflow's Python step, an agent's run_python)
   runs in Docker when it is ready (`src/dockerbox.py`: the `docker` command answers and `python:3.12-slim` is here; no
   network, read-only system, memory, process and time limits, only the work folder mounted), otherwise in the contained
   sandbox; never a shell. Settings, General says which, with Get the image when Docker is here without it (the pull is
   logged with `netlog.note_service` and shows in Privacy). Live updates use the `agents` topic. Left for later: showing a
   workflow's schedules in its library detail. (Schedules proposed by Claude Desktop came with stage 8.)
6. **Apps.** Built. `#/apps` has the gallery (cards with name, kind and last changed; since stage 10 it is the home, with no sidebar, and each app has a back arrow to it),
   `#/apps/new` with the templates Dashboard, Tasks, Notes, Tracker and Docs (each works without a model) and Describe
   your own, and `#/apps/<name>` with the app full size, Change this app under it, Undo, Versions and More (rename, data
   file for a dashboard, reload, delete to the Vault's trash). Each app is a folder `Vault/Apps/<name>/` (`src/apps.py`):
   `app.html` (the page), `app.json` (name, kind, description, times, data file) and one folder per collection of records,
   a record with text as markdown with its fields as properties, any other as JSON, so Obsidian, Graphify and the chat's
   Vault tools see them; earlier pages are in the hidden `.versions/` (30 kept). Every path is checked to stay in the app's
   folder (no `..`, no links out). The page (`src/apppage.py`) runs in an iframe with `sandbox="allow-scripts"` and a policy
   sent as a header and in the page (`default-src 'none'`, `connect-src 'none'`, script and style only inline, images only
   `data:` and `blob:`, `form-action 'none'`, `sandbox allow-scripts`); the middleware lets that one route keep its policy
   and `X-Frame-Options: SAMEORIGIN`. The kit (`src/appkit/kit.js`, `kit.css`) is inlined with Athena Lite's own tokens, so
   apps follow light and dark: stat tiles, line, area, bar, pie and donut charts in SVG, tables, lists, forms, buttons,
   markdown, number formats. Forms work through the kit, since the sandbox never submits one. Data reaches the page as
   `athena:data`; the page saves with `athena:save`, `athena:list` and `athena:delete` (and `athena:rename`, so a note's file
   takes its title as its name), which `views/apps.js` checks (shape,
   names, 250 KB a record, 64 at once, only from its own frame) and the backend checks again. "Describe your own" and
   "Change this app" (`src/appmake.py`) send the request, the page and a sample of the records to the chosen model with
   `src/prompts/apps.md`, on a loop of their own, one job per app, with progress, Stop and errors on the `apps` live
   topic; a model that thinks first gets room for it (32,000 tokens, less when its server refuses), and one that only
   thinks is told so plainly. The answer is checked before it is saved: it must be a page that uses the kit; links, embeds and loads from
   elsewhere are taken out, network calls and browser storage in its script are turned into calls that say why, and the
   page says what was taken out. Chat has `app_list`, `app_read` and `app_write` (writes follow Auto and Ask first like
   Vault writes; agents get them with the Vault abilities). App records are Vault files, so @ brings them into a message
   like any note. App definitions from Claude Desktop under Needs you came with stage 8.
7. **Settings.** Built. Connections, skills, and the rest of Settings finished. **Connections** (`src/connections.py`, table
   `connections`, `routes/connection_routes.py`, `views/connections.js`): one paste box takes an MCP link, an MCP command or an
   API address and works out which (`detect`; the page shows the guess and it can be changed), with a name and an optional key
   (EncryptedText, never sent to the page; a header for links and APIs, `Authorization: Bearer` unless another is named, a variable
   for commands, `API_KEY` unless another is named; NAME=value pairs typed before a command are sealed too and shown as names only).
   The MCP client is `src/mcp.py`, no new packages: JSON-RPC 2.0 with `initialize`, `notifications/initialized`, `tools/list`
   (paged) and `tools/call`, over stdio for commands and streamable HTTP for links (JSON or SSE answers, the session id sent back,
   a server `ping` answered, a forgotten session started again once, no redirects followed, 4 MB a message, 200 tools). A link
   or an API is contacted through the network guard with its own address counted as turned on and logged as `connection:<name>`;
   an API check counts any answer but 401 and 403. A command is never run through a shell (pipes, `;`, `&&`, redirects and
   substitutions are refused), and adding one shows exactly what runs (the program found on PATH, its arguments, the variable
   names) and needs Run and add. It runs as a helper process in a folder of its own (`<data>/connections/<id>/`), from an
   environment with only what finds programs and caches (no keys), behind an egress proxy of its own (`helper:<name>` in the log,
   loopback included, metadata addresses refused), started on demand, stopped after 5 minutes idle, when turned off, removed, or
   when the app stops. The list shows kind, where, the tool count, status (Connected, Needs a key, Failed with the reason), the
   tools with "Reads only" (expandable), a key form, Check again, Remove and a switch; `connections` is a live topic. Chat gets
   the tools of enabled connections (not ones that need a key) as `<connection>__<tool>`, wire-safe, at most 64 characters; an API
   gets one tool, `<connection>_request` (method, path, query, body), kept under its base address (no other host, no `..`, no
   redirects followed, 1 MB read, the key added server-side). `decide()`: in Auto an MCP tool marked `readOnlyHint` and an API
   GET run, everything else shows the OK card (tool, connection and arguments); Ask first asks for all. Agents have the ability
   Use connections with a switch per connection (`agents.connections_json`, left out of exports); an unattended run that needs
   an OK waits under Needs you. **Skills** (`src/skills.py`, `routes/skill_routes.py`, `views/skills.js`): folders with `SKILL.md`
   in `<data>/skills/<name>/`; on and off and where each came from are preferences. Install from a GitHub link (a repository, a
   folder, a SKILL.md, also raw.githubusercontent.com; a repository with several skills offers a choice) through the guard,
   logged as `skill`, from a folder on this computer, or a zip file. Every path is checked (no absolute paths, `..`, drive letters
   or backslashes; links and hidden files left out), with 60 files, 500 KB a file and 3 MB in all, a zip up to 20 MB; the sizes
   GitHub lists are checked before anything is fetched and each download is capped. What was found is staged and shown (name,
   description, files, scripts, what was left out, Replace when the name is taken); Install installs exactly that. The list has
   View (the instructions and files), Remove and a switch; `skills` is a live topic. Chat's system prompt lists enabled skills
   by name and description; `skill_read` loads a SKILL.md and its file list, or one file, inside the skill only; a skill's scripts
   run only through `run_python` with `skill_files`. A GitHub skill link in a chat message gets a "Learn this skill" card that shows
   the skill before Install. Agents: Use skills, and New agent, From a skill (an agent that loads the skill first).
   `ATHENA_LITE_GITHUB_API` and `ATHENA_LITE_GITHUB_RAW` point installs at a stand-in (`tests/fake_github.py`).
   **The rest:** the nav is Models, Mail, Calendar, Connections, Skills, Privacy, General, each with a one-line lede; Privacy
   names connection, helper program, skill, update, mail image and Python image traffic; on a narrow window the sections move
   above the page; the knowledge graph row keeps its status line, and choices no longer wrap. Stand-ins for trying it:
   `tests/fake_mcp_server.py` (stdio, or `--http PORT`), `tests/fake_api_server.py`, `tests/fake_github.py`, and the stand-in
   model's new words (`use the connection`, `add a note`, `call the api`, `use the skill`, `fetch a page`).
8. **Claude Desktop.** Built. **The server** (`src/claudeserver.py`, `routes/claude_routes.py`): `POST /mcp` (outside `/api`),
   streamable HTTP, stateless, plain JSON answers, JSON-RPC 2.0 with `initialize` (2025-11-25, 2025-06-18, 2025-03-26 and
   2024-11-05; anything else gets 2025-06-18), `ping`, `tools/list` and `tools/call`; notifications get 202, batches are taken,
   `GET` and `DELETE` get 405. Every answer carries `X-Athena-Lite: mcp`. While the connector is off (the `claudeDesktopOn`
   preference, off until Install, Download or the config file turns it on) every request gets 403. Every request needs the key in
   `<data>/claude-desktop.key` (random, 0600) as a bearer token, compared with `hmac.compare_digest`; without it 401. Reset key
   writes a new one, so the old one stops at once, and removes the built files that held it. The middleware's host and origin
   checks apply as everywhere. Each request is logged as its time and tool or method name only (table `claude_requests`, the last
   200; refusals as `(turned off)` or `(wrong key)`), for the status line. **The tools**, fixed in `TOOL_NAMES` and pinned by a
   test: `list_agents`, `read_agent`, `create_agent`, `edit_agent`, `list_workflows`, `read_workflow`, `create_workflow`,
   `edit_workflow`, `list_schedules`, `read_schedule`, `create_schedule`, `edit_schedule`, `list_apps`, `read_app`, `create_app`,
   `edit_app`. Reading gives definitions only, through serializers that name each field: an agent's name, description,
   instructions, abilities, mode, where results go (kind and Vault folder) and its model's name, never its folders, mail
   recipients, connections, the model's server or its runs; a workflow's graph and problems; a schedule's target, trigger, cron,
   words, task and output, never its last status; an app's name, kind, description and page, never its records or data file.
   Unknown fields are refused, so Claude cannot set `enabled`, folders, recipients, connections or a model. The initialize
   instructions carry the app kit guide (from `src/prompts/apps.md`), and pages go through the app maker's check
   (`apppage.clean_page`). A test seeds a marker in mail, calendar, chats, Vault files, app records and data files, connections,
   model servers, keys, preferences, skills' files, agent folders and recipients, run tasks, errors, results and steps, and a
   schedule's last status, calls every tool with good, bad and probing arguments, and finds none of them in any answer or error.
   **Proposals** (`src/proposals.py`, table `claude_proposals`): a new agent, workflow or schedule is made switched off with a
   pending `create` proposal; it cannot run (runs refuse what is off, a workflow on an agent that is off has a problem, the
   worker skips a schedule that is off) and Claude has no tool that runs anything. Claude may change it again before it is on.
   A change to an existing one is a pending `edit` proposal holding the checked fields; the live item does not change, and a
   second change merges into it. A new app exists only as a proposal (`proposed:<id>`, which `read_app` and `edit_app` take)
   until the person adds it; an app change becomes a new version (note "Before Claude's change", so Undo works) only when
   applied. At most 100 wait at once. Switching a new item on anywhere counts as Turn on; deleting it ends the proposal. Needs
   you on Home (`views/proposals.js`, from `proposals.views()` in `GET /api/home`) shows them first: a new item in words (what it
   does, can use, mode, results; steps, links and Python; when, works on; kind and page), a change as each changed field now and
   after (long values folded with Show all), notes such as what stops it from running, and Turn on / Keep off, Add the app /
   Discard or Apply / Discard, with a link to the item. The library and the Schedule card mark them "Proposed by Claude".
   **The extension** (`src/claudeext.py`, `src/claude/relay.js`): `<data>/claude-desktop/athena-lite.mcpb`, a zip with
   `manifest.json` (MCPB manifest 0.3: name, display name, version, description, author, licence, icon, `server` with
   `type: node`, `entry_point: server/relay.js`, `mcp_config` running `node ${__dirname}/server/relay.js` with
   `ATHENA_LITE_URL` and `ATHENA_LITE_KEY` in `env`, the 16 tools, platforms), the relay and the icon, plus the same files
   unpacked in `extension/` for the config-file way. The relay uses Node built-ins only (`fs`, `http`, `path`), reads MCP lines
   on stdin and posts each to the loopback URL with the key (any other host is refused). When Athena Lite is not running, or
   another program answers on its port (no `X-Athena-Lite` header), or the key or switch refuses, it answers by itself:
   `initialize` works, `tools/list` gives the tools from the manifest, and each call is an error result that says why; once
   Athena Lite answers again it sends `notifications/tools/list_changed`. **Settings, Claude Desktop** (`views/claude.js`,
   after Skills): the status (on or off, extension built, the last request in words, changes waiting with Open Needs you), a
   switch, Install in Claude Desktop (builds and opens the file with `open`, `os.startfile` or `xdg-open`; tests replace
   `claudeext.opener`), Download the extension, Use the config file instead (the `claude_desktop_config.json` lines and where
   the file is, with Copy; the file itself is never read or written), Claude can, Claude never sees, and the key with Reset key.
   Tests: `tests/test_claude.py`, `tests/test_claude_relay.py` (the real Node relay as a stdio server, driven by `src/mcp.py`,
   against the app on a free port, and with nothing, another program, an old key or the switch off on that port) and
   `tests/claude.test.mjs`. Not done here: Claude Desktop's own install dialog was not driven (the `.mcpb` was not opened on this
   computer), and a preview of a proposed app page before adding it.
9. **Release.** Built. **The desktop app** (`desktop/`): a Tauri 2 shell (`desktop/src-tauri`, Rust, app id
   `app.athenalite.desktop`, core default permissions only, macOS entitlements each with its reason) starts the
   frozen backend from its resources with `ATHENA_LITE_DESKTOP=1`, its stdin a pipe it holds and never writes, reads
   the one stdout line `ATHENA_LITE_READY {"port": N, "pid": P}` and opens a window on `http://127.0.0.1:N/`. The
   window stays on that address: other web links, `target="_blank"` and `window.open` go to the system browser,
   `mailto:` to the mail app and `obsidian:` to Obsidian; downloads land in Downloads and are shown. Quitting (the
   window, Cmd+Q, or SIGTERM, SIGINT or SIGHUP) closes the backend's stdin, waits 8 s, then signals and kills; when
   the shell dies any other way, the closed pipe stops the backend too. A backend that stops by itself shows an
   error and quits. One window at a time (a second start brings it forward). The shell logs to `<data>/logs/shell.log`
   (start, port, page loads by address, stop; one older file kept). **Desktop mode** (`src/desktop.py`, used by
   `app.py`): the usual port when free, else any free one (the page's own settings live per address in the webview,
   and the Claude Desktop extension keeps its address), the ready line and nothing else on stdout, no browser, a log
   in `<data>/logs/backend.log` (three older kept), and stop on stdin EOF (only when stdin is a pipe). Every start,
   from source too, holds a lock in the data folder (`athena-lite.lock`, released by the system however the process
   ends) and writes `running.json`; a second start on the same folder opens the first (`ATHENA_LITE_RUNNING
   {"port": N}` for the shell, the browser from source), so schedules never run twice. **The backend**:
   `desktop/athena-lite.spec` (PyInstaller, one folder) from `desktop/backend.py`, which also stands in for `python`
   (`-I script.py`, `-m module`, `-c code`) because the sandbox and Graphify start `sys.executable`; it bundles static
   files, prompts, the app kit and templates, the Claude Desktop relay, Graphify with its grammars and model clients,
   the office packages and the standard library for scripts, UTF-8 mode on. `desktop/build.sh` freezes it, stages it
   as a Tauri resource, runs `tauri build` with the version from `core/config.py`, and on macOS copies the backend in
   again with its folder links, signs the bundle ad hoc and makes the `.dmg` with `hdiutil`.
   `desktop/smoke_backend.py` checks a frozen backend with scratch folders: script mode, Graphify on a small vault,
   the ready line, `/api/health`, the page, a second start, and stopping on stdin close. **Updates in the desktop
   app**: `updates.check` asks GitHub for the latest release of `twrds/AthenaLite` instead of comparing commits
   (same guard, log and daily switch); a newer one shows "Version x.y.z is available." and, since stage 12, Update,
   which installs it in place (see stage 12); a copy that cannot update itself shows Download the new version (the
   release page, a link made from the tag, never taken from the answer). **Icons**:
   the vector mark and `tools/make_icons.py` (Pillow and `iconutil` only). **Release workflow**
   (`.github/workflows/release.yml`): only on `v*` tags; the tag must match `core/config.py`; tests on three systems;
   then macOS (Apple silicon) `.dmg`, Windows `-setup.exe` and `.msi`, Linux `.AppImage`, `.deb` and `.rpm`, each
   backend smoke-tested before packaging; optional macOS signing and notarization and Windows signing that run only
   when their secrets exist; a draft release with `SHA256SUMS.txt`. Install guide: `docs/INSTALL.md`. Not verified
   here: the Windows and Linux builds and the workflow itself (it runs on a tag), signing, Gatekeeper and SmartScreen
   on a downloaded copy, and clicking the window's close button (quitting was tested with SIGTERM, which takes the
   same path).
10. **Memory, and Apps without the side list.** Built. The plan and its decisions are in
   [`PLAN-memory.md`](PLAN-memory.md), mockups in [`mockups/stage10.html`](mockups/stage10.html). **The files**
   (`src/memory.py`): `Vault/Memory/About me.md`, `Terms.md` and `Notes.md`, one fact per line, plus `Removed.md`
   and an agent's own `Memory/Agents/<name>.md`; lines written by hand (and front matter, headings, quotes,
   comments) are kept as they are; `memory-index.json` in the data folder keeps where a line came from and how often
   it was used. **Reading**: About me up to 1,500 characters, Terms whole up to 40 terms and 2,000 characters and
   then by the words of the message (up to 15), Notes by shared words with rare words counting more (up to 6, 1,800
   characters, whole lines), all in the system prompt, labelled as facts and not instructions. **Checks** on every
   line: orders, secrets (keys, passwords, card numbers by Luhn, IBANs), six words in a row copied from a tool result
   or an attached or mentioned file or mail, near repeats (they replace the old line, which goes to Removed), sizes.
   **Chat**: `memory_search`, `memory_save` and `memory_forget` (they never ask), "Used memory" and "Saved to memory"
   under the answer with Undo (`POST /api/memory/undo`), "Don't use memory in this chat". **Learning**
   (`src/memorylearn.py`): a word pass after every message, and a review every 6 of the person's messages on the
   chat's own model, reading only their typed words; lines learned after the answer reach the page on the live topic
   `memory`. **Agents**: "Uses your memory" (on) and "Learns from its runs" (off); an agent writes only its own file,
   with a reflection after a run that went well, shown in the run with Undo; its notes follow a rename. **Settings,
   Memory**: the two switches (how often a chat is reviewed is advanced), About you, Terms (with import from pasted
   lines, CSV or Excel, after a preview), Notes and Removed with Restore. **Welcome**: an optional "About your work"
   box. **Apps**: the cards page is the home, "New app" sits at its top right, and an open app has the whole width
   with a back arrow first. Claude Desktop never sees memory (a test checks its tool list). Not verified here: the
   review pass and the reflection on a real model (the model server was down; both were tested with a stand-in).
11. **Skills from chat, looking at pages, chat titles.** Built. **Skills**: two chat tools on top of `src/skills.py`.
   `skill_browse` lists what a GitHub link holds (one skill, or a folder or repository of many, up to 40), with each
   skill's name and description read from its SKILL.md, its size, whether it has scripts and whether it is installed;
   it runs in Auto and asks in Ask first. `skill_install` installs the skills named (each with a short reason, up to
   20) after one OK card that lists them, where they come from, which ones replace a skill you have, and that scripts
   run only in the sandbox; it asks in every mode, agents never get either tool, and a skill installed in a turn can
   be read in that turn. The "Learn this skill" card under a message hides once the answer uses these tools (steps
   carry their tool's name). **Looking at pages** (`src/pageview.py`): `look_at` shows the model up to 4 PDF pages,
   or an image file, as JPEG pictures at most 1,600 px on the long side, drawn with PDFium (pypdfium2, shipped).
   Reading a PDF for the model names the pages with drawings, charts or images (images, or 25 or more painted
   shapes, counted by pypdf while it reads the text; the search index skips this), and a scan says to look at its
   pages. PDFium is used only to draw pages, one thread at a time (it is not thread-safe: calling it from the
   indexer and a request at once crashed the Linux test run). Pictures go to the model in each server's own form (after the tool results as one user
   message for OpenAI-style servers, inside the tool result for Anthropic, in the images field for Ollama); only the
   newest pictures are sent again, and pictures are never saved. A model that refuses a picture gets the turn again
   without it, the chat says it can't see images, and it is not offered `look_at` again (preference `noVision`).
   An image attached in chat points the model to `look_at`. **Titles**: after the first answer, the chat's own model
   writes a 3 to 6 word title in the background (the first line stands in until then); a chat renamed meanwhile, an
   answer that is not a title, and agent runs keep their name; the rail and the chat header change live. Not verified
   here: a real vision model (the model server was down), and the frozen desktop backend with PDFium (the spec
   collects it; the app was not rebuilt).

12. **Long answers and updates that install themselves.** Built. **Answers**: chat no longer caps an answer at
   4,096 tokens (a thinking model used that up before it finished): OpenAI-style servers and Ollama get no cap and
   let the model write what fits its context, Anthropic gets 32,000 and less for the older models that refuse it,
   and an answer that still stops at a length limit says so ("The answer was cut off: ... ran out of room.").
   Titles, memory reviews and app making keep their own small caps. **Updates in the desktop app**: Update asks the
   window to install the new version (`ATHENA_LITE_UPDATE {}` on the backend's stdout); its updater
   (tauri-plugin-updater) reads the release's `latest.json`, downloads the file for this system, checks it against
   the public key in `tauri.conf.json`, stops the backend, installs and starts again, and writes
   `ATHENA_LITE_UPDATE_STATE` lines (downloading with a percent, installing, none, failed) to the backend's stdin,
   which the page shows. The backend checks the updater's addresses against the network guard and lists the
   download in Privacy before it asks. macOS and Windows update themselves, and Linux as an AppImage; a .deb or .rpm
   gets the download link. **Releases**: `desktop/updater_files.py` packs the app (macOS) or takes the installer
   (Windows .exe and .msi, Linux AppImage) after all code signing, signs it with the updater key from the
   TAURI_SIGNING_PRIVATE_KEY secret, and the release job merges each system's piece into `latest.json`. Without the
   secret a release simply has no updates. The private key and its password live only in the maintainer's hands
   and in GitHub secrets; losing them means installed apps cannot take updates and need one manual install. Not
   verified here: a full update on a published release (it needs the secret and a tag), and the Windows and Linux
   installers taking an update.

13. **Apps built from any chat, the app chat, Notes, and the model menu.** Built (plan and mockups in
   [`PLAN-stage13.md`](PLAN-stage13.md)). **Apps from chat**: `src/apptools.py` gives every chat `app_guide`,
   `app_create`, `app_page_read`, `app_page_write`, `app_page_edit` (find-and-replace edits, all or nothing) and
   `app_data_write` (data files in `Vault/Apps/<app>/_data/`, read by the page with `athena.data(name)`, at most 5,000
   rows and 2 MB each). A change sends only what changes, and data lives in data files, so a page no longer grows
   until the model runs out of room; if it still does, the message says so and nothing is saved. Every page change
   of one answer shares one version (its key is the answer's), so Undo this change takes the whole answer back.
   The separate app maker (`src/appmake.py`) is gone. **The app chat**: the chat docked beside an app is the normal
   chat (`renderChat(..., {docked: true})`), with `ChatSession.app_id`; it shows in Recent with the app's name and in
   Chat with a chip. A chat with no app belongs to the first app it makes or changes. Before each turn the model is
   told the app's name, data files, collections, page size and the errors the open page reported
   (`src/appchat.py`). Describe your own makes an empty app and opens it with the description sent. **Notes**:
   a Notes area for `.md` files in `Vault/Notes`, folders, pinning, search, a ProseMirror editor saved as
   markdown, and chat tools `notes_search`, `note_read` and `note_write`; the Notes template leaves New app.
   **Model menu** (`static/js/modelmenu.js`): Recent, then providers with their model counts, then one provider's
   models with a filter past 12; the same menu in Chat, the app chat, New app and an agent's model. **Fixes**: a
   path given as `Vault/...` means the Vault itself.

   **0.3.1**: a tokens generated counter above the requests line in the sidebar (`src/tokencount.py`,
   `static/js/odometer.js`): every answer is counted where models answer (`providers.stream_chat`), exact when the
   server gives its count (OpenAI-style servers are asked with `stream_options`, and asked again without it if they
   refuse) and about 4 characters a token when it does not; the number rolls up digit by digit while an answer
   streams, and its hover card shows today, the last 7 days and all time, kept on this computer only. A gear for the
   Settings icon. Excel files without styles no longer print openpyxl's notes on the console.

   **0.3.2**: long chats fit in the model's room (`src/contextfit.py`). A chat used to send its last 60 messages
   whatever their size, so a long one ran past the context of a local model and the answer was cut off. Now the room
   is asked of the server (LM Studio's loaded context, vLLM's `max_model_len`, llama.cpp's `/props`, Ollama's
   `num_ctx`, known sizes for cloud services), and a request that no longer fits, with a quarter kept for the answer,
   shrinks its older turns first (a page written earlier, long tool results, and files and pages sent before become a
   short line). If that is not enough, the model summarizes the oldest turns; the summary is saved with the chat
   (`ChatSession.summary`, `summary_upto`) and extended later, and the answer shows "Summarized earlier messages to make
   room". An answer cut off at the end of the room, or a request the server refuses as too long, is asked once more
   with more room for the answer (the page drops the first try); after that the note names the room in tokens.

   **0.3.3**: the chat box is the Notes editor (`static/js/composerbox.js`), so lists, tables and code blocks look
   formatted while a message is written, and it sends the same markdown. Enter sends; Shift+Enter is the next list
   item (an empty one ends the list), a new line in code, or a new paragraph; `- `, `1. `, `> ` and three backticks work
   as in Notes. A pasted table (Excel, Numbers, Sheets, a web page, or tab-separated text) becomes a table, and code a
   code block with its language; code over 150 lines or a table over 50 rows goes as a file in Vault/Attachments, and a
   pasted picture or file is attached. Sent messages show formatted (never as answer cards). The model can check the
   installed skills with `skill_list` (on or off, where from, when), the instructions say how many are installed and
   how many are off, and they list a skill installed mid-answer at once. The "Learn this skill" card under a chat
   message is gone: the model installs from a link, and Settings, Skills has its own box. The mockup is
   `docs/mockups/composer.html`.

   **0.3.4**: spreadsheets no longer fill the model's room. Excel keeps 15 to 17 digits behind a cell that shows two,
   the reader wrote them all, and Qwen and Llama tokenizers count every digit, so a 240-row allocation sheet came to
   about 58,000 tokens. Numbers are now read rounded (`office.number_text`): 2 decimals from 1 up, 4 significant digits
   below 1, more when the cell's format shows more, and percent formats as percents; a CSV value with five or more
   decimals is rounded the same way. For a model, a sheet or CSV over 200 rows shows its first 20 with the count, and
   `read_file` takes `rows` ("21-120", at most 200) and `sheet` to read another stretch; the note points to
   `run_python` for work over every row. Search, previews and mail keep reading the whole table. The context estimate
   (`contextfit.text_cost`) counts each digit as a token, so a table of numbers is no longer guessed at a third of
   its size.

   **0.3.5: tool areas** (`src/toolareas.py`). Every message carried all 46 tool definitions, about 8,400 tokens,
   plus every tool of every connection. Chat now carries a core set, about 3,100 tokens: web_search, web_fetch,
   list_files, search_files, vault_search, read_file, look_at, write_file, edit_file, run_python, the skill tools, the
   memory tools and `open_tools`. The rest waits in areas: documents (Word, Excel and PowerPoint, move_to_trash),
   notes (notes_search, note_read, note_write, note_links, graph_query), mail and calendar (once set up), apps (the app
   builder), and each connection on its own. An area opens for the rest of the chat when the message has one of its
   words ("excel", "slides", "notes", "email", "meeting", "dashboard", a connection's name) or names one of its tools,
   when the model calls one of its tools by name (it opens, then the call runs), or when the model calls
   `open_tools`, whose description lists the closed areas. Open areas are kept on the chat
   (`ChatSession.open_areas_json`), so the list only grows and a server's prompt cache is rebuilt once per opening. The
   instructions say, in the same words every time, that some tools are put away and `open_tools` gets them. Agent runs
   name their own tools and get no areas; the chat beside an app starts with apps open.

   **0.3.6**: an answer takes as many rounds of steps as it needs. The fixed limit of 16 is gone from chat; an answer
   stops when the model is done, when the person presses Stop, or when it is stuck (`chat.Stuck`): the same call (tool
   and arguments) a third time, 5 failed steps in a row, or the same result 4 times from a read, a web step or a
   failure (a write that says "Saved." each time is progress). Agent runs, which may have nobody watching, also stop
   after 150 rounds. A long answer fits the model's room: once its steps are most of the request, those before the
   newest 3 rounds keep 400 characters of each result, and when the answer alone is still too much its oldest steps
   are summarized by the model into notes under the message (`contextfit.WORK_PROMPT`, shown as a step; a newer note
   replaces the older one).

   **0.3.7**: big work in parts. One step had to hold a whole app page, file or sheet, and Claude was asked for at most
   32,000 tokens (thinking included); it now asks for 128,000, then 64,000, 32,000, 8,192 and 4,096 for older models.
   A cut-off is measured with the step being written and the server's own count, so the notice says rightly whether
   the room filled or the most a model writes at a time was reached. An answer cut off goes on: the model is told the
   step was too long and to do it in smaller parts (`chat._parts_note`, a step in the chat), at most twice, then the
   notice. A model with a room of 128k or less is told with the message how much one step holds (`chat.step_line`),
   so it plans parts from the start. `write_file` takes `append`; the instructions send work over many rows to
   `run_python` and long files, sheets, documents and decks into parts, and the app guide builds a big app as a small
   working page and then one `app_page_edit` per feature. Updates: the app's own Git calls trust its folder
   (`-c safe.directory`), so Git no longer refuses a copy Windows lists as another account's; when Git still
   refuses, Settings says what Git said and the one command that fixes it, instead of "not installed with Git".

   **0.3.8**: a local model's chat stays small, and the person sets how much a model thinks.
   - Context: a model on the person's own server re-reads the whole request whenever its start changes, at a few
     hundred tokens a second. Past 60% of its room the request is made smaller, down to 35%
     (`contextfit.COMPACT_AT`, `COMPACT_TO`, `marks`), and then grows again untouched, so the server's cache works
     between the two; cloud models keep the room up to the answer's share. The estimate is corrected by what the
     server counted (`contextfit.calibrate`, `ratio`). On a local model a step result over 12,000 characters goes as
     its first 6,000 and where the rest is; `result_read` reads more, and the whole result stays with the chat.
   - Reasoning (`src/reasoning.py`, `static/js/reasoning.js`, mockup `docs/mockups/reasoning.html`, option A): a pill
     beside the model shows only what the model takes: Auto, Off, Low, Medium, High for models with levels (Claude,
     GPT-5, Gemini, gpt-oss), Auto, Off, On for models that switch (Qwen3, DeepSeek R1 and others), nothing for the
     rest. Auto sends nothing. The choice is kept per model (`reasoningChoice`). Claude gets `output_config.effort`
     (Off: Sonnet 5.5 thinks only between steps, Opus 5.5 gets its least); llama.cpp, vLLM and LM Studio get
     `chat_template_kwargs.enable_thinking` (and `reasoning_effort` for levels); Ollama gets `think`. A server that
     refuses the setting is asked again without it, the chat says so once, and the pill hides for that model
     (`noReasoning`).
   - The chat box: a new chat starts on the model used last (the Settings default until one was used), and a new
     chat's text, attachments, mentions, model, web and permission setting stay as they were left until it is sent.

   **0.3.10**: Claude Desktop runs what it builds, and Python steps read the Vault.
   - Running (`claudeserver.RUNS_PREF`, on by default, switched off in Settings, Claude Desktop, advanced): Claude's
     agents and workflows are made on and its changes to them apply at once. `run_agent`, `run_workflow`, `list_runs`,
     `read_run` (with `wait` up to 60 seconds) and `stop_run`. A run Claude starts is unattended (`started_by` claude):
     an OK waits under Needs you, its Python runs in Docker when ready, and Home says "started by Claude". read_run
     gives each step's status, a failed tool's result, a Python step's exit code and error output, the answer and the
     files. Off: everything is as before, and the run tools are not offered.
   - The server's instructions carry a workflow guide: agent steps and their inserts, and what a Python step finds
     (the run folder, workflow.json, vault/), what it can import where it runs, and how it fails.
   - Python steps list `vaultFiles` (Vault folders or files, at most 20). They are copied in read-only under
     `vault/<path>`; a script there is imported with `sys.path.insert(0, "vault/Scripts")`. Changes to the copies
     are not saved, hidden files and links out of the Vault stay out, and a missing one fails the step. The editor has
     a Vault files box on the step.

   **0.7.0**: the phone (plan `docs/PLAN-project-athena.md`, part 3, stages 5 and 6).
   - The same address picks a phone layout under 720 px (`static/js/phone/shell.js`, `static/css/phone.css`, only
     under `.phone`): a bar at the bottom with Chat, Notes, Vault and Apps, and More with Full version and Sign out.
     Full version is kept on the device (`athena-lite-layout` in its storage) until Phone version switches back.
   - Each area is the desktop's own view laid out for a phone; only the chat list is the phone's own
     (`phone/chats.js`, with search). A chat, a note, a file and an app open full screen with a way back. Mail,
     Calendar, Agents, Workflows and Settings say they are in the full version.
   - Touch targets of 44 px, 16 px field text (no zoom on iOS), the notch and home bar kept clear, a home screen icon
     (`/manifest.webmanifest`, standalone). The Vault takes files from the phone (`POST /api/vault/upload`, 50 MB,
     a taken name gets a number).
   - Apps on a phone: the guide has an "On a phone" section, the kit has `cols` and a phone block under 600 px
     (one column, 44 px controls, 16 px fields). `apppage.phone_check` names what breaks a page on a phone (fixed
     widths over 420 px, fixed grid columns, controls shown only on hover, tables without `table-wrap`); saving a
     page tells the model ("On a phone: ... Fix with app_page_edit"). Apps marks a page that passes "Fits a
     phone", and on a phone one that does not says "Made for a larger screen".

   **0.6.0**: one copy, reached from every device (plan `docs/PLAN-project-athena.md`, part 2, stages 2 to 4).
   - Keep running in the background (`src/background.py`): closing the window keeps the server running with a menu
     bar or tray icon (Open, Quit); open at login starts it hidden (a LaunchAgent on macOS, the Run key on Windows,
     autostart on Linux). The backend tells the shell with an `ATHENA_LITE_BACKGROUND` line. Turning remote access
     on turns keep running on.
   - Remote access (`src/remote.py`, Settings, Other devices): the app stays on 127.0.0.1 and `tailscale serve`
     forwards the tailnet to it (HTTPS with Tailscale, plain HTTP on the tailnet with Headscale). The page checks
     each step (installed, signed in, a name, certificates), shows the address with a QR code, and turns serve off
     again. Only this computer's tailnet names are accepted as a Host.
   - Device sign-in (`src/devices.py`): Add a device on the computer shows a 6-digit code for 2 minutes (5 tries,
     20 in 10 minutes); the device gets a key in an HttpOnly SameSite=Strict cookie (Secure on HTTPS). Only its hash
     is stored. The computer itself never needs a code. Devices are listed with when they were last seen, and Remove
     ends their key and their live stream at once. Each sign-in is in the Privacy log.
   - Another device sees everything but cannot change what belongs to the computer (`core/middleware.py`
     `remote_gate`, 403 `host-only`): model servers, remote access and devices, connections, Claude Desktop, setup,
     updates, the network policy and Docker. The MCP relay and the Claude extension routes are never reachable from
     another device. Files open as downloads there, and updates are installed on the computer.

   **0.5.0**: Athena Lite is now Project Athena (plan `docs/PLAN-project-athena.md`, part 1, choices 1A to 4A).
   - Every name a person or a model sees, the installers (`Project-Athena_x.y.z_...`), the desktop app's name and
     binary, the backend (`project-athena-backend`), the Claude Desktop extension (`project-athena.mcpb`), the
     Python image (`project-athena-python:1`; the old one is removed once the new one is built) and the GitHub repo
     (`twrds/ProjectAthena`, where the updater now looks; GitHub sends the old address on).
   - Kept, so nothing breaks: the app identifier `app.athenalite.desktop`, the database file name, the page's saved
     settings, the relay's `X-Athena-Lite` header and settings (extensions already installed keep working), and
     internal names. `tests/test_rename.py` checks the old name is gone from everything else.
   - Settings in the environment are `PROJECT_ATHENA_*` (DATA_DIR, PORT, DOCKER); the `ATHENA_LITE_*` names are
     still read when a new one is not set (`config.env`).
   - The data folder moves from `Athena Lite` (`athena-lite` on Linux) to `Project Athena` (`project-athena`) on
     the first start, only when the old one has a database and the new one has none. What the desktop app already
     wrote in the new one (its log) stays; the old folder goes once empty.
   - Agent and workflow files say `project-athena-agent` and `project-athena-workflow`; the old formats still import.

   **0.4.5**: Docker for everything (plan `docs/PLAN-docker.md`, choices 1A to 4A).
   - Fix: the desktop app on a Mac said to install Docker while Docker Desktop ran. An app opened from the Finder or
     Dock gets a PATH without `/usr/local/bin` or `/opt/homebrew/bin`. `dockerbox.find` also looks where Docker is
     usually installed, and Docker's calls run with those folders on PATH.
   - Settings, General says which it is: not installed (Get Docker), installed but not running (Check again), or
     running with its version. Get the image builds `athena-lite-python:1` (python:3.12-slim with the packages the
     contained Python has), and Run Python in Docker (on by default) sends all Python there: chat, agents, workflow
     steps, schedules and Claude's runs.
   - `docker_run` (src/dockertools.py) builds and tests code: commands in any image, on a Vault folder or a folder of
     the chat or agent, used in place, never the Vault itself. 4 GB, 4 CPUs, 10 minutes by default (up to 30), the
     person's user, caches per image. The internet is off unless asked for: chat asks; an agent's Internet in Docker
     says Ask, Allow or Never; a strict network in Privacy never gives it. Fetching an image counts as the internet.
     Both show in Settings, Privacy as Docker.
   - Chat offers it in a docker tool area while Docker answers; agents get it with Run code in Docker.

   **0.4.4**: Settings, Models (plan `docs/PLAN-models-settings.md`, mockup `docs/mockups/models-settings.html`).
   - Default model and Model servers are separate: Change only picks a model, and Model servers ends with its own Add
     a model server row. Each server row shows how many models it has.
   - The address start is a choice: http:// (picked), https:// or Custom for the whole address. Pasting a full
     address moves its start into the choice. First run gets the same form.
   - A new server's model becomes the default only when there is none yet; otherwise its row offers Use as default,
     Choose one, or a box for the model's name when the server lists none.

   **0.4.3**: a workflow file brings what the workflow needs (`src/workflowfiles.py`, plan
   `docs/PLAN-workflow-import.md`).
   - Export (file version 2) carries the Vault folders the workflow names (a Python step's Vault files, an agent's
     results folder) and its scripts: files a step names and the `.py` files in folders it names, text only, 1 MB
     each, 5 MB and 50 in all. Data files stay out; their folder travels. Version 1 files still import.
   - Import shows a check screen first: the agents it makes or uses, the folders and scripts it adds. A folder that
     already holds some of its scripts with other text gets Keep both (a copy such as `Scripts 2`, and the steps'
     Vault files and `vault/Scripts` in their code pointed at it), Replace or Use mine. An agent the file names but
     does not carry is made plain and flagged. The editor shows what was made, once.
   - Claude Desktop (Decision 13): `export_workflow` and `check_workflow_import`, 18 tools. export_workflow is the
     one tool that gives Vault content, the scripts a workflow names, and never the model's server. Settings,
     Claude Desktop says so. Importing stays with the person.
   - New agent no longer lists every skill ("From a skill"); agents get skills with Use skills.

   **0.4.2**: workflows in chat (plan `docs/PLAN-workflow-chat.md`, mockup `docs/mockups/workflow-chat.html`,
   choices 1A to 4A).
   - Fix: a step's agent text showed twice ("start start by by") when the run page refreshed while the step's card was
     still loading. `runThread` reuses a load under way and closes its old stream before it opens one.
   - @ lists workflows (`chatrefs` kind "workflow"). One that is off or has a step to fix is greyed with the reason;
     one workflow per message. A message that names one runs it at once with the message as its request, started by
     the person, without the chat's model (none needs to be chosen). `WorkflowRun.chat_id` links the run to the chat,
     and the run page links back.
   - The answer is the run as a card: the run page's canvas and step card (`static/js/views/flowrun.js`, shared with
     the run page), live, with Stop, Run again and Open. The start and finish animate only when seen live; reduced
     motion fades.
   - The next message's model reads the run as text: its status, its answer (cut at 6,000 characters) and its files.
     Deleting the chat keeps the run and its folder.

   **0.4.1**: `web_download`, a file from a link saved in the Vault (`chattools.web_download`, `reader.fetch_file`).
   - Fetched through the network guard like `web_fetch`, any type, up to 100 MB. A path is the file; a folder (ending
     in /) keeps the server's name (Content-Disposition, else the address) with " 2" when taken. It follows the write
     rules: Ask mode asks "Download a file to ...?", outside the Vault asks, read-only and Obsidian's folders refuse.
   - Not saved: the `mailsave.RISKY` endings (checked before anything is fetched), and a web page where a file was
     expected (a sign-in page, or a link that ran out).
   - In chat it comes with the web (choice A), in a tool area of its own ("downloads", opened by download, link or
     url) so the core tools stay under 3,500 tokens. `web_fetch` on a file and `run_python` both point to it.
   - Agents: a new ability "Download files". "Search the web" needs it, so Web turns it on and greys it out; on its
     own it gives `web_download` and no searching or reading pages. Saving needs Write in the Vault or a folder.

   **0.4.0**: helpers, work handed to a fresh, small context (`src/helpers.py`, plan `docs/PLAN-helpers.md`, mockup
   `docs/mockups/helpers.html`, choices 1A to 4A).
   - The `helper` tool takes a self-contained `task`, optional `files` to start from and an optional `answer` shape.
     A helper is a hidden chat of kind "helper" (`ChatSession.parent_id`, deleted with its chat) run by
     `chat.run_turn`, so compaction, cut-off recovery, the stuck check, OK cards and Stop work in it. It gets the
     chat's model and reasoning choice, its tools and permissions (never wider), the open tool areas, memory to look up
     only, no answer cards (`src/prompts/helper.md`), and 40 rounds. No helper inside a helper; 8 per answer.
   - The chat reads back "Helper finished (N steps).", the answer and the files it made, or "Helper stopped:" with the
     reason and what it had so far. A long answer goes by reference like any big result. Files, sources and app
     changes show in the chat's answer; an OK the helper needs shows in the chat, and in an agent run under Needs you.
   - In the chat a helper is one step row with its steps beneath it (`parent` on each), folded into one line with a
     count when done. Agent runs and workflow agent steps get helpers too, within the agent's abilities.
   - A llama.cpp server with more than one slot (`/props` `total_slots`, `providers.slot_count`) keeps the chat in
     slot 0 and helpers in the last slot (`id_slot`), from the first helper of an answer on. Not yet checked on a
     real server.

   **0.3.9**: mail attachments go into the Vault, by the model or by a rule (`src/mailsave.py`).
   - One way to save: `mailsave.save` writes into a folder and adds " 2", " 3" when a name is taken. Mail's
     "Save to Vault" button, the chat tool and the rule all use it.
   - Chat (mail area): `mail_read` numbers the attachments, `mail_read_attachment` reads one (PDF, Word, Excel,
     PowerPoint, CSV, text; rows and sheet as in read_file), `mail_save_attachments` saves one or all into a Vault
     folder (Attachments unless named). It follows the write rules: outside the Vault asks, Obsidian's folders are
     refused. Agents with mail get the reader, and the saver too when they may write to the Vault.
   - The rule (Settings, Mail, Attachments): off, everyone, or some senders (addresses, or @domain, which takes
     subdomains too), into a Vault folder. It runs on new mail in the inbox after a sync, never on an account's
     first sync. A failure is logged and never fails the sync. Settings shows how many files were saved.
   - Never saved by the model or the rule: programs, scripts, shortcuts, disk images, web pages and Office files
     with macros (`mailsave.RISKY`), since a file the app writes has no "downloaded" mark and Windows and Office
     would open it without their warning. The rule also leaves out pictures under 30 KB (logos in signatures).
     The person can still save any file by hand in Mail.

Stages 2, 3, 4 and 6 depend only on 0 and 1 and can be built in parallel.

## Known limits

- **Microsoft accounts.** Outlook.com, Hotmail and most Microsoft 365 mailboxes only allow IMAP with
  a Microsoft sign-in, which Athena Lite does not have. Gmail works with an app password (2-step
  verification must be on).
- **Google and Outlook calendars** are read-only through their calendar link. iCloud, Fastmail,
  Nextcloud and other CalDAV servers can be edited.
- **Graphify** maps notes, headings, links and properties without a model, offline. Its "With AI"
  mode sends every note to the default model, which takes a while on a large vault; it works with
  Ollama, any OpenAI-compatible server (LM Studio, vLLM, mlx-lm) and Anthropic.
