//! What the app keeps: the computer's address and the app lock setting in a small file in the
//! app's own folder, and the device key in the Keychain (iPhone, and a Mac when trying it out)
//! or in the app's private storage (Android), which no other app can read.

use std::fs;
use std::path::PathBuf;

use serde::{Deserialize, Serialize};
use tauri::{AppHandle, Manager};

#[derive(Clone, Debug, Default, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct Saved {
    /// The computer's address, such as https://mini.tail1234.ts.net.
    #[serde(default)]
    pub url: String,
    /// The computer's own name, as it last said (`/api/session`).
    #[serde(default)]
    pub computer: String,
    /// This phone's name on the computer.
    #[serde(default)]
    pub device: String,
    /// Ask for Face ID or a fingerprint when the app opens.
    #[serde(default)]
    pub lock: bool,
}

fn folder(app: &AppHandle) -> Option<PathBuf> {
    let dir = app.path().app_data_dir().ok()?;
    fs::create_dir_all(&dir).ok()?;
    Some(dir)
}

pub fn load(app: &AppHandle) -> Saved {
    folder(app)
        .and_then(|dir| fs::read(dir.join("connection.json")).ok())
        .and_then(|bytes| serde_json::from_slice(&bytes).ok())
        .unwrap_or_default()
}

pub fn save(app: &AppHandle, saved: &Saved) -> Result<(), String> {
    let dir = folder(app).ok_or("The app could not open its own folder.")?;
    let bytes = serde_json::to_vec_pretty(saved).map_err(|e| e.to_string())?;
    fs::write(dir.join("connection.json"), bytes).map_err(|e| e.to_string())
}

const SERVICE: &str = "Project Athena";
const ACCOUNT: &str = "device-key";

#[cfg(any(target_os = "ios", target_os = "macos"))]
pub fn key(_app: &AppHandle) -> Option<String> {
    keyring::Entry::new(SERVICE, ACCOUNT).ok()?.get_password().ok().filter(|k| !k.is_empty())
}

#[cfg(any(target_os = "ios", target_os = "macos"))]
pub fn set_key(_app: &AppHandle, key: Option<&str>) -> Result<(), String> {
    let entry = keyring::Entry::new(SERVICE, ACCOUNT).map_err(|e| e.to_string())?;
    match key {
        Some(value) => entry.set_password(value).map_err(|e| e.to_string()),
        None => match entry.delete_credential() {
            Ok(()) | Err(keyring::Error::NoEntry) => Ok(()),
            Err(e) => Err(e.to_string()),
        },
    }
}

#[cfg(not(any(target_os = "ios", target_os = "macos")))]
pub fn key(app: &AppHandle) -> Option<String> {
    let _ = (SERVICE, ACCOUNT);
    let dir = folder(app)?;
    fs::read_to_string(dir.join("device.key")).ok().map(|k| k.trim().to_string()).filter(|k| !k.is_empty())
}

#[cfg(not(any(target_os = "ios", target_os = "macos")))]
pub fn set_key(app: &AppHandle, key: Option<&str>) -> Result<(), String> {
    let dir = folder(app).ok_or("The app could not open its own folder.")?;
    let path = dir.join("device.key");
    match key {
        Some(value) => fs::write(path, value).map_err(|e| e.to_string()),
        None => match fs::remove_file(path) {
            Ok(()) => Ok(()),
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => Ok(()),
            Err(e) => Err(e.to_string()),
        },
    }
}
