# 0.4.4: Settings, Models: the default model and adding a server apart

Status: built for 0.4.4. Mockup `docs/mockups/models-settings.html`. Choices: the three recommendations below.

## What changes

1. **Default model and Model servers are separate.** Change on the default model only picks a model. Adding a
   server happens in the Model servers card, which ends with its own Add a model server row. The form opens in the
   card.
2. **The address start is a choice.** A box in front of the address holds http:// (picked), https:// or Custom.
   With http:// or https:// you type only the rest (`192.168.1.20:8080`). Custom is the whole address, for one
   that is easier to paste whole. Pasting a full address into the box moves its start into the choice.
3. **Adding a server keeps the default.** A new server's model becomes the default only when there is none yet.
   The new row says what it brought: one model gets Use as default, several get Choose one, none get a box for the
   model's name.
4. **A server row shows how many models it has**, or that it did not answer.

## What happens today

- Settings, Models: the Default model card has Change, which opens `modelPicker` (views/pickers.js): every model
  found, then an Add a model server row with the form (a Kind dropdown, Address, API key, Name).
- The address is one box. The server (`src/endpoints.py::_normalise`) already adds `http://` when there is no
  `://`, and allows only http and https.
- A server with exactly one model becomes the default as soon as it is added.

## How

- `views/pickers.js`:
  - `serverForm({ onAdd, onCancel })`, used by Settings and first run. Kind is a segmented choice (By address,
    Anthropic, OpenAI, Google Gemini); the fields stay as typed when the kind changes. The address is
    `.addr`: a start select ("Address start") and the box ("Address"). The base URL sent is the start plus the
    box, or the box alone with Custom. An empty box sends nothing, so the server's own words ask for it.
  - `modelPicker({ adding })`: with `adding: false` (Settings) there is no Add row, and the list ends with "Missing
    one? Add its server under Model servers." First run keeps `adding: true`, now with `serverForm`.
  - A new server's only model is picked only when there is no model yet.
- `views/settings.js`: the Model servers card lists the servers with their model counts (from
  `/api/chat/models`, by endpoint), then the Add row or the form. After Connect, the new server's row gets the
  note described in 3.
- The server is unchanged.

## Decisions

1. First run keeps one list with Add a model server in it, as it asks for one thing only. It gets the same form,
   address start included.
2. Custom is still an http or https address; the server check is unchanged.
3. A new server with one model does not replace a default you have. Its row offers Use as default.

## Tests

- `tests/settings.test.mjs`: Change lists models only; the server rows with counts; Add opens the form in the card;
  the address start (http://, https://, Custom, a pasted address); Connect keeps the default and offers Use as
  default; a server with no models asks for the model's name; Cancel.
- `tests/welcome.test.mjs`: the form with the segmented Kind and the address start; the first server's only model
  is still picked when there is none.
