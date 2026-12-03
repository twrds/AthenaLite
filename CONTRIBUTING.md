# Contributing

Thanks for helping. A few things keep Project Athena small and safe.

## Set up

```bash
git clone https://github.com/twrds/ProjectAthena.git
cd ProjectAthena
python3 -m venv venv && source venv/bin/activate
pip install -r requirements-dev.txt
npm ci
python app.py
```

On Windows, activate with `venv\Scripts\activate`.

## Before you open a pull request

```bash
ruff check .
python -m pytest -q
node tests/run-browser-tests.mjs
```

All three must pass. CI runs them on macOS, Windows and Linux.

## Rules

- Every outbound request goes through the network guard in `core/egress.py`.
- No telemetry, analytics, CDNs or remote fonts.
- New dependencies must be MIT, BSD, Apache, ISC, MPL or similar, and listed in
  `THIRD-PARTY-NOTICES.md`. No GPL or AGPL.
- Every change comes with tests.
- Use invented names and `.example` addresses in tests and examples.
- Keep user-facing text short and plain.

To build the desktop app and installers, see [docs/INSTALL.md](docs/INSTALL.md#building-the-installers-yourself).

See `CLAUDE.md` for the code layout and design rules.
