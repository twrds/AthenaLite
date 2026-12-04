//! Project Athena for iPhone and Android.
//!
//! The app's own screens (ui/: Connect, Sign in, Can't reach, the app lock) ask the computer
//! for its version and sign this phone in with the six-digit code, as `"client": "app"`, so
//! the computer hands back the device key instead of a cookie. The key goes to the Keychain
//! (or the app's private storage on Android, store.rs). Then the relay (relay.rs) starts on
//! the phone's loopback and the window opens the computer's own pages through it.

mod keyboard;
mod relay;
mod share;
mod store;
#[cfg_attr(not(target_os = "android"), allow(dead_code))]
mod update;

use std::sync::Mutex;
use std::time::Duration;

use serde::Serialize;
use serde_json::{json, Value};
use tauri::{AppHandle, Manager, State, Url};

/// The oldest computer this app works with. The computer says the oldest app it works with
/// (`/api/version`, `minApp`).
pub const MIN_COMPUTER: &str = "0.9.0";

#[derive(Default)]
struct Shared {
    relay: Mutex<Option<relay::Relay>>,
    /// Where the app's own screens are (tauri://localhost on iPhone, http://tauri.localhost on Android).
    home: Mutex<Option<Url>>,
    /// A projectathena:// link not yet read by the app's screens (`pending_link`).
    link: Mutex<Option<String>>,
}

/// The app's own screens when the window could not say (on Android it has no address yet at setup).
const HOME: &str = if cfg!(target_os = "android") { "http://tauri.localhost/index.html" } else { "tauri://localhost/index.html" };

#[derive(Debug, Serialize)]
pub struct Failure {
    kind: String,
    message: String,
}

fn fail(kind: &str, message: impl Into<String>) -> Failure {
    Failure { kind: kind.to_string(), message: message.into() }
}

/// "1.2.3" as numbers, so 0.10.0 is newer than 0.9.0. Anything after a dash is left out.
pub fn version_parts(text: &str) -> (u64, u64, u64) {
    let core = text.trim().trim_start_matches('v').split(['-', '+']).next().unwrap_or("");
    let mut parts = core.split('.').map(|p| p.parse::<u64>().unwrap_or(0));
    (parts.next().unwrap_or(0), parts.next().unwrap_or(0), parts.next().unwrap_or(0))
}

/// The address as typed, made whole: `mini.tail1234.ts.net` becomes https://mini.tail1234.ts.net.
pub fn clean_address(typed: &str) -> Result<String, Failure> {
    let typed = typed.trim().trim_end_matches('/');
    if typed.is_empty() {
        return Err(fail("address", "Type the address the computer shows in Settings, Other devices."));
    }
    let whole = if typed.contains("://") { typed.to_string() } else { format!("https://{typed}") };
    let url = Url::parse(&whole).map_err(|_| fail("address", "That address does not look right. Check it on the computer."))?;
    if !matches!(url.scheme(), "http" | "https") || url.host_str().is_none() {
        return Err(fail("address", "That address does not look right. Check it on the computer."));
    }
    let mut text = format!("{}://{}", url.scheme(), url.host_str().unwrap_or_default());
    if let Some(port) = url.port() {
        text.push_str(&format!(":{port}"));
    }
    Ok(text)
}

fn app_version(app: &AppHandle) -> String {
    app.package_info().version.to_string()
}

#[tauri::command]
fn saved(app: AppHandle) -> Value {
    let saved = store::load(&app);
    json!({
        "url": saved.url,
        "computer": saved.computer,
        "device": saved.device,
        "lock": saved.lock,
        "signedIn": !saved.url.is_empty() && store::key(&app).is_some(),
        "appVersion": app_version(&app),
        "mobile": cfg!(mobile),
        "platform": if cfg!(target_os = "android") { "android" } else if cfg!(target_os = "ios") { "ios" } else { "desktop" },
        "testflight": update::from_testflight(),
    })
}

/// Reach the computer and check that it and this app work together.
#[tauri::command]
async fn check(app: AppHandle, url: String) -> Result<Value, Failure> {
    let url = clean_address(&url)?;
    let client = relay::client();
    let answer = client
        .get(format!("{url}/api/version"))
        .timeout(Duration::from_secs(10))
        .send()
        .await
        .map_err(|_| fail("unreachable", "Can't reach the computer."))?;
    if answer.status() == reqwest::StatusCode::NOT_FOUND {
        return Err(fail("update-computer", "Update Project Athena on the computer. This app needs version 0.9.0 or later."));
    }
    let info: Value = answer.json().await.map_err(|_| fail("not-athena", "That address does not answer like Project Athena."))?;
    let version = info["version"].as_str().unwrap_or("0").to_string();
    let min_app = info["minApp"].as_str().unwrap_or("0");
    if version_parts(&version) < version_parts(MIN_COMPUTER) {
        return Err(fail("update-computer", format!("Update Project Athena on the computer. This app needs version {MIN_COMPUTER} or later.")));
    }
    if version_parts(&app_version(&app)) < version_parts(min_app) {
        return Err(fail("update-app", format!("Update this app. The computer needs version {min_app} or later.")));
    }
    let session: Value = match client.get(format!("{url}/api/session")).timeout(Duration::from_secs(10)).send().await {
        Ok(answer) => answer.json().await.unwrap_or(Value::Null),
        Err(_) => Value::Null,
    };
    Ok(json!({ "url": url, "version": version, "computer": session["computer"].as_str().unwrap_or("") }))
}

#[tauri::command]
async fn sign_in(app: AppHandle, url: String, code: String, name: String) -> Result<Value, Failure> {
    let url = clean_address(&url)?;
    let code: String = code.chars().filter(|c| c.is_ascii_digit()).collect();
    if code.len() != 6 {
        return Err(fail("bad-code", "The code has six digits."));
    }
    let answer = relay::client()
        .post(format!("{url}/api/devices/signin"))
        .timeout(Duration::from_secs(15))
        .json(&json!({ "code": code, "name": name.trim(), "client": "app" }))
        .send()
        .await
        .map_err(|_| fail("unreachable", "Can't reach the computer."))?;
    let ok = answer.status().is_success();
    let body: Value = answer.json().await.unwrap_or(Value::Null);
    if !ok {
        let error = &body["error"];
        return Err(fail(error["kind"].as_str().unwrap_or("unknown"), error["message"].as_str().unwrap_or("Signing in did not work. Try again.")));
    }
    let key = body["key"].as_str().filter(|k| !k.is_empty()).ok_or_else(|| {
        fail("update-computer", format!("Update Project Athena on the computer. This app needs version {MIN_COMPUTER} or later."))
    })?;
    store::set_key(&app, Some(key)).map_err(|e| fail("keychain", format!("The key could not be kept on this phone: {e}")))?;
    let mut saved = store::load(&app);
    saved.url = url;
    saved.device = body["device"]["name"].as_str().unwrap_or("").to_string();
    store::save(&app, &saved).map_err(|e| fail("store", e))?;
    Ok(json!({ "device": body["device"] }))
}

#[tauri::command]
fn remember_computer(app: AppHandle, computer: String) -> Result<(), Failure> {
    let mut saved = store::load(&app);
    saved.computer = computer;
    store::save(&app, &saved).map_err(|e| fail("store", e))
}

#[tauri::command]
fn set_lock(app: AppHandle, on: bool) -> Result<(), Failure> {
    let mut saved = store::load(&app);
    saved.lock = on;
    store::save(&app, &saved).map_err(|e| fail("store", e))
}

/// Forget the key here (signed out on the computer, or Use another computer).
#[tauri::command]
fn forget(app: AppHandle, state: State<'_, Shared>, computer: bool) -> Result<(), Failure> {
    stop_relay(&state);
    store::set_key(&app, None).map_err(|e| fail("keychain", e))?;
    if computer {
        store::save(&app, &store::Saved::default()).map_err(|e| fail("store", e))?;
    }
    Ok(())
}

fn stop_relay(state: &Shared) {
    if let Some(running) = state.relay.lock().unwrap().take() {
        running.stop();
    }
}

fn go_home(app: &AppHandle, hash: &str) {
    let stored = app.state::<Shared>().home.lock().unwrap().clone();
    let Some(mut url) = stored.or_else(|| Url::parse(HOME).ok()) else { return };
    url.set_fragment(Some(hash));
    if let Some(window) = app.get_webview_window("main") {
        let _ = window.navigate(url);
    }
}

/// Start the relay and open the computer's pages in the window.
#[tauri::command]
async fn open(app: AppHandle, state: State<'_, Shared>) -> Result<(), Failure> {
    let saved = store::load(&app);
    let key = store::key(&app).ok_or_else(|| fail("signin", "Sign in to the computer first."))?;
    if saved.url.is_empty() {
        return Err(fail("signin", "Connect to the computer first."));
    }
    stop_relay(&state);
    let handle = app.clone();
    let running = relay::start(&saved.url, &key, share::root(&app), move |event| {
        let app = handle.clone();
        match event {
            relay::Event::SignedOut => {
                let _ = store::set_key(&app, None);
                go_home(&app, "signedout");
            }
            relay::Event::Unreachable => go_home(&app, "unreachable"),
        }
    })
    .await
    .map_err(|e| fail("relay", format!("The app could not start its connection: {e}")))?;
    let start = Url::parse(&running.start_url()).map_err(|e| fail("relay", e.to_string()))?;
    *state.relay.lock().unwrap() = Some(running);
    let window = app.get_webview_window("main").ok_or_else(|| fail("window", "The app's window is missing."))?;
    window.navigate(start).map_err(|e| fail("window", e.to_string()))
}

/// A `projectathena://connect?url=...&code=...` link (the QR code on the computer) is kept for the
/// app's own screens, which connect and sign in with it. They ask for it when they start
/// (`pending_link`), so a link that opened the app before its window was ready is not lost.
///
/// `projectathena://share` says something was shared from another app (share.rs): the
/// computer's page, if it is open, is told to look; otherwise it looks when it opens.
fn take_link(app: &AppHandle, link: &Url) {
    if link.scheme() != "projectathena" {
        return;
    }
    if link.host_str() == Some("share") {
        if app.state::<Shared>().relay.lock().unwrap().is_some() {
            if let Some(window) = app.get_webview_window("main") {
                let _ = window.eval("window.dispatchEvent(new Event('athena:share'))");
            }
        }
        return;
    }
    let state = app.state::<Shared>();
    *state.link.lock().unwrap() = Some(link.to_string());
    stop_relay(&state);
    go_home(app, "link");
}

/// The oldest share from another app, for the computer's page: its text and files.
#[tauri::command]
fn pending_share(app: AppHandle) -> Option<Value> {
    let root = share::root(&app)?;
    let (id, shared) = share::oldest(&root)?;
    Some(share::describe(&root, &id, &shared))
}

/// The page sent, saved or put aside a share: it is removed from the phone.
#[tauri::command]
fn finish_share(app: AppHandle, id: String) {
    if let Some(root) = share::root(&app) {
        share::finish(&root, &id);
    }
}

/// Update this app (update.rs). Android: download the new app from the computer and hand it to
/// Android's installer; `{"allow": true}` means Android first asked the person to let the app
/// install apps. iPhone: open TestFlight.
#[tauri::command]
async fn update_app(app: AppHandle) -> Result<Value, Failure> {
    #[cfg(target_os = "ios")]
    {
        app.run_on_main_thread(update::open_testflight).map_err(|e| fail("update", e.to_string()))?;
        Ok(json!({ "started": true }))
    }
    #[cfg(target_os = "android")]
    {
        let saved = store::load(&app);
        let key = store::key(&app).ok_or_else(|| fail("signin", "Sign in to the computer first."))?;
        let dir = app.path().app_cache_dir().map_err(|e| fail("update", e.to_string()))?.join("update");
        update::clean(&dir);
        let path = update::download(&relay::client(), &saved.url, &key, &dir).await.map_err(|m| fail("update", m))?;
        let installer = app.state::<Installer<tauri::Wry>>();
        installer
            .0
            .run_mobile_plugin_async::<Value>("install", json!({ "path": path.to_string_lossy() }))
            .await
            .map_err(|e| fail("update", e.to_string()))
    }
    #[cfg(not(mobile))]
    {
        let _ = app;
        Err(fail("update", "Update the app on the phone."))
    }
}

/// Android's installer, in the app's own Kotlin (InstallPlugin.kt).
#[cfg(target_os = "android")]
struct Installer<R: tauri::Runtime>(tauri::plugin::PluginHandle<R>);

fn installer<R: tauri::Runtime>() -> tauri::plugin::TauriPlugin<R> {
    tauri::plugin::Builder::new("installer")
        .setup(|_app, _api| {
            #[cfg(target_os = "android")]
            {
                let handle = _api.register_android_plugin("app.athenalite.mobile", "InstallPlugin")?;
                _app.manage(Installer(handle));
            }
            Ok(())
        })
        .build()
}

/// The link waiting for the app's screens, once.
#[tauri::command]
fn pending_link(state: State<'_, Shared>) -> Option<String> {
    state.link.lock().unwrap().take()
}

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    #[allow(unused_mut)]
    let mut builder = tauri::Builder::default()
        .plugin(tauri_plugin_deep_link::init())
        .plugin(tauri_plugin_notification::init())
        .plugin(installer());
    #[cfg(mobile)]
    {
        builder = builder.plugin(tauri_plugin_biometric::init()).plugin(tauri_plugin_haptics::init());
    }
    builder
        .manage(Shared::default())
        .invoke_handler(tauri::generate_handler![saved, check, sign_in, remember_computer, set_lock, forget, open, pending_link, pending_share, finish_share, update_app])
        .setup(|app| {
            use tauri_plugin_deep_link::DeepLinkExt;

            let handle = app.handle().clone();
            if let Some(window) = app.get_webview_window("main") {
                keyboard::hide_form_bar(&window);
                if let Ok(mut home) = window.url() {
                    home.set_fragment(None);
                    home.set_query(None);
                    *app.state::<Shared>().home.lock().unwrap() = Some(home);
                }
            }
            let links = handle.clone();
            app.deep_link().on_open_url(move |event| {
                if let Some(link) = event.urls().first() {
                    take_link(&links, link);
                }
            });
            if let Ok(Some(urls)) = app.deep_link().get_current() {
                if let Some(link) = urls.first() {
                    take_link(&handle, link);
                }
            }
            Ok(())
        })
        .run(tauri::generate_context!())
        .expect("Project Athena could not start");
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn versions_compare_as_numbers() {
        assert!(version_parts("0.10.0") > version_parts("0.9.0"));
        assert_eq!(version_parts("v0.9.1-beta"), (0, 9, 1));
        assert!(version_parts("") < version_parts(MIN_COMPUTER));
    }

    #[test]
    fn addresses_are_made_whole() {
        assert_eq!(clean_address("mini.tail1234.ts.net").unwrap(), "https://mini.tail1234.ts.net");
        assert_eq!(clean_address(" https://mini.tail1234.ts.net/ ").unwrap(), "https://mini.tail1234.ts.net");
        assert_eq!(clean_address("http://100.64.0.2:7300/").unwrap(), "http://100.64.0.2:7300");
        assert_eq!(clean_address("").unwrap_err().kind, "address");
        assert_eq!(clean_address("ftp://x").unwrap_err().kind, "address");
    }
}
