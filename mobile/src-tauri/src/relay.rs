//! The relay: a small web server on the phone's loopback (127.0.0.1, a port picked at start)
//! that passes every request of the app's window on to the computer, with the device key
//! added as `Authorization: Bearer`. The window shows the computer's own pages, so the
//! phone layout always matches the computer's version, and links, pictures, the live
//! stream and app pages all work as they do in a browser.
//!
//! Only this app's window may use it: the window opens it once with a secret made at start
//! (`/__athena/start?t=...`), which becomes an HttpOnly cookie (Lax, since the app itself opens that
//! first page, which counts as coming from another site); a request without it is
//! refused. Another app on the phone that finds the port has no secret, so it gets nothing.
//!
//! The key never reaches the page. When the computer says the key is no longer good (401),
//! or the page signs this phone out, the relay forgets the key and the app shows Sign in.

use std::convert::Infallible;
use std::path::PathBuf;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Arc;
use std::time::Duration;

use bytes::Bytes;
use futures_util::TryStreamExt;
use http_body_util::{combinators::BoxBody, BodyExt, Full, StreamBody};
use hyper::body::{Frame, Incoming};
use hyper::header::{self, HeaderMap, HeaderName, HeaderValue};
use hyper::server::conn::http1;
use hyper::service::service_fn;
use hyper::{Method, Request, Response, StatusCode};
use hyper_util::rt::TokioIo;
use subtle::ConstantTimeEq;
use tokio::net::TcpListener;

pub type Body = BoxBody<Bytes, std::io::Error>;

pub const START: &str = "/__athena/start";
/// Files shared to the app from other apps, served from the phone itself (share.rs).
pub const SHARED: &str = "/__athena/share/";
const COOKIE: &str = "pa_app";

/// What happened that the app must act on.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Event {
    /// The key is no longer good, or this phone signed itself out: forget it, show Sign in.
    SignedOut,
    /// The computer could not be reached while loading a page: show Can't reach.
    Unreachable,
}

pub struct Relay {
    pub port: u16,
    pub secret: String,
    task: tauri::async_runtime::JoinHandle<()>,
}

impl Relay {
    pub fn start_url(&self) -> String {
        format!("http://127.0.0.1:{}{}?t={}", self.port, START, self.secret)
    }

    pub fn stop(&self) {
        self.task.abort();
    }
}

struct Ctx {
    base: String,
    key: String,
    secret: String,
    client: reqwest::Client,
    on_event: Box<dyn Fn(Event) + Send + Sync>,
    /// Set once the key is no longer good: nothing more goes to the computer with it.
    signed_out: AtomicBool,
    /// The inbox of shared files, if this phone has one.
    shared: Option<PathBuf>,
}

pub fn client() -> reqwest::Client {
    reqwest::Client::builder()
        .connect_timeout(Duration::from_secs(10))
        .redirect(reqwest::redirect::Policy::none())
        .build()
        .expect("the HTTP client starts")
}

pub fn secret() -> String {
    let mut bytes = [0u8; 32];
    getrandom::getrandom(&mut bytes).expect("the phone gives random bytes");
    bytes.iter().map(|b| format!("{b:02x}")).collect()
}

/// Start the relay for this computer and key. `on_event` is called from the relay's own task.
pub async fn start(
    base: &str,
    key: &str,
    shared: Option<PathBuf>,
    on_event: impl Fn(Event) + Send + Sync + 'static,
) -> std::io::Result<Relay> {
    let listener = TcpListener::bind(("127.0.0.1", 0)).await?;
    let port = listener.local_addr()?.port();
    let secret = secret();
    let ctx = Arc::new(Ctx {
        base: base.trim_end_matches('/').to_string(),
        key: key.to_string(),
        secret: secret.clone(),
        client: client(),
        on_event: Box::new(on_event),
        signed_out: AtomicBool::new(false),
        shared,
    });
    let task = tauri::async_runtime::spawn(async move {
        loop {
            let Ok((stream, _)) = listener.accept().await else { continue };
            let ctx = ctx.clone();
            tokio::spawn(async move {
                let service = service_fn(move |req| {
                    let ctx = ctx.clone();
                    async move { Ok::<_, Infallible>(handle(&ctx, req).await) }
                });
                let _ = http1::Builder::new().serve_connection(TokioIo::new(stream), service).await;
            });
        }
    });
    Ok(Relay { port, secret, task })
}

fn full(status: StatusCode, content_type: &str, body: impl Into<Bytes>) -> Response<Body> {
    let mut response = Response::new(Full::new(body.into()).map_err(|never| match never {}).boxed());
    *response.status_mut() = status;
    response.headers_mut().insert(header::CONTENT_TYPE, HeaderValue::from_str(content_type).unwrap());
    response.headers_mut().insert(header::CACHE_CONTROL, HeaderValue::from_static("no-store"));
    response
}

fn error_json(status: StatusCode, kind: &str, message: &str) -> Response<Body> {
    let body = serde_json::json!({ "error": { "kind": kind, "message": message } }).to_string();
    full(status, "application/json", body)
}

fn same(a: &str, b: &str) -> bool {
    a.len() == b.len() && bool::from(a.as_bytes().ct_eq(b.as_bytes()))
}

fn query_value<'a>(query: &'a str, name: &str) -> Option<&'a str> {
    query.split('&').find_map(|pair| {
        let (k, v) = pair.split_once('=')?;
        (k == name).then_some(v)
    })
}

fn cookie_value<'a>(headers: &'a HeaderMap, name: &str) -> Option<&'a str> {
    headers.get_all(header::COOKIE).iter().filter_map(|v| v.to_str().ok()).flat_map(|v| v.split(';')).find_map(|part| {
        let (k, v) = part.trim().split_once('=')?;
        (k == name).then_some(v.trim())
    })
}

/// Headers that belong to one hop, or to the page and the phone rather than the computer.
fn kept_upstream(name: &HeaderName) -> bool {
    !matches!(
        name.as_str(),
        "host" | "cookie" | "authorization" | "origin" | "referer" | "connection" | "keep-alive" | "proxy-connection"
            | "transfer-encoding" | "te" | "trailer" | "upgrade" | "sec-fetch-site" | "sec-fetch-mode"
            | "sec-fetch-dest" | "sec-fetch-user"
    )
}

fn kept_downstream(name: &HeaderName) -> bool {
    !matches!(
        name.as_str(),
        "set-cookie" | "connection" | "keep-alive" | "transfer-encoding" | "trailer" | "upgrade" | "strict-transport-security"
    )
}

/// The computer's page policy allows `connect-src 'self'`; the app's own bridge (Tauri's IPC)
/// is added so haptics and notifications reach the phone. Nothing else is opened.
pub fn with_bridge(policy: &str) -> String {
    policy
        .split(';')
        .map(|part| {
            let part = part.trim();
            if part.starts_with("connect-src") {
                format!("{part} ipc: http://ipc.localhost")
            } else {
                part.to_string()
            }
        })
        .collect::<Vec<_>>()
        .join("; ")
}

async fn handle(ctx: &Ctx, req: Request<Incoming>) -> Response<Body> {
    let path = req.uri().path().to_string();
    if path == START {
        let given = req.uri().query().and_then(|q| query_value(q, "t")).unwrap_or("");
        if !same(given, &ctx.secret) {
            return full(StatusCode::FORBIDDEN, "text/plain", "Not for this page.");
        }
        let mut response = full(StatusCode::FOUND, "text/plain", "");
        response.headers_mut().insert(header::LOCATION, HeaderValue::from_static("/"));
        let cookie = format!("{COOKIE}={}; HttpOnly; SameSite=Lax; Path=/", ctx.secret);
        response.headers_mut().insert(header::SET_COOKIE, HeaderValue::from_str(&cookie).unwrap());
        return response;
    }
    if !cookie_value(req.headers(), COOKIE).is_some_and(|v| same(v, &ctx.secret)) {
        return full(StatusCode::FORBIDDEN, "text/plain", "Not for this page.");
    }
    if let Some(rest) = path.strip_prefix(SHARED) {
        return shared_file(ctx, rest).await;
    }
    if ctx.signed_out.load(Ordering::SeqCst) {
        // The page may reload itself after signing out: each page load sends the app back
        // to its own Sign in screen, and the computer is not asked again with the old key.
        if path.starts_with("/api/") {
            return error_json(StatusCode::UNAUTHORIZED, "signin", "Sign in to Project Athena on this device.");
        }
        (ctx.on_event)(Event::SignedOut);
        return full(StatusCode::OK, "text/html; charset=utf-8", "<!doctype html><title>Project Athena</title>");
    }
    forward(ctx, req, &path).await
}

/// `<id>/<n>`: a file shared from another app, read from the phone's inbox.
async fn shared_file(ctx: &Ctx, rest: &str) -> Response<Body> {
    let found = rest
        .split_once('/')
        .and_then(|(id, n)| Some((id, n.parse::<usize>().ok()?)))
        .and_then(|(id, n)| crate::share::file(ctx.shared.as_ref()?, id, n));
    let Some((path, kind)) = found else {
        return full(StatusCode::NOT_FOUND, "text/plain", "That shared file is gone.");
    };
    match tokio::fs::read(&path).await {
        Ok(bytes) => {
            let mut response = full(StatusCode::OK, "application/octet-stream", bytes);
            if let Ok(value) = HeaderValue::from_str(&kind) {
                response.headers_mut().insert(header::CONTENT_TYPE, value);
            }
            response.headers_mut().insert(HeaderName::from_static("x-content-type-options"), HeaderValue::from_static("nosniff"));
            response
        }
        Err(_) => full(StatusCode::NOT_FOUND, "text/plain", "That shared file is gone."),
    }
}

async fn forward(ctx: &Ctx, req: Request<Incoming>, path: &str) -> Response<Body> {
    let target = format!("{}{}", ctx.base, req.uri().path_and_query().map(|p| p.as_str()).unwrap_or("/"));
    let method = req.method().clone();
    let signing_out = method == Method::POST && path == "/api/devices/signout";
    let mut headers = HeaderMap::new();
    for (name, value) in req.headers() {
        if kept_upstream(name) {
            headers.append(name.clone(), value.clone());
        }
    }
    if let Ok(value) = HeaderValue::from_str(&format!("Bearer {}", ctx.key)) {
        headers.insert(header::AUTHORIZATION, value);
    }
    let mut outgoing = ctx.client.request(method.clone(), &target).headers(headers);
    if !matches!(method, Method::GET | Method::HEAD | Method::OPTIONS) {
        let stream = req.into_body().into_data_stream();
        outgoing = outgoing.body(reqwest::Body::wrap_stream(stream));
    }
    let answer = match outgoing.send().await {
        Ok(answer) => answer,
        Err(_) => {
            if !path.starts_with("/api/") {
                (ctx.on_event)(Event::Unreachable);
            }
            return error_json(
                StatusCode::BAD_GATEWAY,
                "network",
                "Can't reach the computer. Check that Tailscale is on, on this phone and on the computer.",
            );
        }
    };
    let status = answer.status();
    if status == StatusCode::UNAUTHORIZED || (signing_out && status.is_success()) {
        ctx.signed_out.store(true, Ordering::SeqCst);
        (ctx.on_event)(Event::SignedOut);
    }
    let mut response = Response::builder().status(status);
    for (name, value) in answer.headers() {
        if !kept_downstream(name) {
            continue;
        }
        if name == header::CONTENT_SECURITY_POLICY {
            if let Some(policy) = value.to_str().ok().map(with_bridge).and_then(|p| HeaderValue::from_str(&p).ok()) {
                response = response.header(name, policy);
                continue;
            }
        }
        response = response.header(name, value);
    }
    let body = StreamBody::new(answer.bytes_stream().map_ok(Frame::data).map_err(std::io::Error::other));
    response.body(BodyExt::boxed(body)).unwrap_or_else(|_| error_json(StatusCode::BAD_GATEWAY, "protocol", "The computer's answer could not be read."))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_bridge_joins_only_connect_src() {
        let policy = "default-src 'self'; connect-src 'self'; frame-ancestors 'none'";
        assert_eq!(with_bridge(policy), "default-src 'self'; connect-src 'self' ipc: http://ipc.localhost; frame-ancestors 'none'");
    }

    #[test]
    fn headers_of_the_page_stay_on_the_phone() {
        for name in ["cookie", "authorization", "origin", "host", "sec-fetch-site"] {
            assert!(!kept_upstream(&HeaderName::from_static(name)), "{name}");
        }
        assert!(kept_upstream(&header::CONTENT_TYPE));
        assert!(!kept_downstream(&header::SET_COOKIE));
        assert!(kept_downstream(&header::CONTENT_TYPE));
    }

    #[test]
    fn the_secret_is_long_and_new_each_time() {
        let (a, b) = (secret(), secret());
        assert_eq!(a.len(), 64);
        assert_ne!(a, b);
    }

    #[test]
    fn reading_the_query_and_the_cookie() {
        assert_eq!(query_value("a=1&t=abc", "t"), Some("abc"));
        assert_eq!(query_value("a=1", "t"), None);
        let mut headers = HeaderMap::new();
        headers.insert(header::COOKIE, HeaderValue::from_static("x=1; pa_app=s3cret"));
        assert_eq!(cookie_value(&headers, "pa_app"), Some("s3cret"));
        assert!(same("abc", "abc") && !same("abc", "abd") && !same("abc", "ab"));
    }
}
