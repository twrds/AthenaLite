//! The keyboard on iPhone: no form bar.
//!
//! A web view puts a bar with up, down and a check mark above the keyboard for every field (the
//! "input accessory view"). Native apps have none, and in Project Athena it only pushes the chat box
//! up. The view that takes the typing (WKContentView, inside the web view's scroll view) is given a
//! subclass of its own whose `inputAccessoryView` is nil. The class is made once and reused.

#[cfg(target_os = "ios")]
pub fn hide_form_bar(window: &tauri::WebviewWindow) {
    let _ = window.with_webview(|webview| unsafe { strip(webview.inner().cast()) });
}

#[cfg(not(target_os = "ios"))]
pub fn hide_form_bar(_window: &tauri::WebviewWindow) {}

#[cfg(target_os = "ios")]
unsafe fn strip(webview: *mut objc2::runtime::AnyObject) {
    use std::ffi::CString;

    use objc2::runtime::{AnyClass, AnyObject, ClassBuilder, Sel};
    use objc2::{msg_send, sel};

    unsafe extern "C-unwind" fn no_bar(_this: &AnyObject, _cmd: Sel) -> *mut AnyObject {
        std::ptr::null_mut()
    }

    let Some(webview) = webview.as_ref() else { return };
    let scroll: *mut AnyObject = msg_send![webview, scrollView];
    let Some(scroll) = scroll.as_ref() else { return };
    let views: *mut AnyObject = msg_send![scroll, subviews];
    let Some(views) = views.as_ref() else { return };
    let count: usize = msg_send![views, count];
    for n in 0..count {
        let view: *mut AnyObject = msg_send![views, objectAtIndex: n];
        let Some(found) = view.as_ref() else { continue };
        let class = found.class();
        let name = class.name().to_string_lossy().into_owned();
        if !name.starts_with("WKContent") || name.ends_with("_NoFormBar") {
            continue;
        }
        let Ok(ours) = CString::new(format!("{name}_NoFormBar")) else { continue };
        let made = AnyClass::get(&ours).or_else(|| {
            let mut builder = ClassBuilder::new(&ours, class)?;
            builder.add_method(sel!(inputAccessoryView), no_bar as unsafe extern "C-unwind" fn(_, _) -> _);
            Some(builder.register())
        });
        if let Some(made) = made {
            objc2::ffi::object_setClass(view, made);
        }
    }
}
