//! Project Athena desktop shell.
//!
//! It does four things: start the frozen backend with `ATHENA_LITE_DESKTOP=1`,
//! read the port from the one line the backend prints when it is ready, open a
//! window on `http://127.0.0.1:<port>/`, and stop the backend when the app
//! quits. The backend watches its stdin and stops when that closes, which also
//! happens when this process dies in any way, so no backend is left behind.
//!
//! Updates: when the person presses Update, the backend prints
//! `ATHENA_LITE_UPDATE {}`. The shell's updater then reads the latest release's
//! `latest.json`, downloads the new version, checks its signature against the
//! public key in tauri.conf.json, stops the backend, installs it and starts
//! again, writing `ATHENA_LITE_UPDATE_STATE {...}` lines to the backend's stdin
//! so the page can say how far it got. Those are the only requests the shell
//! makes; the backend checks them against its network guard and lists them in
//! Privacy before it asks. The window shows only the app on 127.0.0.1; every
//! other link opens in the system browser.
//!
//! Keep running in the background: the backend says whether closing the window
//! should leave Project Athena running, with `ATHENA_LITE_BACKGROUND {"keep": true}`.
//! Then closing the window only hides it, an icon in the menu bar (the tray on
//! Windows and Linux) has Open and Quit, and on macOS the Dock icon goes away
//! until the window is open again. Started with `--background` (open at login,
//! which the backend writes for the path in `ATHENA_LITE_SHELL`), no window
//! shows until Open.

use std::io::{BufRead, BufReader, Write};
use std::path::PathBuf;
use std::process::{Child, ChildStdin, Command, Stdio};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

use tauri::menu::{Menu, MenuItem};
use tauri::tray::TrayIconBuilder;
use tauri::webview::{DownloadEvent, NewWindowResponse, PageLoadEvent};
use tauri::{AppHandle, Manager, RunEvent, Url, WebviewUrl, WebviewWindowBuilder, WindowEvent};
use tauri_plugin_dialog::{DialogExt, MessageDialogKind};
use tauri_plugin_updater::UpdaterExt;

const APP_NAME: &str = "Project Athena";
/// How long the backend gets to print its ready line.
const STARTUP_TIMEOUT: Duration = Duration::from_secs(60);
/// How long the backend gets to stop after its stdin closes, before a signal.
const SHUTDOWN_GRACE: Duration = Duration::from_secs(8);
/// After a SIGTERM, how long before it is killed.
const TERM_GRACE: Duration = Duration::from_secs(3);
/// The shell log is started again when it grows past this.
const LOG_LIMIT: u64 = 1_000_000;

struct Backend {
    child: Mutex<Option<Child>>,
    /// Held open; update lines are written to it. Dropping it is the polite "please stop".
    stdin: Mutex<Option<ChildStdin>>,
    stopping: AtomicBool,
}

#[derive(Debug, Clone, PartialEq)]
struct Ready {
    port: u16,
    /// True when another Project Athena already uses this data folder: the window
    /// opens on its port and this shell has no backend of its own to stop.
    elsewhere: bool,
}

/// An update is being installed: a second Update waits for this one.
static UPDATING: AtomicBool = AtomicBool::new(false);
/// Closing the window keeps Project Athena running (the backend's setting).
static KEEP_RUNNING: AtomicBool = AtomicBool::new(false);
/// The menu bar icon is there (it may not be, on a Linux desktop without one).
static HAS_TRAY: AtomicBool = AtomicBool::new(false);
/// Started at login: no window until Open.
static STARTED_HIDDEN: AtomicBool = AtomicBool::new(false);

const TRAY_ID: &str = "project-athena";

/// `ATHENA_LITE_BACKGROUND {"keep": true}`: whether closing the window keeps it running.
fn parse_background(line: &str) -> Option<bool> {
    let (event, json) = line.trim().split_once(' ')?;
    if event != "ATHENA_LITE_BACKGROUND" {
        return None;
    }
    let value: serde_json::Value = serde_json::from_str(json).ok()?;
    value.get("keep")?.as_bool()
}

/// The argument open at login starts the app with.
fn wants_hidden(args: &[String]) -> bool {
    args.iter().skip(1).any(|a| a == "--background")
}

/// What open at login starts: the AppImage itself on Linux, else this program.
fn shell_path() -> String {
    if let Some(image) = std::env::var_os("APPIMAGE") {
        return image.to_string_lossy().into_owned();
    }
    std::env::current_exe().map(|p| p.to_string_lossy().into_owned()).unwrap_or_default()
}

/// On macOS the Dock icon shows only while the window does, when it keeps running.
#[cfg(target_os = "macos")]
fn dock_icon(app: &AppHandle, shown: bool) {
    let policy = if shown { tauri::ActivationPolicy::Regular } else { tauri::ActivationPolicy::Accessory };
    let _ = app.set_activation_policy(policy);
}

#[cfg(not(target_os = "macos"))]
fn dock_icon(_app: &AppHandle, _shown: bool) {}

fn show_window(app: &AppHandle) {
    dock_icon(app, true);
    if let Some(window) = app.get_webview_window("main") {
        let _ = window.show();
        let _ = window.unminimize();
        let _ = window.set_focus();
    }
}

fn set_keep_running(app: &AppHandle, keep: bool) {
    KEEP_RUNNING.store(keep, Ordering::SeqCst);
    log_line(&format!("keep running in the background: {keep}"));
    let handle = app.clone();
    let _ = app.run_on_main_thread(move || {
        if let Some(tray) = handle.tray_by_id(TRAY_ID) {
            let _ = tray.set_visible(keep);
        }
        // Turned off while the window is hidden: show it again, or nothing would.
        if !keep {
            if let Some(window) = handle.get_webview_window("main") {
                if !window.is_visible().unwrap_or(true) {
                    show_window(&handle);
                }
            }
        }
    });
}

/// The menu bar icon with Open and Quit, hidden until keep running is on.
fn make_tray(app: &AppHandle) -> tauri::Result<()> {
    let open = MenuItem::with_id(app, "open", format!("Open {APP_NAME}"), true, None::<&str>)?;
    let quit = MenuItem::with_id(app, "quit", format!("Quit {APP_NAME}"), true, None::<&str>)?;
    let menu = Menu::with_items(app, &[&open, &quit])?;
    let mut builder = TrayIconBuilder::with_id(TRAY_ID)
        .tooltip(APP_NAME)
        .menu(&menu)
        .on_menu_event(|app, event| match event.id().as_ref() {
            "open" => show_window(app),
            "quit" => {
                log_line("quit from the menu bar icon");
                app.exit(0);
            }
            _ => {}
        });
    if let Some(icon) = app.default_window_icon() {
        builder = builder.icon(icon.clone());
    }
    #[cfg(target_os = "macos")]
    {
        builder = builder.icon_as_template(false);
    }
    let tray = builder.build(app)?;
    tray.set_visible(KEEP_RUNNING.load(Ordering::SeqCst))?;
    HAS_TRAY.store(true, Ordering::SeqCst);
    Ok(())
}

/// Whether this copy can replace itself: macOS and Windows always; Linux only
/// as an AppImage (a .deb or .rpm belongs to the system's package manager).
fn can_self_update() -> bool {
    if cfg!(target_os = "linux") {
        return std::env::var_os("APPIMAGE").is_some();
    }
    cfg!(any(target_os = "macos", target_os = "windows"))
}

/// The backend asked for the new version to be installed.
fn is_update_request(line: &str) -> bool {
    let line = line.trim();
    line == "ATHENA_LITE_UPDATE" || line.split_once(' ').map(|(event, _)| event) == Some("ATHENA_LITE_UPDATE")
}

/// Tell the backend how the update is going, as one line on its stdin.
fn tell(backend: &Backend, state: serde_json::Value) {
    if let Some(stdin) = backend.stdin.lock().unwrap().as_mut() {
        let _ = writeln!(stdin, "ATHENA_LITE_UPDATE_STATE {state}");
        let _ = stdin.flush();
    }
}

fn update_failed(backend: &Backend, message: String) {
    log_line(&format!("update failed: {message}"));
    tell(backend, serde_json::json!({ "state": "failed", "message": message }));
}

/// Download, check and install the new version, then start again.
async fn run_update(app: AppHandle) {
    if UPDATING.swap(true, Ordering::SeqCst) {
        return;
    }
    let backend = app.state::<Arc<Backend>>().inner().clone();
    log_line("update: checking");
    let updater = match app.updater() {
        Ok(updater) => updater,
        Err(error) => {
            update_failed(&backend, error.to_string());
            UPDATING.store(false, Ordering::SeqCst);
            return;
        }
    };
    let update = match updater.check().await {
        Ok(Some(update)) => update,
        Ok(None) => {
            log_line("update: none newer");
            tell(&backend, serde_json::json!({ "state": "none" }));
            UPDATING.store(false, Ordering::SeqCst);
            return;
        }
        Err(error) => {
            update_failed(&backend, error.to_string());
            UPDATING.store(false, Ordering::SeqCst);
            return;
        }
    };
    log_line(&format!("update: downloading {}", update.version));
    let mut received: u64 = 0;
    let mut told: u64 = 0;
    let for_progress = backend.clone();
    let bytes = update
        .download(
            move |chunk, total| {
                received += chunk as u64;
                if let Some(total) = total.filter(|t| *t > 0) {
                    let percent = (received * 100 / total).min(99);
                    if percent >= told + 2 {
                        told = percent;
                        tell(&for_progress, serde_json::json!({ "state": "downloading", "percent": percent }));
                    }
                }
            },
            || {},
        )
        .await;
    let bytes = match bytes {
        Ok(bytes) => bytes,
        Err(error) => {
            update_failed(&backend, error.to_string());
            UPDATING.store(false, Ordering::SeqCst);
            return;
        }
    };
    tell(&backend, serde_json::json!({ "state": "installing" }));
    // The new version replaces the backend's own files, so it stops first
    // (Windows will not replace a program that is running).
    log_line("update: installing");
    stop_backend(&backend);
    if let Err(error) = update.install(bytes) {
        log_line(&format!("update failed while installing: {error}"));
        // The backend is stopped: starting again brings the old version back.
        app.restart();
    }
    log_line("update: installed, starting again");
    app.restart();
}

/// The data folder, the same one `core/config.py` picks: PROJECT_ATHENA_DATA_DIR
/// (or the old ATHENA_LITE_DATA_DIR), else the per-user app data folder of this
/// system. The backend moves the folder from its old name on its first start
/// after the rename, beside this shell's log if that came first.
fn data_dir() -> PathBuf {
    for name in ["PROJECT_ATHENA_DATA_DIR", "ATHENA_LITE_DATA_DIR"] {
        if let Ok(dir) = std::env::var(name) {
            if !dir.trim().is_empty() {
                return PathBuf::from(dir.trim());
            }
        }
    }
    let home = std::env::var("HOME")
        .or_else(|_| std::env::var("USERPROFILE"))
        .unwrap_or_else(|_| ".".into());
    #[cfg(target_os = "macos")]
    {
        PathBuf::from(home).join("Library").join("Application Support").join(APP_NAME)
    }
    #[cfg(target_os = "windows")]
    {
        match std::env::var("APPDATA") {
            Ok(base) if !base.is_empty() => PathBuf::from(base).join(APP_NAME),
            _ => PathBuf::from(home).join("AppData").join("Roaming").join(APP_NAME),
        }
    }
    #[cfg(all(unix, not(target_os = "macos")))]
    {
        match std::env::var("XDG_DATA_HOME") {
            Ok(base) if !base.is_empty() => PathBuf::from(base).join("project-athena"),
            _ => PathBuf::from(home).join(".local").join("share").join("project-athena"),
        }
    }
}

fn log_path() -> PathBuf {
    data_dir().join("logs").join("shell.log")
}

fn log_line(message: &str) {
    let path = log_path();
    if let Some(parent) = path.parent() {
        let _ = std::fs::create_dir_all(parent);
    }
    if let Ok(mut file) = std::fs::OpenOptions::new().create(true).append(true).open(&path) {
        let secs = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .map(|d| d.as_secs())
            .unwrap_or(0);
        let _ = writeln!(file, "{secs} {message}");
    }
    #[cfg(debug_assertions)]
    eprintln!("[project-athena-shell] {message}");
}

/// Keeps one older log beside the current one.
fn rotate_log() {
    let path = log_path();
    if std::fs::metadata(&path).map(|m| m.len() > LOG_LIMIT).unwrap_or(false) {
        let _ = std::fs::rename(&path, path.with_extension("log.1"));
    }
}

/// `<resources>/backend/project-athena-backend`. ATHENA_LITE_BACKEND points
/// elsewhere while developing (anything that prints the ready line).
fn backend_path(app: &AppHandle) -> Result<PathBuf, String> {
    if let Ok(explicit) = std::env::var("ATHENA_LITE_BACKEND") {
        if !explicit.is_empty() {
            return Ok(PathBuf::from(explicit));
        }
    }
    let resources = app
        .path()
        .resource_dir()
        .map_err(|e| format!("The app's files were not found ({e})."))?;
    let name = if cfg!(windows) { "project-athena-backend.exe" } else { "project-athena-backend" };
    let path = resources.join("backend").join(name);
    if path.is_file() {
        Ok(path)
    } else {
        Err(format!("The backend is missing: {}", path.display()))
    }
}

/// One stdout line from the backend, if it is one of the two it promises.
fn parse_line(line: &str) -> Option<Ready> {
    let (event, json) = line.trim().split_once(' ')?;
    let value: serde_json::Value = serde_json::from_str(json).ok()?;
    let port = value.get("port")?.as_u64()?;
    let port = u16::try_from(port).ok().filter(|p| *p > 0)?;
    match event {
        "ATHENA_LITE_READY" => Some(Ready { port, elsewhere: false }),
        "ATHENA_LITE_RUNNING" => Some(Ready { port, elsewhere: true }),
        _ => None,
    }
}

fn start_backend(app: &AppHandle, backend: &Backend) -> Result<Ready, String> {
    let path = backend_path(app)?;
    log_line(&format!("starting {}", path.display()));
    let mut command = Command::new(&path);
    command
        .env("ATHENA_LITE_DESKTOP", "1")
        .env("ATHENA_LITE_SELF_UPDATE", if can_self_update() { "1" } else { "0" })
        .env("ATHENA_LITE_SHELL", shell_path())
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped());
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        const CREATE_NO_WINDOW: u32 = 0x0800_0000;
        command.creation_flags(CREATE_NO_WINDOW);
    }
    let mut child = command.spawn().map_err(|e| format!("The backend did not start: {e}"))?;
    let stdout = child.stdout.take().ok_or("The backend has no output.")?;
    let stderr = child.stderr.take().ok_or("The backend has no error output.")?;
    *backend.stdin.lock().unwrap() = child.stdin.take();

    // Anything the backend says on stderr (a crash before its own log starts)
    // goes to the shell log.
    std::thread::spawn(move || {
        for line in BufReader::new(stderr).lines().map_while(Result::ok) {
            log_line(&format!("backend: {line}"));
        }
    });
    let (sender, receiver) = std::sync::mpsc::channel::<Ready>();
    let for_updates = app.clone();
    std::thread::spawn(move || {
        for line in BufReader::new(stdout).lines().map_while(Result::ok) {
            if let Some(ready) = parse_line(&line) {
                let _ = sender.send(ready);
            } else if let Some(keep) = parse_background(&line) {
                set_keep_running(&for_updates, keep);
            } else if is_update_request(&line) {
                tauri::async_runtime::spawn(run_update(for_updates.clone()));
            }
            // Keep reading so the backend never blocks on a full pipe.
        }
    });

    let deadline = Instant::now() + STARTUP_TIMEOUT;
    loop {
        match receiver.recv_timeout(Duration::from_millis(200)) {
            Ok(ready) => {
                if ready.elsewhere {
                    // That backend belongs to another Project Athena; this one exits by itself.
                    backend.stdin.lock().unwrap().take();
                    let _ = child.wait();
                } else {
                    *backend.child.lock().unwrap() = Some(child);
                }
                return Ok(ready);
            }
            Err(std::sync::mpsc::RecvTimeoutError::Timeout) => {
                if let Ok(Some(status)) = child.try_wait() {
                    return Err(format!("The backend stopped while starting ({status})."));
                }
                if Instant::now() >= deadline {
                    let _ = child.kill();
                    let _ = child.wait();
                    return Err(format!(
                        "The backend did not answer within {} seconds.",
                        STARTUP_TIMEOUT.as_secs()
                    ));
                }
            }
            Err(std::sync::mpsc::RecvTimeoutError::Disconnected) => {
                let status = child.wait().map(|s| s.to_string()).unwrap_or_default();
                return Err(format!("The backend stopped while starting ({status})."));
            }
        }
    }
}

/// Close its stdin and wait; then SIGTERM (not on Windows); then kill.
fn stop_backend(backend: &Backend) {
    backend.stopping.store(true, Ordering::SeqCst);
    backend.stdin.lock().unwrap().take();
    let Some(mut child) = backend.child.lock().unwrap().take() else { return };
    log_line(&format!("stopping the backend (pid {})", child.id()));
    if wait_for(&mut child, SHUTDOWN_GRACE) {
        return;
    }
    #[cfg(unix)]
    {
        log_line("the backend is still running: SIGTERM");
        unsafe {
            libc::kill(child.id() as libc::pid_t, libc::SIGTERM);
        }
        if wait_for(&mut child, TERM_GRACE) {
            return;
        }
    }
    log_line("the backend did not stop: killing it");
    let _ = child.kill();
    let _ = child.wait();
}

fn wait_for(child: &mut Child, limit: Duration) -> bool {
    let deadline = Instant::now() + limit;
    while Instant::now() < deadline {
        match child.try_wait() {
            Ok(Some(status)) => {
                log_line(&format!("the backend stopped ({status})"));
                return true;
            }
            Ok(None) => std::thread::sleep(Duration::from_millis(100)),
            Err(_) => return false,
        }
    }
    false
}

/// When the backend stops by itself (a crash), say so and quit.
fn watch_backend(app: AppHandle, backend: Arc<Backend>) {
    std::thread::spawn(move || loop {
        std::thread::sleep(Duration::from_millis(500));
        if backend.stopping.load(Ordering::SeqCst) {
            return;
        }
        let status = {
            let mut guard = backend.child.lock().unwrap();
            match guard.as_mut().map(|c| c.try_wait()) {
                Some(Ok(Some(status))) => {
                    guard.take();
                    Some(status)
                }
                Some(Ok(None)) => None,
                _ => return,
            }
        };
        if let Some(status) = status {
            if backend.stopping.load(Ordering::SeqCst) {
                return;
            }
            log_line(&format!("the backend stopped by itself ({status})"));
            let handle = app.clone();
            let _ = app.run_on_main_thread(move || {
                fatal(&handle, &format!("Project Athena stopped working ({status})."));
            });
            return;
        }
    });
}

/// Opens a link with the system: the browser for web links, the mail app for
/// mailto:, Obsidian for obsidian:. Nothing else is handed over.
fn open_outside(url: &Url) {
    let scheme = url.scheme();
    if !matches!(scheme, "http" | "https" | "mailto" | "obsidian") {
        log_line(&format!("not opened: a {scheme}: link"));
        return;
    }
    log_line(&format!("opening a {scheme}: link outside the app"));
    let text = url.as_str();
    #[cfg(target_os = "macos")]
    let result = Command::new("open").arg(text).spawn();
    #[cfg(target_os = "windows")]
    let result = {
        use std::os::windows::process::CommandExt;
        // rundll32 hands the link to its registered program; no shell parses it.
        Command::new("rundll32")
            .args(["url.dll,FileProtocolHandler", text])
            .creation_flags(0x0800_0000)
            .spawn()
    };
    #[cfg(all(unix, not(target_os = "macos")))]
    let result = Command::new("xdg-open").arg(text).spawn();
    if let Err(error) = result {
        log_line(&format!("could not open the link: {error}"));
    }
}

/// What the window may load: the app on its own port, and in-page documents.
/// A web link goes to the system browser instead.
fn navigation_allowed(url: &Url, port: u16) -> bool {
    match url.scheme() {
        "http" | "https" => {
            url.host_str() == Some("127.0.0.1") && url.port_or_known_default() == Some(port)
        }
        "about" | "blob" => true,
        _ => false,
    }
}

/// Shows a downloaded file in Finder, Explorer or the file manager.
fn reveal(path: &std::path::Path) {
    #[cfg(target_os = "macos")]
    let _ = Command::new("open").arg("-R").arg(path).spawn();
    #[cfg(target_os = "windows")]
    let _ = {
        let mut arg = std::ffi::OsString::from("/select,");
        arg.push(path.as_os_str());
        Command::new("explorer").arg(arg).spawn()
    };
    #[cfg(all(unix, not(target_os = "macos")))]
    if let Some(folder) = path.parent() {
        let _ = Command::new("xdg-open").arg(folder).spawn();
    }
}

fn open_window(app: &AppHandle, ready: &Ready) -> tauri::Result<()> {
    let url: Url = format!("http://127.0.0.1:{}/", ready.port)
        .parse()
        .expect("a loopback address always parses");
    let port = ready.port;
    let hidden = STARTED_HIDDEN.load(Ordering::SeqCst) && KEEP_RUNNING.load(Ordering::SeqCst) && HAS_TRAY.load(Ordering::SeqCst);
    if hidden {
        log_line("started at login: the window stays hidden until Open");
        dock_icon(app, false);
    }
    let window = WebviewWindowBuilder::new(app, "main", WebviewUrl::External(url))
        .title(APP_NAME)
        .visible(!hidden)
        .inner_size(1280.0, 860.0)
        .min_inner_size(720.0, 480.0)
        // Files dropped from Finder or Explorer reach the page as ordinary
        // drop events, as in a browser.
        .disable_drag_drop_handler()
        .on_navigation(move |url| {
            if navigation_allowed(url, port) {
                return true;
            }
            open_outside(url);
            false
        })
        // One line per finished page load (the address only, never a query),
        // so the log shows whether the window got the app.
        .on_page_load(|_webview, payload| {
            if matches!(payload.event(), PageLoadEvent::Finished) {
                let url = payload.url();
                log_line(&format!(
                    "page loaded: {}://{}{}",
                    url.scheme(),
                    url.host_str().unwrap_or(""),
                    url.port().map(|p| format!(":{p}")).unwrap_or_default()
                ));
            }
        })
        // target="_blank" links and window.open: the system browser.
        .on_new_window(|url, _features| {
            open_outside(&url);
            NewWindowResponse::Deny
        })
        // Downloads go to the Downloads folder (the same name gets " (1)"),
        // and the file is shown when it is there.
        .on_download(|_webview, event| {
            match event {
                DownloadEvent::Requested { destination, .. } => {
                    log_line(&format!("download to {}", destination.display()));
                }
                DownloadEvent::Finished { path, success, .. } => {
                    log_line(&format!("download finished: {success}"));
                    if let (true, Some(path)) = (success, path) {
                        reveal(&path);
                    }
                }
                _ => {}
            }
            true
        })
        .build()?;
    // Closing the window while it keeps running only hides it.
    let for_close = app.clone();
    window.on_window_event(move |event| {
        if let WindowEvent::CloseRequested { api, .. } = event {
            if KEEP_RUNNING.load(Ordering::SeqCst) && HAS_TRAY.load(Ordering::SeqCst) {
                api.prevent_close();
                if let Some(window) = for_close.get_webview_window("main") {
                    let _ = window.hide();
                }
                dock_icon(&for_close, false);
                log_line("window closed: still running in the background");
            }
        }
    });
    Ok(())
}

/// Set by SIGTERM, SIGINT or SIGHUP (a `kill`, Ctrl+C, logging out).
#[cfg(unix)]
static ASKED_TO_QUIT: AtomicBool = AtomicBool::new(false);

#[cfg(unix)]
extern "C" fn on_quit_signal(_signal: libc::c_int) {
    ASKED_TO_QUIT.store(true, Ordering::SeqCst);
}

/// A quit signal takes the same path as closing the window, so the backend
/// is stopped the same careful way.
#[cfg(unix)]
fn quit_on_signals(app: AppHandle) {
    let handler = on_quit_signal as extern "C" fn(libc::c_int) as libc::sighandler_t;
    unsafe {
        libc::signal(libc::SIGTERM, handler);
        libc::signal(libc::SIGINT, handler);
        libc::signal(libc::SIGHUP, handler);
    }
    std::thread::spawn(move || loop {
        std::thread::sleep(Duration::from_millis(200));
        if ASKED_TO_QUIT.load(Ordering::SeqCst) {
            log_line("asked to quit by a signal");
            app.exit(0);
            return;
        }
    });
}

fn fatal(app: &AppHandle, message: &str) {
    log_line(&format!("fatal: {message}"));
    app.dialog()
        .message(format!(
            "{message}\n\nYour data was not changed. The log is in {}",
            log_path().display()
        ))
        .kind(MessageDialogKind::Error)
        .title(APP_NAME)
        .blocking_show();
    app.exit(1);
}

pub fn run() {
    rotate_log();
    let backend = Arc::new(Backend {
        child: Mutex::new(None),
        stdin: Mutex::new(None),
        stopping: AtomicBool::new(false),
    });
    let for_setup = backend.clone();
    let for_events = backend.clone();

    tauri::Builder::default()
        // First, so a second launch only brings this window forward.
        .plugin(tauri_plugin_single_instance::init(|app, _argv, _cwd| {
            log_line("a second launch: showing this window");
            show_window(app);
        }))
        .plugin(tauri_plugin_dialog::init())
        .plugin(tauri_plugin_updater::Builder::new().build())
        .manage(backend.clone())
        .setup(move |app| {
            let handle = app.handle().clone();
            let args: Vec<String> = std::env::args().collect();
            STARTED_HIDDEN.store(wants_hidden(&args), Ordering::SeqCst);
            // A Linux desktop without a tray library: no icon, and closing the window quits.
            match std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| make_tray(&handle))) {
                Ok(Ok(())) => {}
                Ok(Err(error)) => log_line(&format!("no menu bar icon: {error}")),
                Err(_) => log_line("no menu bar icon: the system has none"),
            }
            #[cfg(unix)]
            quit_on_signals(handle.clone());
            let backend = for_setup;
            // Off the main thread, so the error dialog can still be drawn.
            std::thread::spawn(move || match start_backend(&handle, &backend) {
                Ok(ready) => {
                    log_line(&format!(
                        "backend ready on port {}{}",
                        ready.port,
                        if ready.elsewhere { " (another Project Athena)" } else { "" }
                    ));
                    if !ready.elsewhere {
                        watch_backend(handle.clone(), backend.clone());
                    }
                    let for_window = handle.clone();
                    let shown = handle.run_on_main_thread(move || {
                        if let Err(error) = open_window(&for_window, &ready) {
                            fatal(&for_window, &format!("The window did not open: {error}"));
                        }
                    });
                    if shown.is_err() {
                        stop_backend(&backend);
                    }
                }
                Err(message) => {
                    let for_error = handle.clone();
                    let _ = handle.run_on_main_thread(move || fatal(&for_error, &message));
                }
            });
            Ok(())
        })
        .build(tauri::generate_context!())
        .expect("the Project Athena window could not be set up")
        .run(move |app, event| match event {
            // Closing the window, Cmd+Q, Quit from the Dock or the menu bar icon: the backend stops too.
            RunEvent::ExitRequested { .. } | RunEvent::Exit => stop_backend(&for_events),
            // Clicking the Dock icon while the window is hidden.
            #[cfg(target_os = "macos")]
            RunEvent::Reopen { .. } => show_window(app),
            _ => {
                let _ = app;
            }
        });
}

#[cfg(test)]
mod tests {
    use super::{is_update_request, navigation_allowed, parse_background, parse_line, wants_hidden, Ready};

    #[test]
    fn hears_keep_running() {
        assert_eq!(parse_background(r#"ATHENA_LITE_BACKGROUND {"keep": true}"#), Some(true));
        assert_eq!(parse_background(r#"ATHENA_LITE_BACKGROUND {"keep": false}"#), Some(false));
        assert_eq!(parse_background(r#"ATHENA_LITE_BACKGROUND {}"#), None);
        assert_eq!(parse_background(r#"ATHENA_LITE_READY {"port": 7300}"#), None);
        // The ready line is never mistaken for it, nor it for the ready line.
        assert!(parse_line(r#"ATHENA_LITE_BACKGROUND {"keep": true}"#).is_none());
    }

    #[test]
    fn starts_hidden_only_when_asked() {
        let args = |list: &[&str]| list.iter().map(|s| s.to_string()).collect::<Vec<_>>();
        assert!(wants_hidden(&args(&["project-athena", "--background"])));
        assert!(!wants_hidden(&args(&["project-athena"])));
        assert!(!wants_hidden(&args(&["--background"])));
    }

    #[test]
    fn hears_an_update_request() {
        assert!(is_update_request("ATHENA_LITE_UPDATE {}"));
        assert!(is_update_request("ATHENA_LITE_UPDATE"));
        assert!(!is_update_request("ATHENA_LITE_UPDATE_STATE {}"));
        assert!(!is_update_request("ATHENA_LITE_READY {\"port\": 7300}"));
    }

    #[test]
    fn reads_the_ready_line() {
        let ready = parse_line(r#"ATHENA_LITE_READY {"port": 7300, "pid": 42}"#).unwrap();
        assert_eq!(ready, Ready { port: 7300, elsewhere: false });
    }

    #[test]
    fn reads_another_instance() {
        let ready = parse_line(r#"ATHENA_LITE_RUNNING {"port": 7301}"#).unwrap();
        assert_eq!(ready, Ready { port: 7301, elsewhere: true });
    }

    #[test]
    fn ignores_other_lines() {
        assert!(parse_line("Project Athena 0.1.0 on http://127.0.0.1:7300").is_none());
        assert!(parse_line("ATHENA_LITE_READY not-json").is_none());
        assert!(parse_line(r#"ATHENA_LITE_READY {"pid": 1}"#).is_none());
        assert!(parse_line(r#"ATHENA_LITE_READY {"port": 0}"#).is_none());
        assert!(parse_line(r#"ATHENA_LITE_READY {"port": 70000}"#).is_none());
        assert!(parse_line("").is_none());
    }

    #[test]
    fn the_window_stays_on_the_app() {
        let ok = |s: &str| navigation_allowed(&s.parse().unwrap(), 7300);
        assert!(ok("http://127.0.0.1:7300/#/chat"));
        assert!(ok("about:blank"));
        assert!(!ok("data:text/html,hi"));
        assert!(!ok("http://127.0.0.1:7301/"));
        assert!(!ok("http://localhost:7300/"));
        assert!(!ok("https://example.com/"));
        assert!(!ok("file:///etc/hosts"));
        assert!(!ok("obsidian://open?vault=Notes"));
    }
}
