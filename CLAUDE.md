# CLAUDE.md: Project Athena

Read `docs/PLAN.md` first: what the app is, the decisions and the stages.

## Stack

- Backend: Python 3.11+, FastAPI and uvicorn, SQLAlchemy over SQLite (WAL), httpx. Entry point
  `app.py`. `core/` holds config, database, the network guard (`egress.py`), the egress log
  (`netlog.py`), encrypted secrets and the security middleware. `src/` holds the logic, one
  concern per module. `routes/` has one router per area, mounted under `/api`.
- Frontend: vanilla ES modules in `static/js/`, no framework and no build step. One stylesheet,
  `static/css/athena.css`. `dom.js`'s `h()` builds elements, `store.js` holds shared state,
  `main.js` routes by URL hash, `views/` has one file per screen.
- Tests: pytest (`tests/test_*.py`) and jsdom page tests (`tests/*.test.mjs`).

## Commands

```bash
python3 -m venv venv && source venv/bin/activate
pip install -r requirements-dev.txt && npm ci
python app.py                       # start and open the browser (http://127.0.0.1:7300)
python app.py --no-open --port 7301 # another port, no browser
python -m pytest -q                 # backend tests
node tests/run-browser-tests.mjs    # page tests
ruff check .                        # lint
python -m core.egress               # network guard self-test
```

`python tests/fake_model_server.py` starts a stand-in model on LM Studio's port (1234), so the
chat can be tried without a real model; its docstring lists the words that trigger tool calls.

`python tests/fake_mail_server.py --imap-port 1143 --smtp-port 1025` starts a stand-in mail server
(no TLS, on this computer only); its file holds the test login. Add it in Settings, Mail with server
127.0.0.1 and TLS off.

`python tests/fake_caldav_server.py --port 5232` starts a stand-in CalDAV server with a calendar link
(no TLS, on this computer only); its file holds the test login. Add `http://127.0.0.1:5232` in
Settings, Calendar, or the link `http://127.0.0.1:5232/feeds/holidays.ics`. Calendar links and CalDAV
calendars are read again in the background (`src/calendarwork.py`); `ATHENA_LITE_CALENDAR_WORKER=0`
turns that off, and the tests set it.

`ATHENA_LITE_FAKE_OUTLOOK=1 python app.py` makes "Outlook on this PC" use the stand-in in
`tests/fake_outlook.py` (an in-memory Outlook object model with a made-up work mailbox), so that
account type can be tried on a Mac or Linux. The file is loaded by path, and only when the variable
is set. `ATHENA_LITE_FAKE_OUTLOOK=1 python -m src.outlookbridge check` shows what the bridge sees.

Updates (`src/updates.py`): the app asks GitHub's compare API once a day and pulls with
`git pull --ff-only` behind the egress proxy. After an update it exits with 75 (or 76 when
requirements.txt changed) and `Project Athena.cmd` installs packages and starts it again. Keep the
launcher's codes and `updates.RESTART*` in step (a test checks). `ATHENA_LITE_UPDATE_CHECK=0` turns
the daily check off; the tests set it.

Schedules (`src/scheduler.py`) start agents and workflows at their times, on new mail and when a run finishes; the
worker looks every 30 seconds and `ATHENA_LITE_SCHEDULER=0` turns it off (the tests set it). Their Python runs in Docker
when `docker` answers and `python:3.12-slim` is on this computer (`src/dockerbox.py`), else contained.
`tests/fake_docker.py` stands in for the `docker` command in the tests.

For a run that must not touch your real data or vaults, set `ATHENA_LITE_DATA_DIR`,
`ATHENA_LITE_OBSIDIAN_CONFIG` and `HOME` to scratch folders.

Desktop app (`desktop/`, stage 9 in the plan): `bash desktop/build.sh` freezes the backend with
PyInstaller and builds the Tauri app and installers (`PYTHON` picks a Python with requirements.txt
and pyinstaller); `python desktop/smoke_backend.py <backend>` checks a frozen backend. The backend's
desktop mode is `ATHENA_LITE_DESKTOP=1` (`src/desktop.py`): ready line on stdout, stops on stdin EOF.
Every start holds `<data>/athena-lite.lock`, so one copy runs per data folder. Icons come from
`static/img/mark.svg` through `tools/make_icons.py`.

## Rules

- **Every outbound request goes through `core/egress.py`.** New httpx clients use
  `trust_env=False` and `build_url()`. No telemetry, no analytics, no CDN, no remote fonts.
- **Licence-safe dependencies only.** No GPL or AGPL in what ships. Add every new package to
  `THIRD-PARTY-NOTICES.md`; `tests/test_licenses.py` checks.
- **Nothing private in the repo.** No real names, emails, home paths, LAN addresses or keys. Test
  data uses `.example` domains and invented names. `.private/` is git-ignored and holds local
  notes and the word list for `tests/test_public_safe.py`.
- **Every change ships with tests.** A view change gets a `.test.mjs` assertion; when copy changes,
  update the assertion to the new words.
- **Migrations are additive.** Add a nullable column; `_add_missing_columns()` adds it on start.
- **Copy:** US spelling, straight quotes, no em dashes, short. A label or one line.
- **Design:** tokens from `athena.css` only; colour literals only in the token blocks. The app is
  monochrome; `--c1` to `--c5` only inside model output (`.ai`) and app content (`.app-content`).
  Check light and dark. At least 8 px between stacked rows.
- The server only listens on 127.0.0.1 and refuses other Host names and cross-site writes.
