# Project Athena: the new name, one copy reached from every device, and a phone version

Status: built. Choices: 1A, 2A, 3A, 4A (all four recommendations). Stage 1 is 0.5.0 (published); stages 2 to 6
are built for 0.6.0 and 0.7.0. Still to do before publishing: the real check of `tailscale serve` from a phone.

The goal: one copy runs on a computer that stays on, such as a Mac mini at home. It holds the projects, chats, notes,
Vault and agents. Every other device (a laptop, a phone, a tablet) opens that one copy over the person's own private
network, Tailscale or Headscale, so there is one chat history instead of several copies that drift apart. Nothing
goes over the public internet, and no service of ours is involved.

## Part 1: Athena Lite becomes Project Athena

### What changes

- Everything a person sees: the window title, page titles, Settings, first run, the README and docs, the installer
  names, the menu, messages such as "Project Athena only answers on this computer." About 270 lines in 110 files.
- `APP_NAME` becomes "Project Athena". The data folder moves with it (see below).
- The desktop app's name (`productName`) and the build file (`desktop/athena-lite.spec` becomes
  `desktop/project-athena.spec`). The installers become `Project Athena_0.5.0_aarch64.dmg` and so on.
- The GitHub repo: `twrds/AthenaLite` is renamed to `twrds/ProjectAthena` (choice 1). GitHub keeps sending the
  old address to the new one, for the web page, `git` and release downloads. The updater address in
  `tauri.conf.json` moves to the new name too, and copies already installed keep working through the redirect.
- The Claude Desktop extension is renamed "Project Athena". People who added it re-add it once (Settings says so
  after the update).
- The `athena-lite-python:1` Docker image becomes `project-athena-python:1`; the old one is removed when the new
  one is built.

### What stays, so nothing breaks

- The app's identifier `app.athenalite.desktop`. Nobody sees it, and changing it would make macOS and Windows treat
  the update as a different app: the updater would not find it, and the window's saved settings would be lost.
- The `ATHENA_LITE_*` settings in the environment still work. The new names are `PROJECT_ATHENA_*`, read first.
- Workflow and agent files made before keep importing: `athena-lite-workflow` and `athena-lite-agent` are still
  accepted, new files say `project-athena-workflow` and `project-athena-agent`.
- Internal code names (`athena.css`, `window.__athena*`, the `athena.` app kit object) stay. Apps people made use
  `athena.h` and `athena.records`, so renaming those would break them.

### The data folder

On the first start after the update, if `Project Athena` does not exist and `Athena Lite` does, the folder is
renamed (one move, same disk, instant). If both exist, the new one is used and the old one is left alone. The
Vault is wherever the person put it and does not move.

### Tests

A brand test like the one in the old project: "Athena Lite" appears nowhere a person or a model sees, except the
migration code and the old file format names. The folder move: both, one, neither. Old env names and old export
formats still accepted.

## Part 2: one copy, reached from every device

### How it works

Project Athena keeps listening only on 127.0.0.1, as today. Tailscale's own `tailscale serve` passes requests from
the private network to it. So Project Athena never opens a port of its own to the network, and only devices on the
person's tailnet can reach it.

- **Tailscale:** `tailscale serve --bg 7300` gives `https://<computer>.<tailnet>.ts.net`, with a real certificate.
- **Headscale:** Headscale cannot hand out those certificates, so it is `tailscale serve --bg --http 80 7300`,
  giving `http://<computer>` on the tailnet. The traffic is still encrypted by the tailnet itself. Two limits,
  shown in Settings: the phone's "Add to Home Screen" opens it like a bookmark rather than a full-screen app, and
  copy buttons may need a long press.

The person picks Tailscale or Headscale in Settings. Project Athena does not install either; it finds the
`tailscale` command (in the usual places, like Docker), says what to install if it is missing, and runs
`tailscale serve` for them with one button (and turns it off again).

### What Project Athena changes

- **The address check** (`core/middleware.py`): besides 127.0.0.1 and localhost, it accepts the tailnet name of
  this computer, read from `tailscale status --json`, only while remote access is on. Writes from another web page
  are still refused; the tailnet address joins the allowed origins.
- **Sign-in for other devices** (choice 2): a request that arrives through the tailnet address must carry a device
  key. A new device shows "Enter the code shown on your Mac"; Settings, Devices on the computer itself shows a
  six-digit code for two minutes. The device gets a long-lived key in a cookie (HttpOnly, SameSite=Strict, Secure
  on HTTPS). Settings, Devices lists each device (name, last seen) with Remove. The computer itself never needs a
  code. With Tailscale, the device list also shows who it is (the Tailscale login that `tailscale serve` passes
  along).
- **Keep running with the window closed.** Today the backend stops when the window closes. A new setting, "Keep
  running in the background", turns on with remote access: closing the window leaves a menu bar icon (Open, Quit),
  and "Open at login" makes it start after a restart of the Mac mini. Without that, the phone would find nothing
  after the window was closed.
- **Several devices at once.** The live updates (one SSE stream per page) already reach every open page, so a chat
  sent from the phone shows on the laptop as it streams. Drafts are kept per device. Two devices editing one note
  at once: the last save wins, as with two windows today, and the editor does not repaint under the caret.
- **Things that assume the same computer:**
  - Show in Finder, Open with the default app: hidden on other devices, replaced by Download.
  - Attaching a folder in chat already takes a typed path, which is a path on the host. Fine as is; the hint says
    "a folder on the computer Project Athena runs on".
  - The Claude Desktop extension stays on the host computer only.
  - Updates: only the host installs them. Other devices show "Project Athena was updated" and reload.
  - Settings that change the host (Docker, model servers, folders, remote access itself, Devices) are shown on other
    devices but can only be changed on the host. Choice 2C would change this.
- **Privacy:** Settings, Privacy lists "Other devices (your tailnet)" with the device list, and the network log
  records each new device sign-in.

### Settings, Reach from other devices

One page in Settings for laymen, with Show advanced for the rest:

1. Pick: Tailscale or Headscale.
2. Steps for the pick, checked live: installed, signed in, this computer's tailnet name. For Headscale: the login
   server address the person runs.
3. Turn on: runs `tailscale serve`, shows the address and a QR code for the phone.
4. Devices: Add a device (the code), the list, Remove.

## Part 3: the phone version

### What it is

The same address, the same server. On a narrow screen (under 720 px wide) the page shows the phone layout instead
of the desktop one (choice 3). It has four areas in a bar at the bottom: Chat, Notes, Vault, Apps. Everything else
(Mail, Calendar, Agents, Workflows, Settings) is not in the phone layout; a "Full version" link at the bottom of a
menu shows the desktop layout for those who need it, and remembers it on that device.

- **Chat:** the list of chats as a screen of its own, then the chat full width. The composer sits above the keyboard,
  with attach (photo, file from the phone, which goes to the Vault's Attachments folder as today), model, and
  Stop. Tool steps fold to one line. Asks (OK or Deny) are full-width buttons. Agents and workflows still run from
  chat with @, so they are reachable without their own pages.
- **Notes:** the list, then the note full screen. Editing works as on the desktop; the toolbar is one scrolling row.
- **Vault:** browse folders, open files (text, Markdown, images, PDFs shown in the page; others download), upload
  from the phone into the open folder, new folder, rename, move to trash. No drag and drop.
- **Apps:** the list, then the app full screen in its frame. The app's own page decides how it looks (below).
- Add to Home Screen: a web manifest and icons, so it opens full screen like an app (on HTTPS, so with Tailscale).
  No offline mode: it needs the host to answer.
- Touch sizes of 44 px, safe areas for the notch and the home bar, light and dark both checked, the same theme
  tokens.

### How it is built

- `static/js/phone/` with a shell (`shell.js`: the bottom bar, the back button, the switch) and one file per area.
  They reuse the desktop's pieces where they fit (the chat stream, the markdown renderer, the composer box, the
  note editor, the Vault's file API, the app frame) and lay them out for a phone. No second copy of logic.
- `main.js` picks the shell at start and when the width crosses 720 px.
- `static/css/phone.css`, loaded with the main stylesheet, only under a `.phone` class on the page.

### Apps on the phone

Apps are made by the person and their AI, so Project Athena cannot make each one fit. It helps three ways:

- **The guide the AI reads** (`src/prompts/apps.md`, also given to Claude Desktop) gets a section "On a phone":
  one column under 600 px, the kit's `.stack` and `.tiles` already wrap, tap targets of 44 px, no hover-only
  controls, tables that scroll sideways or turn into cards, no fixed widths, text 16 px or more in fields (so iOS
  does not zoom).
- **The app kit** gets the classes for it, so following the guide is one class: `.cols` (columns that stack on a
  phone), `.table-wrap` (scrolls sideways), and the kit's buttons and fields at touch size inside the phone
  layout.
- **A check:** the app maker looks at a new or changed page for fixed widths wider than a phone and hover-only
  controls and fixes them before it saves. An app has a "Fits a phone" mark the person can see in the Apps list;
  on the phone, apps without it still open, with "Made for a larger screen" above them.

## Stages and releases

| Stage | What | Release |
|---|---|---|
| 1 | The new name, the data folder move, the repo rename | 0.5.0 |
| 2 | Keep running in the background, menu bar icon, open at login | 0.6.0 |
| 3 | Remote access: address check, device sign-in, Settings page, `tailscale serve` | 0.6.0 |
| 4 | Same-computer things on other devices (Download, host-only settings, updates) | 0.6.0 |
| 5 | The phone layout: shell, Chat, Notes, Vault, Apps, home screen icon | 0.7.0 |
| 6 | Apps on the phone: guide, kit classes, check, Fits a phone mark | 0.7.0 |

Each stage ships with its tests: pytest for the server parts (address check, device keys, codes expiring, the
folder move, host-only settings refused from other devices), page suites for every screen, and a real check of
Tailscale serve from a phone before 0.6.0 is published.

## Choices for John

1. **The repo name.** A: `twrds/ProjectAthena` (recommended, matches the old style). B: `twrds/project-athena`.
2. **Sign-in for other devices.** A: a code shown on the host, once per device, then a device key (recommended:
   nothing to remember, and a lost phone is one Remove). B: a password set on the host. C: as A, and devices may
   also change host settings (Docker, models, remote access).
3. **How the phone gets its layout.** A: the same address picks it by screen width, with a switch to the full one
   (recommended: one address to remember, one bookmark). B: a separate address, `/m`.
4. **Releases.** A: three releases, 0.5.0, 0.6.0 and 0.7.0, each published when its stages are done (recommended:
   the name change goes out alone, so if anything about the rename or updater misbehaves, it is the only change).
   B: one release with everything.
