//! Updating the app (docs/PLAN-mobile.md, stage 7).
//!
//! - Android: the computer keeps the latest release's APK (src/phoneapp.py). The app downloads it
//!   from the computer with its device key (`/api/devices/app.apk`), into its own cache, checks the
//!   size and the SHA-256 the computer sends with it, and hands it to Android's installer
//!   (InstallPlugin.kt). Android asks the person, and installs it only when it is signed with the
//!   same key as the app on the phone.
//! - iPhone: updates come from TestFlight; the app opens it.

use std::path::{Path, PathBuf};
use std::time::Duration;

use futures_util::StreamExt;
use sha2::{Digest, Sha256};
use tokio::io::AsyncWriteExt;

/// No real APK comes near this; a larger answer is not an APK.
pub const MAX_APK: u64 = 300_000_000;
pub const FILE: &str = "Project-Athena-update.apk";

/// A SHA-256 as the computer sends it: 64 hex digits.
pub fn valid_sha(text: &str) -> bool {
    text.len() == 64 && text.bytes().all(|b| b.is_ascii_hexdigit())
}

/// Download the APK from the computer into `dir`, checked. Returns its path.
pub async fn download(client: &reqwest::Client, url: &str, key: &str, dir: &Path) -> Result<PathBuf, String> {
    let answer = client
        .get(format!("{url}/api/devices/app.apk"))
        .bearer_auth(key)
        .timeout(Duration::from_secs(15 * 60))
        .send()
        .await
        .map_err(|_| "Can't reach the computer.".to_string())?;
    let status = answer.status();
    if !status.is_success() {
        let body: serde_json::Value = answer.json().await.unwrap_or_default();
        return Err(body["message"].as_str().map(str::to_string).unwrap_or_else(|| format!("The computer answered {status}.")));
    }
    let want = answer
        .headers()
        .get("x-athena-sha256")
        .and_then(|v| v.to_str().ok())
        .map(str::to_ascii_lowercase)
        .filter(|v| valid_sha(v))
        .ok_or("The computer did not say the update's checksum.")?;
    if answer.content_length().unwrap_or(0) > MAX_APK {
        return Err("The update is larger than expected.".into());
    }
    tokio::fs::create_dir_all(dir).await.map_err(|e| e.to_string())?;
    let part = dir.join(format!("{FILE}.part"));
    let done = dir.join(FILE);
    let mut file = tokio::fs::File::create(&part).await.map_err(|e| e.to_string())?;
    let mut hash = Sha256::new();
    let mut size: u64 = 0;
    let mut stream = answer.bytes_stream();
    while let Some(chunk) = stream.next().await {
        let chunk = chunk.map_err(|_| "The download stopped. Try again.".to_string())?;
        size += chunk.len() as u64;
        if size > MAX_APK {
            drop(file);
            let _ = tokio::fs::remove_file(&part).await;
            return Err("The update is larger than expected.".into());
        }
        hash.update(&chunk);
        file.write_all(&chunk).await.map_err(|e| e.to_string())?;
    }
    file.flush().await.map_err(|e| e.to_string())?;
    drop(file);
    if hex(hash.finalize().as_slice()) != want {
        let _ = tokio::fs::remove_file(&part).await;
        return Err("The update did not arrive whole. Try again.".into());
    }
    tokio::fs::rename(&part, &done).await.map_err(|e| e.to_string())?;
    Ok(done)
}

fn hex(bytes: &[u8]) -> String {
    bytes.iter().map(|b| format!("{b:02x}")).collect()
}

/// Remove what an earlier update left in the cache.
pub fn clean(dir: &Path) {
    let _ = std::fs::remove_file(dir.join(FILE));
    let _ = std::fs::remove_file(dir.join(format!("{FILE}.part")));
}

/// Open TestFlight, where the iPhone app's updates are.
#[cfg(target_os = "ios")]
pub fn open_testflight() {
    use objc2::msg_send;
    use objc2::runtime::{AnyClass, AnyObject};
    use objc2_foundation::{NSString, NSURL};

    unsafe {
        let Some(app_class) = AnyClass::get(c"UIApplication") else { return };
        let Some(dict_class) = AnyClass::get(c"NSDictionary") else { return };
        let shared: *mut AnyObject = msg_send![app_class, sharedApplication];
        let Some(shared) = shared.as_ref() else { return };
        let Some(url) = NSURL::URLWithString(&NSString::from_str("itms-beta://")) else { return };
        let options: *mut AnyObject = msg_send![dict_class, dictionary];
        let none: *mut AnyObject = std::ptr::null_mut();
        let _: () = msg_send![shared, openURL: &*url, options: options, completionHandler: none];
    }
}

/// True when this iPhone app came from TestFlight (its receipt is a sandbox receipt), so updates
/// are there too. An app installed from Xcode has none.
#[cfg(target_os = "ios")]
pub fn from_testflight() -> bool {
    use objc2::msg_send;
    use objc2::runtime::{AnyClass, AnyObject};
    use objc2_foundation::NSString;

    unsafe {
        let Some(bundle_class) = AnyClass::get(c"NSBundle") else { return false };
        let bundle: *mut AnyObject = msg_send![bundle_class, mainBundle];
        let Some(bundle) = bundle.as_ref() else { return false };
        let receipt: *mut AnyObject = msg_send![bundle, appStoreReceiptURL];
        let Some(receipt) = receipt.as_ref() else { return false };
        let name: *mut NSString = msg_send![receipt, lastPathComponent];
        name.as_ref().is_some_and(|n| n.to_string() == "sandboxReceipt")
    }
}

#[cfg(not(target_os = "ios"))]
pub fn from_testflight() -> bool {
    false
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn checksums_are_64_hex_digits() {
        assert!(valid_sha(&"a".repeat(64)));
        assert!(!valid_sha(&"a".repeat(63)));
        assert!(!valid_sha(&"g".repeat(64)));
        assert_eq!(hex(Sha256::digest(b"abc").as_slice()), "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad");
    }
}
