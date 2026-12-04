//! What other apps share to Project Athena (docs/PLAN-mobile.md, stage 6).
//!
//! The phone's own part writes each share into an inbox folder, one folder per share named
//! `<milliseconds>-<random>`: the files, then `share.json` last, so a folder without it is still
//! being written.
//!
//! - iPhone: the Share extension (gen/apple/ShareExtension) writes into the App Group's folder,
//!   which the app and the extension both read.
//! - Android: MainActivity copies what was shared into the app's cache.
//!
//! The computer's page asks for the oldest share (`pending_share`), reads its files from the relay
//! (`/__athena/share/<id>/<n>`, so nothing leaves the phone until the person picks where it goes),
//! and says when it is done with it (`finish_share`).

use std::fs;
use std::path::{Path, PathBuf};
use std::time::{Duration, SystemTime};

use serde::Deserialize;
use serde_json::{json, Value};

pub const APP_GROUP: &str = "group.app.athenalite.mobile";
const INBOX: &str = "share-inbox";
const MANIFEST: &str = "share.json";
/// A share nobody opened in this long is removed.
const KEEP: Duration = Duration::from_secs(24 * 60 * 60);

#[derive(Debug, Deserialize)]
pub struct Item {
    pub name: String,
    #[serde(default, rename = "type")]
    pub kind: String,
    pub file: String,
}

#[derive(Debug, Deserialize)]
pub struct Shared {
    #[serde(default)]
    pub text: String,
    #[serde(default)]
    pub files: Vec<Item>,
}

/// A share's folder name: letters, digits and dashes only, so it can never leave the inbox.
pub fn valid_id(id: &str) -> bool {
    !id.is_empty() && id.len() <= 64 && id.chars().all(|c| c.is_ascii_alphanumeric() || c == '-')
}

/// A file's name inside its share folder: one plain name, never a path.
fn plain(name: &str) -> bool {
    !name.is_empty() && name != "." && name != ".." && !name.contains(['/', '\\']) && name != MANIFEST
}

fn read(root: &Path, id: &str) -> Option<Shared> {
    if !valid_id(id) {
        return None;
    }
    let bytes = fs::read(root.join(id).join(MANIFEST)).ok()?;
    serde_json::from_slice(&bytes).ok()
}

fn old(path: &Path) -> bool {
    path.metadata()
        .and_then(|m| m.modified())
        .ok()
        .and_then(|t| SystemTime::now().duration_since(t).ok())
        .is_some_and(|age| age > KEEP)
}

/// The oldest finished share, removing those left for more than a day.
pub fn oldest(root: &Path) -> Option<(String, Shared)> {
    let mut ids: Vec<String> = fs::read_dir(root)
        .ok()?
        .filter_map(|entry| entry.ok())
        .filter(|entry| entry.path().is_dir())
        .filter_map(|entry| entry.file_name().into_string().ok())
        .filter(|id| valid_id(id))
        .collect();
    ids.sort();
    for id in ids {
        let folder = root.join(&id);
        if old(&folder) {
            let _ = fs::remove_dir_all(&folder);
            continue;
        }
        if let Some(shared) = read(root, &id) {
            if !shared.text.trim().is_empty() || !shared.files.is_empty() {
                return Some((id, shared));
            }
            let _ = fs::remove_dir_all(&folder);
        }
    }
    None
}

/// What the page sees: the text, and each file's name, type, size and where the relay serves it.
pub fn describe(root: &Path, id: &str, shared: &Shared) -> Value {
    let files: Vec<Value> = shared
        .files
        .iter()
        .enumerate()
        .filter(|(_, item)| plain(&item.file))
        .map(|(n, item)| {
            let size = fs::metadata(root.join(id).join(&item.file)).map(|m| m.len()).unwrap_or(0);
            json!({ "name": item.name, "type": item.kind, "size": size, "url": format!("/__athena/share/{id}/{n}") })
        })
        .collect();
    json!({ "id": id, "text": shared.text, "files": files })
}

/// The `n`th file of a share, with its type, for the relay.
pub fn file(root: &Path, id: &str, n: usize) -> Option<(PathBuf, String)> {
    let shared = read(root, id)?;
    let item = shared.files.get(n)?;
    if !plain(&item.file) {
        return None;
    }
    let kind = if item.kind.is_empty() { "application/octet-stream".to_string() } else { item.kind.clone() };
    Some((root.join(id).join(&item.file), kind))
}

/// The page is done with a share (sent, saved or put aside): it goes.
pub fn finish(root: &Path, id: &str) {
    if valid_id(id) {
        let _ = fs::remove_dir_all(root.join(id));
    }
}

/// Where the inbox is on this phone.
pub fn root(app: &tauri::AppHandle) -> Option<PathBuf> {
    #[cfg(target_os = "ios")]
    {
        let _ = app;
        group_folder().map(|dir| dir.join(INBOX))
    }
    #[cfg(target_os = "android")]
    {
        use tauri::Manager;
        app.path().app_cache_dir().ok().map(|dir| dir.join(INBOX))
    }
    #[cfg(not(any(target_os = "ios", target_os = "android")))]
    {
        use tauri::Manager;
        app.path().app_data_dir().ok().map(|dir| dir.join(INBOX))
    }
}

/// The App Group's folder, shared by the app and its Share extension.
#[cfg(target_os = "ios")]
fn group_folder() -> Option<PathBuf> {
    use objc2_foundation::{NSFileManager, NSString};
    let manager = NSFileManager::defaultManager();
    let url = manager.containerURLForSecurityApplicationGroupIdentifier(&NSString::from_str(APP_GROUP))?;
    let path = url.path()?;
    Some(PathBuf::from(path.to_string()))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn inbox(name: &str) -> PathBuf {
        let dir = std::env::temp_dir().join(format!("athena-share-test-{name}-{}", std::process::id()));
        let _ = fs::remove_dir_all(&dir);
        fs::create_dir_all(&dir).unwrap();
        dir
    }

    fn put(root: &Path, id: &str, manifest: &str, files: &[(&str, &[u8])]) {
        let folder = root.join(id);
        fs::create_dir_all(&folder).unwrap();
        for (name, bytes) in files {
            fs::write(folder.join(name), bytes).unwrap();
        }
        if !manifest.is_empty() {
            fs::write(folder.join(MANIFEST), manifest).unwrap();
        }
    }

    #[test]
    fn ids_and_names_stay_inside_the_inbox() {
        assert!(valid_id("1733312000000-a1b2c3"));
        for bad in ["", "..", "a/b", "a\\b", "a.b", &"x".repeat(65)] {
            assert!(!valid_id(bad), "{bad}");
        }
        assert!(plain("photo.jpg"));
        for bad in ["", ".", "..", "../x", "a/b", "share.json"] {
            assert!(!plain(bad), "{bad}");
        }
    }

    #[test]
    fn the_oldest_finished_share_comes_first() {
        let root = inbox("oldest");
        put(&root, "2000-b", r#"{"text":"second","files":[]}"#, &[]);
        put(&root, "1000-a", r#"{"text":"","files":[{"name":"Photo.jpg","type":"image/jpeg","file":"0.jpg"}]}"#, &[("0.jpg", b"jpeg")]);
        put(&root, "0500-z", "", &[("0.jpg", b"still being written")]);
        let (id, shared) = oldest(&root).unwrap();
        assert_eq!(id, "1000-a");
        let seen = describe(&root, &id, &shared);
        assert_eq!(seen["files"][0]["name"], "Photo.jpg");
        assert_eq!(seen["files"][0]["size"], 4);
        assert_eq!(seen["files"][0]["url"], "/__athena/share/1000-a/0");
        let (path, kind) = file(&root, &id, 0).unwrap();
        assert_eq!(fs::read(path).unwrap(), b"jpeg");
        assert_eq!(kind, "image/jpeg");
        assert!(file(&root, &id, 1).is_none());
        finish(&root, &id);
        assert_eq!(oldest(&root).unwrap().0, "2000-b");
        assert!(root.join("0500-z").exists(), "a share still being written stays");
        let _ = fs::remove_dir_all(&root);
    }

    #[test]
    fn a_manifest_cannot_point_outside_its_folder() {
        let root = inbox("escape");
        fs::write(root.join("secret"), b"no").unwrap();
        put(&root, "1-a", r#"{"files":[{"name":"x","type":"","file":"../secret"}]}"#, &[]);
        let (id, shared) = oldest(&root).unwrap();
        assert!(file(&root, &id, 0).is_none());
        assert_eq!(describe(&root, &id, &shared)["files"].as_array().unwrap().len(), 0);
        finish(&root, "../");
        assert!(root.join("secret").exists());
        let _ = fs::remove_dir_all(&root);
    }

    #[test]
    fn an_empty_share_is_dropped() {
        let root = inbox("empty");
        put(&root, "1-a", r#"{"text":"  ","files":[]}"#, &[]);
        assert!(oldest(&root).is_none());
        assert!(!root.join("1-a").exists());
        let _ = fs::remove_dir_all(&root);
    }
}
