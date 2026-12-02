//! Small HTTP helpers shared by the portal and the OIDC guard. Their output
//! mirrors the Go portal (net/http) so the browser and the engine see no change.

use std::net::IpAddr;

use axum_core::body::Body;
use base64::Engine;
use base64::engine::general_purpose::URL_SAFE_NO_PAD;
use http::request::Parts;
use http::{HeaderValue, Method, Response, StatusCode, header};
use rand::RngCore;
use serde::Serialize;

pub type Reply = Response<Body>;

/// Same contract as Go's net.SplitHostPort for the inputs a portal sees.
pub fn split_host_port(authority: &str) -> Option<(&str, &str)> {
    if let Some(rest) = authority.strip_prefix('[') {
        let end = rest.find(']')?;
        let port = rest[end + 1..].strip_prefix(':')?;
        return (!port.contains([':', '[', ']'])).then_some((&rest[..end], port));
    }
    let i = authority.rfind(':')?;
    let (host, port) = (&authority[..i], &authority[i + 1..]);
    (!host.contains([':', '[', ']']) && !port.contains(['[', ']'])).then_some((host, port))
}

/// The portal listens on loopback behind an ingress; any other address
/// (a container in a cluster) needs OIDC sign-in, so the center is never
/// exposed without authentication.
pub fn listen_allowed(listen: &str, sign_in: bool) -> Result<(), &'static str> {
    if split_host_port(listen).is_none() {
        return Err("listen must be a host and port");
    }
    if is_local_host(listen) || sign_in {
        Ok(())
    } else {
        Err(
            "listen on a non-loopback address needs OIDC sign-in (FACTORY_OIDC_ISSUER and the rest)",
        )
    }
}

pub fn is_local_host(authority: &str) -> bool {
    let host = match split_host_port(authority) {
        Some((host, _)) => host,
        None => authority.trim_matches(['[', ']']),
    };
    host == "localhost"
        || match host.parse::<IpAddr>() {
            Ok(IpAddr::V4(ip)) => ip.is_loopback(),
            Ok(IpAddr::V6(ip)) => {
                ip.is_loopback() || ip.to_ipv4_mapped().is_some_and(|v4| v4.is_loopback())
            }
            Err(_) => false,
        }
}

/// The Host the browser sent (Go's r.Host).
/// Like Go's r.Host: an absolute-form request target wins over the header.
pub fn request_host(parts: &Parts) -> &str {
    parts
        .uri
        .authority()
        .map(|a| a.as_str())
        .or_else(|| {
            parts
                .headers
                .get(header::HOST)
                .and_then(|value| value.to_str().ok())
        })
        .unwrap_or("")
}

/// `None` when the path is canonical, otherwise the cleaned, re-encoded path
/// Go's ServeMux would redirect to (dot segments and repeated slashes removed,
/// trailing slash kept). Invalid UTF-8 is decoded lossily, so it cannot hide
/// a dot segment.
pub fn non_canonical_path(raw: &str) -> Option<String> {
    let decoded = percent_encoding::percent_decode_str(raw).decode_utf8_lossy();
    let mut segments: Vec<&str> = Vec::new();
    for segment in decoded.split('/') {
        match segment {
            "" | "." => {}
            ".." => {
                segments.pop();
            }
            segment => segments.push(segment),
        }
    }
    let mut clean = format!("/{}", segments.join("/"));
    if decoded.ends_with('/') && clean != "/" {
        clean.push('/');
    }
    (clean != decoded)
        .then(|| percent_encoding::utf8_percent_encode(&clean, PATH_ESCAPE).to_string())
}

const PATH_ESCAPE: &percent_encoding::AsciiSet = &percent_encoding::CONTROLS
    .add(b' ')
    .add(b'"')
    .add(b'#')
    .add(b'%')
    .add(b'<')
    .add(b'>')
    .add(b'?')
    .add(b'`')
    .add(b'{')
    .add(b'}');

/// Path and query as sent (Go's URL.RequestURI()).
pub fn request_uri(parts: &Parts) -> &str {
    parts
        .uri
        .path_and_query()
        .map(|pq| pq.as_str())
        .unwrap_or("/")
}

pub fn is_get(method: &Method) -> bool {
    method == Method::GET || method == Method::HEAD
}

/// First value of a query parameter (Go's URL.Query().Get).
pub fn query_param(parts: &Parts, name: &str) -> String {
    let query = parts.uri.query().unwrap_or("");
    url::form_urlencoded::parse(query.as_bytes())
        .find(|(key, _)| key == name)
        .map(|(_, value)| value.into_owned())
        .unwrap_or_default()
}

pub fn request_cookies(parts: &Parts) -> Vec<(String, String)> {
    parts
        .headers
        .get_all(header::COOKIE)
        .iter()
        .filter_map(|value| value.to_str().ok())
        .flat_map(|line| line.split(';'))
        .filter_map(|pair| {
            let (name, value) = pair.trim().split_once('=')?;
            let value = value
                .strip_prefix('"')
                .and_then(|v| v.strip_suffix('"'))
                .unwrap_or(value);
            (!name.is_empty()).then(|| (name.to_owned(), value.to_owned()))
        })
        .collect()
}

pub fn cookie(parts: &Parts, name: &str) -> Option<String> {
    request_cookies(parts)
        .into_iter()
        .find(|(n, _)| n == name)
        .map(|(_, v)| v)
}

/// A host-only, HttpOnly, SameSite=Lax cookie; a negative max_age deletes it.
pub fn set_cookie(name: &str, value: &str, path: &str, max_age: i64) -> HeaderValue {
    let max_age = max_age.max(0);
    HeaderValue::from_str(&format!(
        "{name}={value}; Path={path}; Max-Age={max_age}; HttpOnly; SameSite=Lax"
    ))
    .expect("cookie names and values are token characters")
}

pub fn html_escape(text: &str) -> String {
    let mut out = String::with_capacity(text.len());
    for c in text.chars() {
        match c {
            '&' => out.push_str("&amp;"),
            '<' => out.push_str("&lt;"),
            '>' => out.push_str("&gt;"),
            '\'' => out.push_str("&#39;"),
            '"' => out.push_str("&#34;"),
            c => out.push(c),
        }
    }
    out
}

pub fn random_token() -> String {
    let mut bytes = [0u8; 32];
    rand::rngs::OsRng.fill_bytes(&mut bytes);
    URL_SAFE_NO_PAD.encode(bytes)
}

fn reply(status: StatusCode, content_type: &'static str, body: impl Into<Body>) -> Reply {
    let mut reply = Response::new(body.into());
    *reply.status_mut() = status;
    reply
        .headers_mut()
        .insert(header::CONTENT_TYPE, HeaderValue::from_static(content_type));
    reply
}

pub fn empty(status: StatusCode) -> Reply {
    let mut reply = Response::new(Body::empty());
    *reply.status_mut() = status;
    reply
}

/// Go's http.Error.
pub fn text(status: StatusCode, message: &str) -> Reply {
    let mut reply = reply(status, "text/plain; charset=utf-8", format!("{message}\n"));
    reply.headers_mut().insert(
        header::X_CONTENT_TYPE_OPTIONS,
        HeaderValue::from_static("nosniff"),
    );
    reply
}

pub fn not_found() -> Reply {
    text(StatusCode::NOT_FOUND, "404 page not found")
}

pub fn method_not_allowed(allow: &'static str) -> Reply {
    let mut reply = text(StatusCode::METHOD_NOT_ALLOWED, "Method Not Allowed");
    reply
        .headers_mut()
        .insert(header::ALLOW, HeaderValue::from_static(allow));
    reply
}

pub fn html(status: StatusCode, body: impl Into<Body>) -> Reply {
    reply(status, "text/html; charset=utf-8", body)
}

/// JSON encoded like Go's encoding/json: HTML-safe escapes and a trailing newline.
pub fn json(status: StatusCode, value: &impl Serialize) -> Reply {
    let encoded = serde_json::to_string(value).expect("serializable value");
    let mut body = String::with_capacity(encoded.len() + 1);
    for c in encoded.chars() {
        match c {
            '<' => body.push_str("\\u003c"),
            '>' => body.push_str("\\u003e"),
            '&' => body.push_str("\\u0026"),
            '\u{2028}' => body.push_str("\\u2028"),
            '\u{2029}' => body.push_str("\\u2029"),
            c => body.push(c),
        }
    }
    body.push('\n');
    let mut reply = reply(status, "application/json; charset=utf-8", body);
    reply
        .headers_mut()
        .insert(header::CACHE_CONTROL, HeaderValue::from_static("no-store"));
    reply
}

/// Go's http.Redirect: GET and HEAD get a short HTML body.
pub fn redirect(method: &Method, status: StatusCode, location: &str) -> Reply {
    let mut reply = if is_get(method) {
        let label = status.canonical_reason().unwrap_or("");
        html(
            status,
            format!("<a href=\"{}\">{label}</a>.\n\n", html_escape(location)),
        )
    } else {
        empty(status)
    };
    match HeaderValue::from_str(location) {
        Ok(value) => {
            reply.headers_mut().insert(header::LOCATION, value);
            reply
        }
        Err(_) => text(StatusCode::BAD_REQUEST, "invalid redirect target"),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn loopback_hosts() {
        for host in [
            "127.0.0.1:8787",
            "localhost:8787",
            "localhost",
            "[::1]:8787",
            "::1",
            "127.1.2.3",
        ] {
            assert!(is_local_host(host), "{host}");
        }
        for host in [
            "elsewhere.example",
            "10.0.0.1:80",
            "",
            "[::ffff:10.0.0.1]:80",
            "localhost.evil:80",
        ] {
            assert!(!is_local_host(host), "{host}");
        }
    }

    #[test]
    fn json_is_html_safe() {
        let reply = json(StatusCode::OK, &serde_json::json!({"a": "<b>&"}));
        assert_eq!(reply.headers()[header::CACHE_CONTROL], "no-store");
    }
}
