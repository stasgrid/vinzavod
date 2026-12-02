//! Software Factory web portal: serves the browser UI, guards it with optional
//! OIDC sign-in and proxies API calls to the internal pipeline engine.
//! Command line and environment are compatible with the former Go binary.

mod oidc;
mod portal;
mod web;

#[cfg(test)]
mod tests;

use std::convert::Infallible;
use std::sync::Arc;
use std::time::Duration;

use axum_core::body::Body;
use hyper::body::Incoming;
use hyper::server::conn::http1;
use hyper::service::service_fn;
use hyper_util::rt::{TokioIo, TokioTimer};
use tokio::net::TcpListener;

fn fatal(message: &str) -> ! {
    tracing::error!("{message}");
    std::process::exit(1)
}

#[derive(Debug, PartialEq)]
struct Args {
    listen: String,
    /// The Python engine: every /api path not yet ported.
    backend: String,
    /// The Rust engine for /api/changes, when deployed.
    changes_backend: Option<String>,
    /// The Rust engine for the ported read endpoints, when enabled.
    reads_backend: Option<String>,
}

const USAGE: &str = "usage: factory-web [-listen 127.0.0.1:8787] [-backend http://127.0.0.1:8792] \
                     [-changes-backend http://127.0.0.1:8793] [-reads-backend http://127.0.0.1:8793]";

/// Accepts Go-style flags: -listen ADDR, --listen ADDR, -listen=ADDR.
fn parse_args(args: impl IntoIterator<Item = String>) -> Result<Args, String> {
    let mut parsed = Args {
        listen: "127.0.0.1:8787".to_owned(),
        backend: "http://127.0.0.1:8792".to_owned(),
        changes_backend: None,
        reads_backend: None,
    };
    let mut args = args.into_iter();
    while let Some(arg) = args.next() {
        let name = arg
            .strip_prefix("--")
            .or_else(|| arg.strip_prefix('-'))
            .ok_or(format!("unexpected argument {arg}"))?;
        let (name, inline) = match name.split_once('=') {
            Some((name, value)) => (name, Some(value.to_owned())),
            None => (name, None),
        };
        if matches!(name, "h" | "help") {
            return Err(USAGE.into());
        }
        let value = match inline {
            Some(value) => value,
            None => args
                .next()
                .ok_or(format!("flag needs an argument: -{name}"))?,
        };
        match name {
            "listen" => parsed.listen = value,
            "backend" => parsed.backend = value,
            "changes-backend" => parsed.changes_backend = Some(value),
            "reads-backend" => parsed.reads_backend = Some(value),
            _ => return Err(format!("flag provided but not defined: -{name}")),
        }
    }
    Ok(parsed)
}

#[tokio::main]
async fn main() {
    tracing_subscriber::fmt().with_target(false).init();
    let Args {
        listen,
        backend,
        changes_backend,
        reads_backend,
    } = parse_args(std::env::args().skip(1)).unwrap_or_else(|e| {
        eprintln!("{e}");
        std::process::exit(2)
    });
    let upstream = portal::upstream_authority(&backend)
        .unwrap_or_else(|| fatal("backend must be a loopback HTTP origin"));
    let changes_upstream = changes_backend.map(|b| {
        portal::upstream_authority(&b)
            .unwrap_or_else(|| fatal("changes-backend must be a loopback HTTP origin"))
    });
    let reads_upstream = reads_backend.map(|b| {
        portal::upstream_authority(&b)
            .unwrap_or_else(|| fatal("reads-backend must be a loopback HTTP origin"))
    });
    let settings = oidc::settings_from_env(&listen, |key| std::env::var(key).unwrap_or_default())
        .unwrap_or_else(|e| fatal(&format!("OIDC configuration: {e}")));
    if let Err(e) = web::listen_allowed(&listen, settings.is_some()) {
        fatal(e);
    }
    let auth = settings.map(|settings| {
        let auth = oidc::OidcAuth::new(settings);
        tracing::info!(
            "OIDC sign-in enabled: issuer {}, client {}, callback {}",
            auth.issuer(),
            auth.client_id(),
            auth.redirect_url()
        );
        auth
    });
    let mut portal = portal::Portal::new(upstream, auth);
    if let Some(changes) = changes_upstream {
        tracing::info!("/api/changes goes to the Rust engine at http://{changes}");
        portal = portal.with_changes_backend(changes);
    }
    if let Some(reads) = reads_upstream {
        tracing::info!("ported read endpoints go to the Rust engine at http://{reads}");
        portal = portal.with_reads_backend(reads);
    }
    let portal = Arc::new(portal);

    let listener = TcpListener::bind(&listen)
        .await
        .unwrap_or_else(|e| fatal(&format!("listen {listen}: {e}")));
    tracing::info!("Software Factory listening on http://{listen}");
    loop {
        let stream = match listener.accept().await {
            Ok((stream, _)) => stream,
            Err(e) => {
                tracing::warn!("accept: {e}");
                tokio::time::sleep(Duration::from_millis(100)).await;
                continue;
            }
        };
        let portal = portal.clone();
        tokio::spawn(async move {
            let service = service_fn(move |request: hyper::Request<Incoming>| {
                let portal = portal.clone();
                async move { Ok::<_, Infallible>(portal.handle(request.map(Body::new)).await) }
            });
            let connection = http1::Builder::new()
                .timer(TokioTimer::new())
                .header_read_timeout(Duration::from_secs(5))
                .serve_connection(TokioIo::new(stream), service);
            if let Err(e) = connection.await {
                tracing::debug!("connection: {e}");
            }
        });
    }
}

#[cfg(test)]
mod arg_tests {
    use super::parse_args;

    fn args(list: &[&str]) -> Vec<String> {
        list.iter().map(|s| s.to_string()).collect()
    }

    #[test]
    fn go_style_flags() {
        let unit = args(&[
            "-listen",
            "127.0.0.1:8787",
            "-backend",
            "http://127.0.0.1:8792",
        ]);
        let parsed = parse_args(unit).unwrap();
        assert_eq!(
            (
                parsed.listen.as_str(),
                parsed.backend.as_str(),
                parsed.changes_backend
            ),
            ("127.0.0.1:8787", "http://127.0.0.1:8792", None)
        );
        let parsed = parse_args(args(&[
            "--listen=127.0.0.1:9000",
            "-changes-backend",
            "http://127.0.0.1:8793",
        ]))
        .unwrap();
        assert_eq!(parsed.listen, "127.0.0.1:9000");
        assert_eq!(
            parsed.changes_backend.as_deref(),
            Some("http://127.0.0.1:8793")
        );
        assert!(parse_args(args(&["-port", "1"])).is_err());
        assert!(parse_args(args(&["-listen"])).is_err());
    }
}
