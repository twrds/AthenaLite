<p align="center"><img src="docs/mockups/assets/icon-light.png" width="96" alt="Project Athena"></p>

# Project Athena

An AI workspace for office work that runs on your own computer. Free and open source.

Project Athena was called Athena Lite before 0.5.0. Updating keeps everything: the data folder moves to its new
name on the first start, and agent and workflow files made before still import.

Chat with a local or cloud model, keep your files in an Obsidian vault, read your mail, keep your
calendar, and let agents and workflows do the repeat work. Every request that leaves your computer
is listed in Settings, Privacy.

> **Status:** in development, nothing released yet. Built so far: first run, the app shell,
> Chat (with files, office documents, Python, web search, answer cards, diagrams and small apps), the Vault (your
> Obsidian folder with search, links and a knowledge graph), Mail (any IMAP account, or Outlook on a
> Windows PC), Calendar (CalDAV, calendar links, a local calendar, or Outlook on a Windows PC), Agents
> and workflows with schedules, Apps (five templates, or your own described to a model, saved as files in
> your Vault), Connections (MCP servers by link or command, and REST APIs), Skills (the Agent Skills
> format, from GitHub, a folder or a zip), Claude Desktop (an extension that lets Claude build agents,
> workflows, schedules and apps, which wait for your OK), and Settings for model servers, mail, calendars,
> connections, skills, privacy, web search and appearance, and the desktop app with installers for
> macOS, Windows and Linux. See the [plan](docs/PLAN.md) and the [mockups](docs/mockups/index.html).

## What's inside

- **Chat.** Ask questions, attach files or folders, search the web. Type @ to bring in a Vault file,
  an email or another chat, and search every chat from the sidebar. Answers come with tables,
  charts and files you can open. Reads and writes Word, Excel, PowerPoint, PDF, CSV, markdown and
  code. Big pieces of work go to a helper with a fresh context, so a local model's chat stays small.
  With the web on, chat saves files from download links into the Vault. Type @ and pick a workflow
  to run it with your message as its request, and watch its steps in the chat.
- **Mail.** A normal inbox for any IMAP account. Attachments of new mail can be saved to a Vault folder
  automatically, from everyone or only the senders you list.
- **Calendar.** Your CalDAV calendars, calendar links, a local calendar, or your Outlook calendar on
  Windows. Make a meeting note in one click.
- **Agents.** Agents and workflows that run on a schedule or when you ask. You see what each one is
  doing and can stop it at any time. An agent can be allowed to download files without being
  allowed to search the web, for example to save the file a connection links to. An exported
  workflow is one file that carries its agents, Vault folders and scripts; importing it makes them,
  and asks before it changes scripts you already have.
- **Notes.** Notes as markdown files in `Vault/Notes`, with folders, pinning, search and a rich
  text editor. Obsidian sees the same files, and chat can write and find notes for you.
- **Apps.** Small apps of your own: start from Dashboard, Tasks, Tracker or Docs, or ask any chat
  to build one ("a dashboard of my sales file"). Each app has its chat beside it, which changes it
  for you; every change can be undone. An app is a folder in `Vault/Apps` with its records and data
  files, and it runs with no network access at all.
- **Vault.** Your Obsidian folder. Athena maps it with [Graphify](https://github.com/Graphify-Labs/graphify)
  so the AI can find related files. Open any note in Obsidian with one click.
- **Connections.** Paste an MCP link, an MCP command or an API address in Settings, Connections.
  Chat and agents get its tools. Tools that only read run on their own; the rest ask first.
- **Skills.** Paste a GitHub link to a skill in Settings, Skills or in chat, or install one from a
  folder or a zip file. Chat and agents follow the skills you turn on.
- **Claude Desktop.** Install a small extension and Claude can build your agents, workflows,
  schedules and apps. What it makes waits for your OK.
- **Other devices and your phone.** Reach the same Project Athena, with one chat history, from your
  laptop, tablet or phone over your own [Tailscale](https://tailscale.com) or Headscale network. On a
  phone it has a layout of its own, made for a thumb, with Home, a drawer and the chat.
- **Settings.** Models, mail, calendar, connections, skills, Claude Desktop, other devices and privacy.

Athena works without asking for permission. It always asks before it sends mail or invites,
deletes files, installs software, or spends money.

## Install

Download the installer for your computer from
[Releases](https://github.com/twrds/ProjectAthena/releases):

| System | File |
|---|---|
| macOS (Apple silicon) | `Project-Athena_x.y.z_aarch64.dmg` |
| Windows 10 and 11 | `Project-Athena_x.y.z_x64-setup.exe` or `.msi` |
| Linux | `.AppImage`, `.deb` or `.rpm` |

The installers are not signed yet, so macOS and Windows ask before the first start.
[docs/INSTALL.md](docs/INSTALL.md) has the exact clicks, where your data is kept, updating,
uninstalling and building the installers yourself.

Open it and follow the two first-run steps: pick your vault and pick a model.

### A model

Athena needs one model. Either:

- Install [Ollama](https://ollama.com), then run `ollama pull qwen3:14b` (or a smaller model if
  your computer has less than 16 GB of memory). Athena finds it on its own.
- Or add a model server you already run (LM Studio, vLLM, llama.cpp, mlx-lm, a computer on your
  network) by its address in Settings, Models, Model servers. http:// is filled in for you; pick https:// or
  Custom when the address needs it. An API key is only needed if the server asks for one.
- Or paste an API key from a cloud provider in Settings, Models.

### Optional

- [Obsidian](https://obsidian.md) to edit notes in the vault. Athena works without it.
- [Docker](https://www.docker.com) or [Colima](https://github.com/abiosoft/colima) to run code in a
  container: Python everywhere (after Get the image in Settings, General), and builds and tests of a project folder
  in any image, such as node:22. Athena finds Docker on its own, also when the app was opened from the Dock. Without
  it, Python runs in a contained environment and builds and tests are off.
- [SearXNG](https://docs.searxng.org) for private web search. Without it, Athena uses DuckDuckGo.

### Mail and calendar accounts

Use your email address and an app password. Gmail needs 2-step verification turned on to make an
app password. Outlook.com and most Microsoft 365 mailboxes do not allow app passwords, so they
cannot be added with IMAP. On Windows, a work mailbox can be used through Outlook instead (below).
Google and Outlook calendars can be added read-only with their calendar link.

### Outlook at work (Windows)

If your work mail is Microsoft 365 and IMAP is switched off, Athena can read and send it through
classic Outlook on the same PC, and use your Outlook calendars too. No password and no extra
sign-in: it uses the Outlook that is already signed in.

1. Install from source on Windows (see [On Windows](#on-windows)). Installing the requirements
   adds pywin32, which Athena uses to talk to Outlook.
2. With Outlook open, run `.\venv\Scripts\python -m src.outlookbridge check` in the ProjectAthena folder. It shows
   whether Outlook answers, your mailboxes, the newest mail in your Inbox, and whether Outlook
   understands the date filter used for quick syncs on your Windows date format, your calendars and
   how many events are in the next 7 days. It changes nothing.
3. Start Athena, then Settings, Mail, **Add an account**, **Outlook on this PC**, and pick your
   mailbox. For the calendar: Settings, Calendar, **Outlook on this PC**, and **Add** next to it.

Outlook calendars show about 3 months back and 13 months ahead. Meetings you organize are sent,
updated and cancelled by Outlook itself; Athena asks first. A meeting someone else sent can be
removed from your calendar, not changed. Repeating events are set up in Outlook.

Classic Outlook must be running. The new Outlook for Windows and Outlook for Mac cannot be used
this way. On first use Outlook may ask whether to allow a program to access your mail; that
question comes from Outlook. Do not start Project Athena from a window opened as administrator:
Windows then keeps it from reaching Outlook.

## Connections and skills

**Connections** (Settings, Connections) take one of three things:

- an **MCP link**, such as `https://mcp.example.com/mcp`, for a server that runs elsewhere;
- an **MCP command**, such as `npx -y @scope/server`, for a server that runs on this computer.
  Project Athena shows exactly what will run and waits for your OK. It starts the program when a tool
  is used and stops it after 5 minutes without use. The program gets no keys from your computer,
  and what it fetches goes through the same network guard and shows in Privacy. Pipes, `;` and
  `&&` are not run: there is no shell;
- an **API address**, such as `https://api.example.com/v1`. Chat gets one tool that sends requests
  under that address, with your key added by Project Athena.

A key or token is optional. It is stored encrypted and never shown again. For a link or an API it
is sent as `Authorization: Bearer`; for a command it is the variable `API_KEY`. Show advanced
settings to choose another header or variable name. In Auto mode, MCP tools marked read-only and
API GET requests run on their own; everything else shows the OK card. Agents use only the
connections you pick for them.

**Skills** are folders with a `SKILL.md` ([Agent Skills](https://agentskills.io) format), kept in
the app's data folder under `skills/`. Paste a GitHub link to a repository, a folder or a SKILL.md;
Project Athena shows what the skill holds before anything is installed. Chat lists the skills you turned
on and loads one when a task needs it. A skill's scripts run only in the Python sandbox. New agent,
**From a skill** makes an agent that follows one.

To try both without the internet, `tests/fake_mcp_server.py`, `tests/fake_api_server.py` and
`tests/fake_github.py` are stand-ins; their files say how to use them.

## Use it from your phone and other devices

Project Athena runs on one computer. Your other devices reach it over your tailnet, so nothing is
opened to the internet and there is no account with us.

1. Install [Tailscale](https://tailscale.com) on the computer Project Athena runs on and on each
   device, signed in to the same tailnet. With Tailscale, turn on HTTPS certificates in its admin
   page. Headscale works too; its address starts with `http://`, and the tailnet still encrypts it.
2. On the computer, open Settings, Other devices and choose Turn on. It checks each step, then
   shows the address and a QR code. Closing the window keeps Project Athena running in the menu bar
   (the tray on Windows and Linux), and you can have it open at login.
3. On the device, open the address. Choose Add a device on the computer and enter the 6-digit code
   it shows. The device stays signed in until you remove it in the same list.

On a phone the page has its own layout. Chat opens on Home with your recent work, and Chat, Notes and
Apps sit as three icons at the bottom. The menu button (or a swipe from the left edge) opens the drawer
with Vault, your chats, search, Settings and the connection to the computer. In a chat, + adds photos
and files and sets web search and reasoning, and the model's name picks the model. In Apps, two icons say whether each app fits a computer, a
phone or both (yellow: may work on a phone). Full version is in Settings. Add it to the home screen to
open it like an app. Settings that belong to the computer (model servers,
connections, updates, remote access) can be seen from another device and changed only on the computer.

### The phone app

The Project Athena app for iPhone and Android shows the same phone layout, straight from your
computer, so it is always the computer's version. In the app, Add a device on the computer shows a QR
code: scan it with the phone's camera and the app connects and signs in at once. The app keeps its
key in the phone's Keychain (iPhone) or its own private storage (Android), gives a light tap when you
send, tells you when an answer is ready while the app is in the background, and can ask for Face ID
or a fingerprint when it opens (Settings, App lock). Share a photo, a file, a link or some text from
any app to Project Athena and pick where it goes: a new chat, one of your chats, or a folder in the
Vault. The app needs Project Athena 0.9.0 or later on the computer (0.9.1 for sharing). Building it
yourself: `mobile/README.md`.

Updating the app: on Android, Settings, About shows **Update the app** when a newer release is out. The
computer gets the new app from the release, checks it and hands it to the phone, and Android asks you to
install it. On iPhone the app comes from TestFlight, which updates it.

## Use it from Claude Desktop

Settings, Claude Desktop, **Install in Claude Desktop**. Project Athena builds a small extension
(`project-athena.mcpb`, in its data folder) and opens it, and Claude Desktop offers to install it. The
extension runs with the Node that comes with Claude Desktop and only talks to Project Athena on this
computer, with a key from the data folder. Project Athena must be running when Claude uses it; if it is
not, Claude says so.

Claude can list, read, create and edit your **agents, workflows, schedules and apps** (an app's
page, name and description), export a workflow to a file and check a workflow file it wrote. That
is all: 18 tools, fixed in the code. It never sees your mail, calendar, chats, what apps saved,
connections, skills, keys, settings or what runs did, and it cannot start a run. Of your Vault it
sees only the scripts a workflow's Python steps name, when it exports that workflow. You import the
files it writes yourself.

Everything Claude makes or changes waits under **Needs you** on the Agents page. A new agent,
workflow or schedule is made switched off, marked "Proposed by Claude", until you press **Turn on**
(or **Keep off**). A change to one you have shows what it changes, now and after, and nothing
changes until you press **Apply** (or **Discard**). A new app is only made when you press **Add the
app**, and a change to an app's page becomes a new version you can undo.

The same page has **Download the extension**, **Use the config file instead** (the lines to add to
Claude Desktop's `claude_desktop_config.json`, for which Node.js must be installed; Project Athena never
touches that file), **Reset key** (the old key stops working; install the extension again), the
last request from Claude (its time and tool, nothing else), and a switch that turns it all off.

## Run from source

Needs Python 3.11 or newer.

```bash
git clone https://github.com/twrds/ProjectAthena.git
cd ProjectAthena
python3 -m venv venv && source venv/bin/activate
pip install -r requirements.txt
python app.py
```

The app opens in your browser at http://127.0.0.1:7300. `python app.py --no-open` starts it
without opening a browser. Your data is kept in the per-user app data folder (on macOS,
`~/Library/Application Support/Project Athena`).

### On Windows

Install [Git](https://git-scm.com/download/win) and Python 3.13 from python.org. On a Windows
on ARM PC, pick the x64 Python: some packages have no ready-made ARM build. Then, in a
PowerShell window that is **not** run as administrator:

```powershell
cd $HOME; git clone https://github.com/twrds/ProjectAthena.git
cd $HOME\ProjectAthena; py -3.13 -m venv venv
.\venv\Scripts\python -m pip install -r requirements.txt
```

Start it by double-clicking **Project Athena.cmd** in the ProjectAthena folder, and keep its window
open while you use the app. If `py` is not found, use the full path to python.exe instead.

### Updates

Settings, General, Updates shows the version you run and whether GitHub has newer code. With
**Update**, Project Athena downloads it with Git and restarts; started from `Project Athena.cmd`, it
also installs new packages first. It refuses when files in the folder were changed by hand. The
check asks GitHub once a day and can be turned off there. Started with `python app.py`, it
updates and then asks you to start it again.

The desktop app checks GitHub's latest release instead and offers **Download the new version**,
which opens the release page; install it over the old one. It never installs anything by itself.

To work on the code, see [CONTRIBUTING.md](CONTRIBUTING.md).

## Privacy

- No telemetry, analytics or remote fonts.
- Every outbound request goes through one guard and is logged in Settings, Privacy.
- Once a day Project Athena asks GitHub whether there is newer code (the desktop app: a newer
  release). Turn it off in Settings, General. New packages after an update come from pypi.org.
- The desktop app's window shows only Project Athena on this computer; other links open in your
  browser. Its logs stay in the data folder, under `logs/`.
- Keys are encrypted on disk.
- Remote access is off until you turn it on. Then only devices on your tailnet that signed in with a
  code from this computer get in, and each sign-in is in Privacy's log.
- Connections and skill installs are listed in Privacy too, and so is what a command connection
  fetches.
- The Claude Desktop extension only reaches Project Athena on this computer, and only with its key.

## Licence

Apache-2.0. Third-party licences are listed in `THIRD-PARTY-NOTICES.md`.
