fn main() {
    // The app's own commands need a permission (capabilities/), so only the app's own screens
    // reach them; the computer's pages, shown through the relay, do not.
    tauri_build::try_build(tauri_build::Attributes::new().app_manifest(
        tauri_build::AppManifest::new().commands(&["saved", "check", "sign_in", "remember_computer", "set_lock", "forget", "open", "pending_link", "pending_share", "finish_share", "update_app"]),
    ))
    .expect("the build script runs");
}
