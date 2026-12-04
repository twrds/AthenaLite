// The phone app's entry on a computer (for trying it out); on a phone, lib.rs's run() is the entry.
#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

fn main() {
    project_athena_mobile_lib::run()
}
