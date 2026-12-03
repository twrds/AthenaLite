# 0.4.3: Workflow import brings what it needs

Status: built for 0.4.3. Choices: 1A; 2 became the check screen below; 3A. One `.json` file, no zip: the scripts
travel inside it as text, so it stays readable and Claude Desktop can write one.

## What changes

1. **Import makes what the workflow needs:** its agents, its Vault folders, and its scripts in their folders. No
   more making folders and pasting `.py` files by hand.
2. **Export carries it:** the folders and scripts the workflow uses go into the file.
3. **A check screen before import** shows what will be made, and asks what to do with a folder whose scripts are
   already there with other text.
4. **Claude Desktop** can export a workflow's file and check a file it wrote.
5. **New agent no longer lists every skill.** The "From a skill" group goes. Agents get skills with the
   "Use skills" ability.

## What happens today

- **Export** (`workflows.export`) writes the graph, each agent step's agent by name, and those agents
  (`agents.export`: instructions, abilities, mode, model, where results go). Python steps keep their `vaultFiles`
  (such as `Scripts/forecast.py` or `Campaigns/Inputs`), but only as paths. The files are not in it.
- **Import** (`workflows.import_workflow`) uses the agent here with the same name, or makes it from the file. An
  agent the file names but does not carry leaves the step empty ("needs a fix"). No folder or file is made, so a
  Python step that reads `vault/Scripts/forecast.py` fails on its first run: "Vault/Scripts/forecast.py is not in the
  Vault". An agent whose results go to a Vault folder points at a folder that may not exist.

## 1. Export

The file format goes to version 2. Version 1 files still import as before.

- `vault.folders`: every Vault folder the workflow names:
  - each `vaultFiles` entry that is a folder;
  - the folder of each `vaultFiles` file;
  - each agent's results folder (results "to a note" or "to a folder").
- `vault.files`: the scripts, with their Vault path and text:
  - each `vaultFiles` entry that is a file;
  - the code files (`.py`) inside each `vaultFiles` folder.
  - Text files only, up to 1 MB each, 5 MB and 50 files in all. One over that is left out and named (below).
  - Other files inside a named folder (spreadsheets, CSVs, notes) are not carried: they are the person's data. Their
    folder is still made on import.
- Export stays a plain download link (a script download may not work in the desktop window). What is left out is
  in the response's `X-Left-Out` header and in export_workflow's `leftOut` for Claude; the page shows no toast.

## 2. Import

- **Agents.** As now: the agent here with the same name, else the one the file carries. New: an agent the file
  names but does not carry is made too, as a plain agent with that name (reads the Vault, no instructions), so the
  step is never left empty. It is listed under "Check these".
- **Folders.** Each folder in `vault.folders` that is missing is made. The Vault's rules apply: no Obsidian folders,
  nothing outside the Vault.
- **Scripts.** Each file in `vault.files` is written at its path:
  - missing: written;
  - already there with the same text: left alone;
  - already there with other text: the person decides, on the check screen, per folder (below).
- **The check screen.** Choosing the file opens it first: the agents it makes or uses, the folders and scripts it
  adds, and, for each folder that already holds some of its scripts with other text, three choices:
  - **Keep both** (the default): a copy of your folder, such as `Scripts 2`, with the imported scripts in it. The
    workflow is pointed at the copy: its steps' Vault files, and `vault/Scripts` in their code (a text replace, so
    the summary names the steps it changed). Your folder is left as it is. A folder over 100 MB cannot be copied:
    choose Replace or Use mine.
  - **Replace**: the imported scripts overwrite yours. Other files in the folder stay.
  - **Use mine**: nothing is written there; the workflow uses your scripts.
  The folder a script belongs to is the Vault folder a step names that holds it, else the script's own folder.
  Import does not start until the person presses Import.
- **No Vault set up:** the workflow and agents import; folders and scripts are skipped, and the summary says so.
- **The summary.** After import, the editor opens with a short card on top (closes with ×):

  > **Imported Weekly campaign report**
  > Made 2 agents: Data cleaner, Report writer · Used yours: Note reader
  > Made 2 folders: Scripts, Campaigns/Inputs · Added 3 scripts in Scripts
  > Scripts: kept both, the workflow uses Scripts 2 (changed: Forecast)
  > Check these: Data cleaner was not in the file, so it has no instructions yet.

  Each agent, folder and file is a link.

## 3. New agent menu

- Remove the "From a skill" group (and its "No skills yet" row). The menu becomes Blank, Templates, Import from a
  file.
- The `fromSkill` route stays, so nothing else breaks; only the menu changes.

## 4. Claude Desktop

- `export_workflow` (id): the import file of a workflow, scripts included. The scripts are code the workflow's steps
  name in the Vault; the connector's text in Settings says Claude can read them this way.
- `check_workflow_import` (file): what is wrong with a file Claude wrote (bad paths, unknown abilities, a script over
  the limit, a step with no agent), and what an import would make. It reads nothing from the Vault.
- The workflow guide in the server's instructions describes the file, so Claude can write one from scratch.
- Importing stays with the person, on the check screen. Claude never writes into the Vault.

## Choices (recommended first)

1. **What export carries from a named folder.**
   - **A. The scripts (`.py`) only, plus any file named on its own (recommended).** Data stays out.
   - B. Every file in it, within the size limits.
2. **A script that is already in the Vault with other text.** Decided: the person chooses per folder on the check
   screen: Keep both (default), Replace or Use mine.
3. **An agent the file names but does not carry.**
   - **A. Make a plain one with that name and list it under "Check these" (recommended).**
   - B. Leave the step empty, as now.

## Build order

1. Export: `vault.folders` and `vault.files`, version 2, what was left out.
2. Import: `POST /api/workflows/import/check`, then `/import` with the choices; agents, folders, scripts, the
   result (`{"workflow", "summary"}`); version 1 still read.
3. The check screen and the summary card on the editor.
4. Claude Desktop: the two tools, the guide, the Settings text.
5. The New agent menu.
6. Docs: README (Workflows), docs/PLAN.md entry, version 0.4.3.

## Tests

- **pytest:**
  - export carries the folders, the scripts in a named folder and a named file, and not a data file next to them;
    limits;
  - import into an empty Vault makes the agents, folders and scripts, and the workflow runs;
  - a folder with other scripts: keep both (copy, paths and code rewritten), replace, use mine;
  - a missing agent is made and flagged;
  - no Vault;
  - a version 1 file still imports;
  - a path out of the Vault or into `.obsidian` in the file is refused.
- **jsdom:**
  - the check screen and its three choices; the summary card and its links;
  - the Claude Desktop settings text;
  - the New agent menu reads Blank, the templates, Import from a file.
