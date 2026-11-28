# Installing Athena Lite

## Download

Get the file for your computer from
[Releases](https://github.com/twrds/AthenaLite/releases) (`x.y.z` is the version):

| Computer | File |
|---|---|
| Mac with Apple silicon (M1 or newer) | `Athena-Lite_x.y.z_aarch64.dmg` |
| Windows 10 or 11 | `Athena-Lite_x.y.z_x64-setup.exe` (or the `.msi`) |
| Linux, any | `Athena-Lite_x.y.z_amd64.AppImage` |
| Debian, Ubuntu | `Athena-Lite_x.y.z_amd64.deb` |
| Fedora, openSUSE | `Athena-Lite-x.y.z-1.x86_64.rpm` |

Not sure which Mac you have? Apple menu, About This Mac: "Chip" means Apple silicon. Intel Macs
can run Athena Lite from source (below).

`SHA256SUMS.txt` on the same page lists a checksum for each file, if you want to check your
download.

## Open it the first time

The installers are not signed yet, so your system asks before it opens them. This is expected.

### macOS

1. Open the `.dmg` and drag **Athena Lite** to **Applications**.
2. Open Athena Lite from Applications. macOS says it cannot check the app. Click **Done**.
3. Open **System Settings**, **Privacy & Security**. Scroll down to the line about Athena Lite
   and click **Open Anyway**. Enter your password if asked.
4. Click **Open Anyway** once more in the window that follows.

macOS remembers this; later starts open straight away.

### Windows

1. Double-click the `-setup.exe`. Windows shows "Windows protected your PC".
2. Click **More info**, then **Run anyway**.
3. Follow the installer. It installs for your user only, so it does not ask for an administrator.

Start Athena Lite from the Start menu. Do not start it as administrator: Outlook then cannot be
reached.

### Linux

- AppImage: make it runnable and start it.
  ```bash
  chmod +x Athena-Lite_*.AppImage
  ./Athena-Lite_*.AppImage
  ```
  Some systems need FUSE for AppImages (`sudo apt install libfuse2` on Ubuntu).
- Debian or Ubuntu: `sudo apt install ./Athena-Lite_*_amd64.deb`
- Fedora: `sudo dnf install ./Athena-Lite-*.x86_64.rpm`

Then follow the two first-run steps: pick your vault and pick a model.

## Where your data is

| System | Folder |
|---|---|
| macOS | `~/Library/Application Support/Athena Lite` |
| Windows | `%APPDATA%\Athena Lite` |
| Linux | `~/.local/share/athena-lite` |

It holds the database, settings, encrypted keys and logs (`logs/`). Your notes stay in your
vault, wherever you put it. The desktop app and a copy run from source use the same folder; only
one of them runs at a time, and starting the other opens the one already running.

## Updating

Settings, General, Updates shows your version. Athena Lite asks GitHub once a day whether there is
a newer release (you can turn that off there). When there is one, click **Update**: the app
downloads the new version, checks its signature, installs it and starts again. Your data stays
where it is.

On Linux this works for the AppImage. A `.deb` or `.rpm` belongs to your package manager, so there
the button is **Download the new version**: install the new package the same way over the old one.
Version 0.1.0 has no updater yet, so it shows the download too; from the next version on, updates
install themselves.

## Uninstalling

- macOS: quit Athena Lite and drag it from Applications to the Trash.
- Windows: Settings, Apps, Installed apps, Athena Lite, **Uninstall**.
- Linux: delete the AppImage, or `sudo apt remove athena-lite` / `sudo dnf remove athena-lite`.

This leaves your data. To remove that too, delete the data folder above. Your vault is never
touched.

## Running from source

Needs Python 3.11 or newer and Git. This works on any computer, Intel Macs included.

```bash
git clone https://github.com/twrds/AthenaLite.git
cd AthenaLite
python3 -m venv venv && source venv/bin/activate
pip install -r requirements.txt
python app.py
```

It opens in your browser at http://127.0.0.1:7300. On Windows, see
[README, On Windows](../README.md#on-windows). Updates from source use Git: Settings, General,
**Update**.

## Building the installers yourself

```bash
pip install -r requirements.txt pyinstaller
bash desktop/build.sh
```

It needs Rust and Node.js as well. The backend lands in `desktop/dist/`, the app and installers
under `desktop/src-tauri/target/release/bundle/` (the macOS `.dmg` in `desktop/dist/`).
`python desktop/smoke_backend.py desktop/dist/athena-lite-backend/athena-lite-backend` checks the
backend with scratch folders.
