# Stage 13: Apps built from any chat, the app chat, Notes, and the model menu

Status: built (stage 13 in [`PLAN.md`](PLAN.md)), with the four recommended choices. Mockups: [`mockups/stage13.html`](mockups/stage13.html). Serve the repo
root, not `docs/mockups`:

```bash
python3 -m http.server 8766 --bind 127.0.0.1
```

Then open http://127.0.0.1:8766/docs/mockups/stage13.html. Add `?s=app|chat|notes|models|provider`
to pick a screen and `&theme=dark` for dark mode.

This stage ships as **0.3.0** through the release workflow. 0.2.0 has to be published and installed
first. After that, Settings, General, Update installs 0.3.0, which also tests the in-app update.

## What went wrong, and why

### 1. "The page's script was cut off"

The message comes from `src/apppage.py` (`clean_page`). It means the page the model wrote ended
inside its `<script>`, so the model stopped before the end of the page. Three things combine:

- **Every change rewrites the whole page.** "Change this app" (`src/appmake.py`) sends the whole
  current page and asks for the whole new page back, in one answer of at most 32,000 tokens. A
  small change to a big page still costs the whole page.
- **The data ends up inside the page.** A dashboard reads one data file (`athena.source()`), and
  only its first 5,000 rows. The Online Retail file has about a million rows, so the model works
  out the numbers in Python and pastes them into the script as literals. The page grows with every
  chart. Asking it to "add files" made it bigger again.
- **The error names the wrong thing.** The model ran out of room. The message blames the script and
  suggests a smaller change without saying why.

There is no limit on tool calls. Chat answers have had no cap since stage 12. This limit belongs to
the app maker only.

### 2. "Vault/Vault/Apps/..." (in your screenshot)

The chat tools show paths as `Vault/Apps/...`. The model copied that path into `edit_file`, which
reads a relative path from inside the Vault, so it looked in `Vault/Vault/Apps/...`. It recovered on
the second try, but it shouldn't have to.

### 3. Chat can't build an app

Chat has three app tools: `app_list`, `app_read` and `app_write`. They read and save **records**
inside apps that already exist. Nothing in chat can make an app or change its page. Only the Apps
screen can, through the separate app maker. So:

- "Build me a dashboard" saved a record called "Online Retail sales dashboard" inside the
  **Dashboard** app. That app's page never draws records of that kind, so nothing showed.
- "Build me a note-taking app" was refused, and the model told you to install a Notes app, because
  the system prompt lists "tasks, notes, trackers, dashboards, docs" as if they were installed apps.

## The plan

### Part A: two fixes (small, first)

1. **Vault paths.** A path that starts with `Vault/` means the Vault itself, unless the Vault really
   has a folder named `Vault`. The fix is in `chattools.resolve`, so every file tool gets it. Test:
   `edit_file` on `Vault/Apps/x/app.html` edits `Apps/x/app.html`.
2. **The cut-off message.** When an answer ends at the length limit, say so in plain words, with
   the size: "The model ran out of room after 118,000 characters, before the page was finished.
   The page was not changed." Parts B and C remove the cause. This is the message if it still
   happens.

### Part B: any chat can build and change apps

Chat gets the tools to make apps. The chat model writes the page itself, so there is no second
model call and no separate app maker.

| Tool | What it does | Asks first? |
|---|---|---|
| `app_create` | A new app: name, kind and an optional first page. Returns its id | Follows Auto / Ask first, like writing a file |
| `app_page_read` | The page's source, with line numbers | No |
| `app_page_edit` | Changes the page with find-and-replace edits. Only the changed parts are sent | Follows the mode |
| `app_page_write` | The whole page at once: for a new app, or a small one | Follows the mode |
| `app_data_write` | Saves a data file in the app's folder (`data/<name>.json` or `.csv`), from rows or from a Vault file | Follows the mode |
| `app_list`, `app_read`, `app_write` | As today: list apps, read and save records | As today |

How it fits together:

- **Edits, not rewrites.** A change sends only the lines that change, so page size no longer
  matters. Every page change is checked by `clean_page` as today, so the sandbox rules are the same.
- **Data in data files, not in the page.** A page reads its data with `athena.data("monthly")`. The
  model works out the numbers once with `run_python` and saves the result with `app_data_write`.
  A million-row file becomes a few small files of totals, and the page stays small. `athena.source()`
  keeps working for the apps you have now.
- **One answer, one Undo.** Everything one answer changes on a page is kept as one version, under
  that answer. Undo and Versions work as now.
- **The app rules go with the tools.** The kit's instructions (`src/prompts/apps.md`) are added
  to the system prompt when the chat is about an app or the model asks for them. The main prompt
  stays short.
- **The prompt says what is true.** "The person's apps" is replaced with "apps you can make, and
  the ones that exist", so a model never again tells you to install something.
- **Dashboard becomes a template.** "Build me a dashboard of X" makes a new app with its own data
  files. The Dashboard app you have keeps working. Templates stay the quick start on the New app
  screen.
- **Deleting an app** always asks, in any mode.
- **The app maker goes.** "Describe your own" on the New app screen makes the app and opens it with
  the app chat, your description already sent. `src/appmake.py` and its job stream are removed. The
  model choice on that screen becomes the chat's model.

### Part C: the app chat

The one-line "Change this app" bar becomes the normal chat, docked on the right of the app (see
the `app` mockup).

- **Panel head:** the chat's title, then New chat (+), Open in Chat, and Close. Under it, small
  chips: "This app", "2 data files" and, when the page reported one, "1 page error".
- **Below a chat answer:** the steps, as in Chat ("Changed the page: 3 edits", "Saved data file
  monthly.json"), and Undo for that answer's change.
- **A page error** shows as a chip with "Fix with the chat", which sends the error to the chat.
- **It is a real chat.** Chat sessions get an `app_id` column (additive). The chat shows in Recent
  with the app's name under it, and Chat shows a chip in its header that opens the app.
- **A chat that builds an app belongs to it.** A chat with no app is tied to the first app it
  creates or changes. So when you ask for an app in Chat and open that app later, the app chat shows
  the same conversation and its history.
- **Opening an app** shows its latest chat. New chat starts a fresh one tied to the app.
- **Each turn knows the app.** Before every turn in an app chat, the model is told which app is
  open: its name, page size, collections, data files and any page errors.
- **Answers keep going while you move around.** A turn now lives in a small shared module, not
  inside the Chat screen. Going from the app to Chat (or back) keeps the answer streaming, and both
  show it. Closing the window stops it, as Chat does today.
- **Narrow windows:** the panel covers the app, with a back arrow.

### Part D: Notes

A Notes area in the sidebar, between Calendar and Agents (see the `notes` mockup).

- **Notes are `.md` files in `Vault/Notes/`**, and folders are its subfolders. Obsidian, Finder and
  the Vault screen all see the same files. A note's own facts (when it was made, pinned) are in
  front matter, which the editor hides.
- **Three columns:**
  - folders: All notes, Pinned, your folders, New folder;
  - the list: grouped Today, Yesterday, Previous 7 days and Earlier, each with its title, first
    line and time, and a search box on top;
  - the open note.
- **The editor is rich text, saved as markdown.** It has headings, bold, italic, lists, checklists,
  quotes, code, links and `[[links]]` to other Vault notes. It saves as you type. Pin, move to a
  folder, and delete (to the Vault's trash) are in the note's bar.
- **Live:** a note made by a chat, an agent or Obsidian shows up without a reload, but never
  repaints the note you're typing in.
- **Chat tools:** `notes_search`, `note_read` and `note_write` (new, append, or find-and-replace).
  Then "write this down as a note" and "add this to my site visit note" just work.
- **The Notes template in Apps** leaves the New app list, since Notes does that job now. Apps you
  already made from it keep working.

### Part E: the model menu by provider

Today the menu lists every model of every server, under small headings. With a few servers that's a
long scroll (see the `models` and `provider` mockups).

- **First level: providers.** Each row shows the provider's name, how many models it has, a check if
  the current model is there, and "Not reachable" when its server doesn't answer. Above them,
  **Recent** lists the last three models you used, so switching back is one click.
- **Second level: the models of one provider**, with a back row at the top and a filter box when
  there are more than 12. The menu opens on the first level, with the current model's provider
  focused, so Right or Enter opens it.
- **One menu everywhere:** the same menu in the Chat composer, the app chat and an agent's model
  setting. Keyboard: arrows, Enter, and Left or Escape to go back a level.

## Order of work

| Step | What | Tests |
|---|---|---|
| 1 | Part A, and Part E | `test_chattools` (paths), `chat.test.mjs` (menu levels, Recent, keyboard) |
| 2 | Part B: app tools, data files, `athena.data`, one version per answer, prompt changes, app maker removed | `test_apps`, `test_chattools` (each tool, edits that don't match, checks), kit test for `athena.data` |
| 3 | Part C: `app_id` on chats, the docked panel, the shared turn module, tying a chat to its app | `test_chat` (tie rule, app context in the turn), `apps.test.mjs` (panel, New chat, Open in Chat, page error chip) |
| 4 | Part D: Notes | `test_notes` (files, folders, front matter, live, tools), `notes.test.mjs` |
| 5 | Version 0.3.0, the full test suites, and a real run against a model: build the Online Retail dashboard from Chat, change it from the app chat, make a note-taking app | |

Each step is left uncommitted for you to test, with the commands to try it and one commit command.

## Choices for you (recommended first)

1. **Remove the separate app maker, and build and change apps only through chat.** (Recommended.)
   The other way keeps both, which means two sets of instructions and two places where the
   cut-off can happen.
2. **A rich text editor for Notes**, using ProseMirror (MIT licence, about 540 KB, added to
   `THIRD-PARTY-NOTICES.md`). (Recommended.) The other way is the plain markdown box the Vault
   screen has, with a preview.
3. **Take the Notes template out of New app.** (Recommended.) Existing apps stay.
4. **0.3.0** for this release, since it adds features. (Recommended.) The other way is 0.2.1.
