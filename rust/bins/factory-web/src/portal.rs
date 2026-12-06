//! Routing: embedded browser assets, the OIDC guard and a reverse proxy to the
//! internal pipeline engine.

use axum_core::body::Body;
use http::request::Parts;
use http::{
    HeaderMap, HeaderName, HeaderValue, Request, Response, StatusCode, Uri, Version, header,
};
use hyper_util::client::legacy::Client;
use hyper_util::client::legacy::connect::HttpConnector;
use hyper_util::rt::TokioExecutor;

use crate::oidc::{self, OidcAuth, Session};
use crate::web::{self, Reply};

include!(concat!(env!("OUT_DIR"), "/optional_assets.rs"));

/// The browser assets shipped with the portal (the old go:embed list).
const ASSETS: &[(&str, &[u8], &str)] = &[
    (
        "index.html",
        include_bytes!("../../../../static/index.html"),
        "text/html; charset=utf-8",
    ),
    (
        "enterprise-control-center.html",
        include_bytes!("../../../../static/enterprise-control-center.html"),
        "text/html; charset=utf-8",
    ),
    (
        "app.js",
        include_bytes!("../../../../static/app.js"),
        "text/javascript; charset=utf-8",
    ),
    (
        "styles.css",
        include_bytes!("../../../../static/styles.css"),
        "text/css; charset=utf-8",
    ),
    (
        "changes.html",
        include_bytes!("../../../../static/changes.html"),
        "text/html; charset=utf-8",
    ),
    (
        "process.html",
        include_bytes!("../../../../static/process.html"),
        "text/html; charset=utf-8",
    ),
    (
        "automations.html",
        include_bytes!("../../../../static/automations.html"),
        "text/html; charset=utf-8",
    ),
    (
        "map.html",
        include_bytes!("../../../../static/map.html"),
        "text/html; charset=utf-8",
    ),
];

/// The signed-in user, `Name <email>`, percent-encoded UTF-8.
const USER_HEADER: &str = "x-factory-user";

const USER_ESCAPE: &percent_encoding::AsciiSet = &percent_encoding::NON_ALPHANUMERIC
    .remove(b'.')
    .remove(b'-')
    .remove(b'_');

/// `Name <email>`; angle brackets in a display name are dropped, so a name
/// can never pose as an e-mail address (the engine matches administrators
/// by the address in brackets).
pub(crate) fn user_label(name: &str, email: &str) -> Option<String> {
    let name: String = name.chars().filter(|c| !matches!(c, '<' | '>')).collect();
    let email: String = email.chars().filter(|c| !matches!(c, '<' | '>')).collect();
    Some(match (name.trim(), email.trim()) {
        ("", "") => return None,
        (name, "") => name.to_owned(),
        ("", email) => email.to_owned(),
        (name, email) if name == email => name.to_owned(),
        (name, email) => format!("{name} <{email}>"),
    })
}

fn user_header(session: &Session) -> Option<HeaderValue> {
    let user = user_label(&session.name, &session.email)?;
    HeaderValue::from_str(&percent_encoding::utf8_percent_encode(&user, USER_ESCAPE).to_string())
        .ok()
}

/// The page's host for the Rust engine, which itself only answers its loopback Host.
const PAGE_HOST_HEADER: &str = "x-factory-host";

const PROXIED_EXACT: &[&str] = &["/docs", "/docs/oauth2-redirect", "/redoc", "/openapi.json"];

const HOP_BY_HOP: &[&str] = &[
    "connection",
    "proxy-connection",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "te",
    "trailer",
    "transfer-encoding",
    "upgrade",
];

/// Validates `http://<loopback>:<port>` and returns its authority.
pub fn upstream_authority(backend: &str) -> Option<String> {
    let authority = backend.strip_prefix("http://")?;
    let valid = !authority.is_empty()
        && !authority.contains(['/', '?', '#', '@'])
        && web::is_local_host(authority)
        && authority.parse::<http::uri::Authority>().is_ok();
    valid.then(|| authority.to_owned())
}

pub struct Portal {
    upstream: String,
    /// Strangler routing: /api/changes is served by the Rust engine.
    changes_upstream: Option<String>,
    /// Strangler routing: ported read endpoints are served by the Rust engine.
    reads_upstream: Option<String>,
    auth: Option<OidcAuth>,
    client: Client<HttpConnector, Body>,
}

impl Portal {
    pub fn new(upstream: String, auth: Option<OidcAuth>) -> Self {
        let client = Client::builder(TokioExecutor::new()).build(HttpConnector::new());
        Self {
            upstream,
            changes_upstream: None,
            reads_upstream: None,
            auth,
            client,
        }
    }

    pub fn with_changes_backend(mut self, authority: String) -> Self {
        self.changes_upstream = Some(authority);
        self
    }

    /// The public host of the OIDC callback, served besides loopback.
    pub fn public_host(&self) -> Option<&str> {
        self.auth.as_ref().map(|auth| auth.public_host())
    }

    pub fn with_reads_backend(mut self, authority: String) -> Self {
        self.reads_upstream = Some(authority);
        self
    }

    /// The engine that owns a request: ported paths go to the Rust engine.
    fn upstream_for(&self, method: &http::Method, path: &str) -> &str {
        let under = |prefix: &str| path == prefix || path.starts_with(&format!("{prefix}/"));
        if let Some(rust) = &self.changes_upstream
            && (under("/api/changes")
                || under("/api/process")
                || under("/api/improvements")
                || under("/api/workflows")
                || under("/api/mcp")
                || under("/api/templates")
                || path == "/api/me"
                || under("/api/ownership")
                || path == "/mcp"
                || path.starts_with("/hooks/"))
        {
            return rust;
        }
        if let Some(rust) = &self.reads_upstream
            && web::is_get(method)
            && is_ported_read(path)
        {
            return rust;
        }
        &self.upstream
    }

    pub async fn handle(&self, request: Request<Body>) -> Reply {
        let (parts, body) = request.into_parts();
        let host = web::request_host(&parts).to_owned();
        let mut reply = if parts.headers.get_all(header::HOST).iter().count() > 1 {
            web::text(
                StatusCode::BAD_REQUEST,
                "Bad Request: too many Host headers",
            )
        } else if web::is_local_host(&host) || self.public_host() == Some(host.as_str()) {
            self.serve(parts, body, &host).await
        } else {
            web::text(StatusCode::BAD_REQUEST, "Invalid host header")
        };
        let headers = reply.headers_mut();
        headers.insert("x-factory-web", HeaderValue::from_static("Rust"));
        headers.insert(
            header::X_CONTENT_TYPE_OPTIONS,
            HeaderValue::from_static("nosniff"),
        );
        reply
    }

    async fn serve(&self, parts: Parts, body: Body, host: &str) -> Reply {
        let session = match &self.auth {
            None => None,
            Some(auth) => match auth.guard(&parts, host).await {
                Ok(session) => session,
                Err(reply) => return reply,
            },
        };
        let path = parts.uri.path();
        if let Some(clean) = web::non_canonical_path(path) {
            let query = parts
                .uri
                .query()
                .map(|q| format!("?{q}"))
                .unwrap_or_default();
            return web::redirect(
                &parts.method,
                StatusCode::MOVED_PERMANENTLY,
                &format!("{clean}{query}"),
            );
        }
        let get_only = |reply: &dyn Fn() -> Reply| {
            if web::is_get(&parts.method) {
                reply()
            } else {
                web::method_not_allowed("GET, HEAD")
            }
        };
        if matches!(path, "/" | "/control-center") {
            let query = parts.uri.query().unwrap_or_default();
            let workspace_link = path == "/"
                && url::form_urlencoded::parse(query.as_bytes()).any(|(key, value)| {
                    matches!(
                        (key.as_ref(), value.as_ref()),
                        ("task", _)
                            | ("system", "substrate")
                            | (
                                "view",
                                "tasks" | "services" | "repositories" | "guide" | "overview"
                            )
                    )
                });
            let name = if workspace_link {
                "index.html"
            } else {
                "enterprise-control-center.html"
            };
            return get_only(&|| Self::workspace_page(&parts, name, session.as_ref()));
        }
        if path == "/changes" {
            return get_only(&|| page(&parts, "changes.html"));
        }
        if path == "/process" {
            return get_only(&|| page(&parts, "process.html"));
        }
        if path == "/automations" {
            return get_only(&|| page(&parts, "automations.html"));
        }
        if path == "/map" {
            return get_only(&|| page(&parts, "map.html"));
        }
        if path == "/healthz" {
            return get_only(&|| web::empty(StatusCode::NO_CONTENT));
        }
        if let Some(name) = path.strip_prefix("/static/") {
            return get_only(&|| asset(&parts, name));
        }
        if path.starts_with("/api/")
            || path.starts_with("/apps/")
            || path.starts_with("/hooks/")
            || path == "/mcp"
            || PROXIED_EXACT.contains(&path)
        {
            return self.proxy(parts, body, host, session.as_ref()).await;
        }
        if path == "/api" || path == "/apps" {
            let query = parts
                .uri
                .query()
                .map(|q| format!("?{q}"))
                .unwrap_or_default();
            return web::redirect(
                &parts.method,
                StatusCode::MOVED_PERMANENTLY,
                &format!("{path}/{query}"),
            );
        }
        web::not_found()
    }

    fn workspace_page(parts: &Parts, name: &str, session: Option<&Session>) -> Reply {
        let Some((page, content_type)) = named_asset(name) else {
            return web::not_found();
        };
        let (body, cache) = match session {
            Some(session) => (oidc::inject_user_badge(page, session), "no-store"),
            None => (page.to_vec(), "no-cache"),
        };
        file_reply(parts, body, content_type, cache)
    }

    async fn proxy(
        &self,
        mut parts: Parts,
        body: Body,
        host: &str,
        user: Option<&Session>,
    ) -> Reply {
        let upstream = self.upstream_for(&parts.method, parts.uri.path());
        let target = format!("http://{upstream}{}", web::request_uri(&parts));
        let Ok(uri) = target.parse::<Uri>() else {
            return web::text(StatusCode::BAD_REQUEST, "invalid request target");
        };
        let (method, path) = (parts.method.clone(), parts.uri.path().to_owned());
        strip_hop_by_hop(&mut parts.headers);
        // Rewrite-style proxying never forwards client-supplied forwarding headers.
        for name in [
            "forwarded",
            "x-forwarded-for",
            "x-forwarded-host",
            "x-forwarded-proto",
        ] {
            parts.headers.remove(name);
        }
        // The Python engine validates Origin against the Host sent by the
        // browser; the Rust engine answers only its own loopback Host (no DNS
        // rebinding) and gets the page's host separately.
        parts.headers.remove(PAGE_HOST_HEADER);
        let rust = self.changes_upstream.as_deref() == Some(upstream)
            || self.reads_upstream.as_deref() == Some(upstream);
        if rust {
            if let Ok(value) = HeaderValue::from_str(upstream) {
                parts.headers.insert(header::HOST, value);
            }
            if let Ok(value) = HeaderValue::from_str(host) {
                parts.headers.insert(PAGE_HOST_HEADER, value);
            }
        } else if let Ok(value) = HeaderValue::from_str(host) {
            parts.headers.insert(header::HOST, value);
        }
        if let Some(auth) = &self.auth {
            auth.strip_auth_cookies(&mut parts.headers);
        }
        // Engines record this user for audit, so only the portal may set it.
        parts.headers.remove(USER_HEADER);
        if let Some(value) = user.and_then(user_header) {
            parts.headers.insert(USER_HEADER, value);
        }
        parts.uri = uri;
        parts.version = Version::HTTP_11;
        match self.client.request(Request::from_parts(parts, body)).await {
            Ok(response) => {
                let (mut head, incoming) = response.into_parts();
                strip_hop_by_hop(&mut head.headers);
                Response::from_parts(head, Body::new(incoming))
            }
            Err(e) => {
                tracing::warn!("factory engine {method} {path}: {e}");
                let mut reply = web::json(
                    StatusCode::BAD_GATEWAY,
                    &serde_json::json!({"detail": "Конвейер временно недоступен"}),
                );
                reply.headers_mut().remove(header::CACHE_CONTROL);
                reply
            }
        }
    }
}

/// Read endpoints of the Python engine already served by the Rust engine
/// (verified against the Python engine, see factory-engine tests/parity.rs).
fn is_ported_read(path: &str) -> bool {
    let Some(rest) = path.strip_prefix("/api/tasks") else {
        return false;
    };
    let mut parts = rest.split('/').skip(1);
    match (parts.next(), parts.next(), parts.next()) {
        (None, ..) => rest.is_empty(),
        (Some(id), None, _) => !id.is_empty(),
        (Some(id), Some(leaf), None) => {
            !id.is_empty() && matches!(leaf, "files" | "source.zip" | "diff" | "changes.patch")
        }
        _ => false,
    }
}

fn named_asset(name: &str) -> Option<(&'static [u8], &'static str)> {
    ASSETS
        .iter()
        .chain(OPTIONAL_ASSETS)
        .find(|(file, _, _)| *file == name)
        .map(|(_, bytes, content_type)| (*bytes, *content_type))
}

/// A top-level portal page: always revalidated so a redeploy shows at once.
fn page(parts: &Parts, name: &str) -> Reply {
    match named_asset(name) {
        Some((bytes, content_type)) => file_reply(parts, bytes.to_vec(), content_type, "no-cache"),
        None => web::not_found(),
    }
}

fn asset(parts: &Parts, name: &str) -> Reply {
    match ASSETS
        .iter()
        .chain(OPTIONAL_ASSETS)
        .find(|(file, _, _)| *file == name)
    {
        Some((_, bytes, content_type)) => file_reply(parts, bytes.to_vec(), content_type, ""),
        None => web::not_found(),
    }
}

fn file_reply(
    parts: &Parts,
    body: Vec<u8>,
    content_type: &'static str,
    cache: &'static str,
) -> Reply {
    let length = body.len();
    let body = if parts.method == http::Method::HEAD {
        Body::empty()
    } else {
        Body::from(body)
    };
    let mut reply = Response::new(body);
    let headers = reply.headers_mut();
    headers.insert(header::CONTENT_TYPE, HeaderValue::from_static(content_type));
    headers.insert(header::CONTENT_LENGTH, HeaderValue::from(length));
    if !cache.is_empty() {
        headers.insert(header::CACHE_CONTROL, HeaderValue::from_static(cache));
    }
    reply
}

fn strip_hop_by_hop(headers: &mut HeaderMap) {
    let listed: Vec<HeaderName> = headers
        .get_all(header::CONNECTION)
        .iter()
        .filter_map(|v| v.to_str().ok())
        .flat_map(|v| v.split(','))
        .filter_map(|name| HeaderName::from_bytes(name.trim().as_bytes()).ok())
        .collect();
    for name in listed {
        headers.remove(name);
    }
    for name in HOP_BY_HOP {
        headers.remove(*name);
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn upstream_must_be_loopback_origin() {
        assert_eq!(
            upstream_authority("http://127.0.0.1:8792").as_deref(),
            Some("127.0.0.1:8792")
        );
        for bad in [
            "https://127.0.0.1:8792",
            "http://10.0.0.1:8792",
            "http://127.0.0.1:8792/",
            "http://user@127.0.0.1:8792",
            "http://127.0.0.1:8792?x",
            "http://",
        ] {
            assert_eq!(upstream_authority(bad), None, "{bad}");
        }
    }
}
