//! Ports of the Go portal tests (main_test.go, oidc_test.go). A fake Thunder
//! issuer runs over real TLS; the engine is a plain loopback HTTP server.

use std::collections::HashMap;
use std::convert::Infallible;
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::{Arc, Mutex, OnceLock};
use std::time::{Duration, SystemTime, UNIX_EPOCH};

use axum_core::body::Body;
use base64::Engine;
use base64::engine::general_purpose::URL_SAFE_NO_PAD;
use http::{Request, Response, StatusCode, header};
use http_body_util::BodyExt;
use hyper::body::Incoming;
use hyper::service::service_fn;
use hyper_util::rt::TokioIo;
use ring::rand::SystemRandom;
use ring::signature::{
    ECDSA_P256_SHA256_FIXED_SIGNING, EcdsaKeyPair, KeyPair, RSA_PKCS1_SHA256, RsaKeyPair,
    RsaPublicKeyComponents,
};
use serde_json::{Map, Value, json};
use sha2::{Digest, Sha256};
use tokio::net::TcpListener;
use url::Url;

use crate::oidc::{self, OidcAuth, Settings};
use crate::portal::Portal;
use crate::web::Reply;

const CLIENT_ID: &str = "software-factory-portal";
const SECRET: &str = "test-client-secret";

fn b64(bytes: &[u8]) -> String {
    URL_SAFE_NO_PAD.encode(bytes)
}

fn now() -> i64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap()
        .as_secs() as i64
}

/// Test-only RSA-2048 keys (PKCS#1 DER, made with `openssl genpkey`): ring cannot
/// generate RSA keys, and they protect nothing.
fn rsa_key() -> &'static RsaKeyPair {
    static KEY: OnceLock<RsaKeyPair> = OnceLock::new();
    KEY.get_or_init(|| RsaKeyPair::from_der(include_bytes!("testdata/rsa-1.der")).unwrap())
}

fn foreign_rsa_key() -> &'static RsaKeyPair {
    static KEY: OnceLock<RsaKeyPair> = OnceLock::new();
    KEY.get_or_init(|| RsaKeyPair::from_der(include_bytes!("testdata/rsa-foreign.der")).unwrap())
}

fn sign_jwt(header: Value, claims: &Map<String, Value>, sign: impl Fn(&[u8]) -> Vec<u8>) -> String {
    let input = format!(
        "{}.{}",
        b64(header.to_string().as_bytes()),
        b64(Value::Object(claims.clone()).to_string().as_bytes())
    );
    let signature = sign(input.as_bytes());
    format!("{input}.{}", b64(&signature))
}

fn rs256_with(key: &RsaKeyPair, input: &[u8]) -> Vec<u8> {
    let mut signature = vec![0; key.public().modulus_len()];
    key.sign(
        &RSA_PKCS1_SHA256,
        &SystemRandom::new(),
        input,
        &mut signature,
    )
    .unwrap();
    signature
}

type ClaimsHook = Box<dyn Fn(&mut Map<String, Value>) + Send + Sync>;

#[derive(Clone)]
struct Grant {
    challenge: String,
    nonce: String,
    redirect: String,
}

struct FakeIssuer {
    url: String,
    cert_pem: String,
    ec_key: EcdsaKeyPair,
    codes: Mutex<HashMap<String, Grant>>,
    token_calls: AtomicUsize,
    id_token_hook: Mutex<Option<ClaimsHook>>,
}

impl FakeIssuer {
    async fn start() -> Arc<Self> {
        let _ = tokio_rustls::rustls::crypto::ring::default_provider().install_default();
        let rcgen::CertifiedKey { cert, key_pair } =
            rcgen::generate_simple_self_signed(vec!["127.0.0.1".to_owned()]).unwrap();
        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let issuer = Arc::new(Self {
            url: format!("https://{}", listener.local_addr().unwrap()),
            cert_pem: cert.pem(),
            ec_key: {
                let rng = SystemRandom::new();
                let pkcs8 =
                    EcdsaKeyPair::generate_pkcs8(&ECDSA_P256_SHA256_FIXED_SIGNING, &rng).unwrap();
                EcdsaKeyPair::from_pkcs8(&ECDSA_P256_SHA256_FIXED_SIGNING, pkcs8.as_ref(), &rng)
                    .unwrap()
            },
            codes: Mutex::default(),
            token_calls: AtomicUsize::new(0),
            id_token_hook: Mutex::default(),
        });
        let config = tokio_rustls::rustls::ServerConfig::builder()
            .with_no_client_auth()
            .with_single_cert(
                vec![cert.der().clone()],
                tokio_rustls::rustls::pki_types::PrivateKeyDer::Pkcs8(
                    key_pair.serialize_der().into(),
                ),
            )
            .unwrap();
        let acceptor = tokio_rustls::TlsAcceptor::from(Arc::new(config));
        let server = issuer.clone();
        tokio::spawn(async move {
            loop {
                let Ok((stream, _)) = listener.accept().await else {
                    continue;
                };
                let (acceptor, server) = (acceptor.clone(), server.clone());
                tokio::spawn(async move {
                    let Ok(stream) = acceptor.accept(stream).await else {
                        return;
                    };
                    let service = service_fn(move |request: Request<Incoming>| {
                        let server = server.clone();
                        async move { Ok::<_, Infallible>(server.serve(request).await) }
                    });
                    let _ = hyper::server::conn::http1::Builder::new()
                        .serve_connection(TokioIo::new(stream), service)
                        .await;
                });
            }
        });
        issuer
    }

    async fn serve(&self, request: Request<Incoming>) -> Response<Body> {
        let base = &self.url;
        let reply = |status: StatusCode, body: Value| {
            let mut response = Response::new(Body::from(body.to_string()));
            *response.status_mut() = status;
            response
        };
        match (request.method().as_str(), request.uri().path()) {
            ("GET", "/.well-known/openid-configuration") => reply(
                StatusCode::OK,
                json!({"issuer": base, "authorization_endpoint": format!("{base}/oauth2/authorize"),
                       "token_endpoint": format!("{base}/oauth2/token"), "jwks_uri": format!("{base}/oauth2/jwks"),
                       "end_session_endpoint": format!("{base}/oauth2/logout")}),
            ),
            ("GET", "/oauth2/jwks") => {
                let point = self.ec_key.public_key().as_ref(); // 0x04 || x || y
                let (x, y) = point[1..].split_at(32);
                let public: RsaPublicKeyComponents<Vec<u8>> = rsa_key().public().into();
                reply(
                    StatusCode::OK,
                    json!({"keys": [
                        {"kty": "RSA", "kid": "rsa-1", "use": "sig", "alg": "RS256",
                         "n": b64(&public.n),
                         "e": b64(&public.e)},
                        {"kty": "EC", "kid": "ec-1", "use": "sig", "crv": "P-256", "x": b64(x), "y": b64(y)},
                    ]}),
                )
            }
            ("POST", "/oauth2/token") => {
                self.token_calls.fetch_add(1, Ordering::SeqCst);
                let body = request.into_body().collect().await.unwrap().to_bytes();
                let form: HashMap<String, String> =
                    url::form_urlencoded::parse(&body).into_owned().collect();
                let field = |key: &str| form.get(key).cloned().unwrap_or_default();
                let grant = self.codes.lock().unwrap().remove(&field("code"));
                let valid = grant.as_ref().is_some_and(|grant| {
                    field("grant_type") == "authorization_code"
                        && field("client_id") == CLIENT_ID
                        && field("client_secret") == SECRET
                        && field("redirect_uri") == grant.redirect
                        && b64(&Sha256::digest(field("code_verifier").as_bytes()))
                            == grant.challenge
                });
                let Some(grant) = grant.filter(|_| valid) else {
                    return reply(StatusCode::BAD_REQUEST, json!({"error": "invalid_grant"}));
                };
                let mut claims = self.claims(&grant.nonce);
                if let Some(hook) = self.id_token_hook.lock().unwrap().as_ref() {
                    hook(&mut claims);
                }
                reply(
                    StatusCode::OK,
                    json!({"access_token": "opaque", "token_type": "Bearer", "id_token": self.sign_rs256(&claims, "rsa-1")}),
                )
            }
            _ => reply(StatusCode::NOT_FOUND, json!({})),
        }
    }

    fn claims(&self, nonce: &str) -> Map<String, Value> {
        let now = now();
        json!({"iss": self.url, "sub": "user-1", "aud": CLIENT_ID, "exp": now + 900, "iat": now, "nonce": nonce,
               "given_name": "Ada", "family_name": "Lovelace", "email": "ada@example.test"})
        .as_object()
        .unwrap()
        .clone()
    }

    fn sign_rs256(&self, claims: &Map<String, Value>, kid: &str) -> String {
        sign_jwt(
            json!({"alg": "RS256", "kid": kid, "typ": "JWT"}),
            claims,
            |input| rs256_with(rsa_key(), input),
        )
    }

    fn sign_es256(&self, claims: &Map<String, Value>) -> String {
        sign_jwt(json!({"alg": "ES256", "kid": "ec-1"}), claims, |input| {
            self.ec_key
                .sign(&SystemRandom::new(), input)
                .unwrap()
                .as_ref()
                .to_vec()
        })
    }

    fn auth(&self) -> OidcAuth {
        let http = reqwest::Client::builder()
            .add_root_certificate(reqwest::Certificate::from_pem(self.cert_pem.as_bytes()).unwrap())
            .build()
            .unwrap();
        OidcAuth::new(Settings {
            issuer: self.url.clone(),
            client_id: CLIENT_ID.into(),
            client_secret: SECRET.into(),
            redirect_url: Url::parse("http://127.0.0.1:8787/auth/callback").unwrap(),
            scopes: String::new(),
            session_ttl: Duration::ZERO,
            http,
        })
    }

    fn add_code(&self, code: &str, authorize: &Url) {
        let q = query(authorize);
        self.codes.lock().unwrap().insert(
            code.into(),
            Grant {
                challenge: q["code_challenge"].clone(),
                nonce: q["nonce"].clone(),
                redirect: q["redirect_uri"].clone(),
            },
        );
    }
}

/// A loopback engine; with `seen` it records the Cookie header of every request.
type EngineFuture = std::pin::Pin<Box<dyn Future<Output = Response<Body>> + Send>>;

async fn start_engine(
    handler: impl Fn(Request<Incoming>) -> EngineFuture + Send + Sync + 'static,
) -> String {
    let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
    let address = listener.local_addr().unwrap().to_string();
    let handler = Arc::new(handler);
    tokio::spawn(async move {
        loop {
            let Ok((stream, _)) = listener.accept().await else {
                continue;
            };
            let handler = handler.clone();
            tokio::spawn(async move {
                let service = service_fn(move |request| {
                    let future = handler(request);
                    async move { Ok::<_, Infallible>(future.await) }
                });
                let _ = hyper::server::conn::http1::Builder::new()
                    .serve_connection(TokioIo::new(stream), service)
                    .await;
            });
        }
    });
    address
}

async fn recording_engine() -> (String, Arc<Mutex<Vec<String>>>) {
    let seen = Arc::new(Mutex::new(Vec::new()));
    let log = seen.clone();
    let address = start_engine(move |request| {
        let cookie = request
            .headers()
            .get(header::COOKIE)
            .map(|v| v.to_str().unwrap().to_owned())
            .unwrap_or_default();
        log.lock().unwrap().push(cookie);
        Box::pin(async { Response::new(Body::from("[]")) })
    })
    .await;
    (address, seen)
}

struct Sent {
    status: StatusCode,
    headers: http::HeaderMap,
    body: String,
}

impl Sent {
    fn location(&self) -> String {
        self.headers
            .get(header::LOCATION)
            .map(|v| v.to_str().unwrap().to_owned())
            .unwrap_or_default()
    }
    /// (name, value, attributes) of every Set-Cookie header.
    fn cookies(&self) -> Vec<(String, String, String)> {
        self.headers
            .get_all(header::SET_COOKIE)
            .iter()
            .map(|v| {
                let line = v.to_str().unwrap();
                let (pair, attributes) = line.split_once("; ").unwrap_or((line, ""));
                let (name, value) = pair.split_once('=').unwrap();
                (name.to_owned(), value.to_owned(), attributes.to_owned())
            })
            .collect()
    }
}

async fn collect(reply: Reply) -> Sent {
    let (head, body) = reply.into_parts();
    let body = String::from_utf8_lossy(&body.collect().await.unwrap().to_bytes()).into_owned();
    Sent {
        status: head.status,
        headers: head.headers,
        body,
    }
}

fn request(method: &str, path: &str, host: &str, body: &str) -> Request<Body> {
    Request::builder()
        .method(method)
        .uri(path)
        .header(header::HOST, host)
        .header(header::ORIGIN, "http://127.0.0.1:8787")
        .body(Body::from(body.to_owned()))
        .unwrap()
}

fn browser(path: &str, cookies: &[(String, String)]) -> Request<Body> {
    let mut builder = Request::builder()
        .uri(path)
        .header(header::HOST, "127.0.0.1:8787")
        .header("sec-fetch-mode", "navigate")
        .header(header::ACCEPT, "text/html");
    if !cookies.is_empty() {
        let line: Vec<String> = cookies.iter().map(|(n, v)| format!("{n}={v}")).collect();
        builder = builder.header(header::COOKIE, line.join("; "));
    }
    builder.body(Body::empty()).unwrap()
}

fn query(url: &Url) -> HashMap<String, String> {
    url.query_pairs().into_owned().collect()
}

fn pairs(cookies: Vec<(String, String, String)>) -> Vec<(String, String)> {
    cookies.into_iter().map(|(n, v, _)| (n, v)).collect()
}

#[tokio::test]
async fn portal_routes() {
    let engine = start_engine(|request| {
        Box::pin(async move {
            match request.uri().path() {
                "/api/tasks" => {
                    let unchanged = request.method() == "POST"
                        && request.uri().query() == Some("filter=active")
                        && request.headers()[header::HOST] == "127.0.0.1:8787"
                        && request.headers()[header::ORIGIN] == "http://127.0.0.1:8787";
                    let body = request.into_body().collect().await.unwrap().to_bytes();
                    let mut response = Response::new(Body::empty());
                    *response.status_mut() = if unchanged && &body[..] == b"{}" {
                        StatusCode::CREATED
                    } else {
                        StatusCode::IM_A_TEAPOT
                    };
                    response
                }
                "/apps/example/production/" => Response::builder()
                    .status(StatusCode::TEMPORARY_REDIRECT)
                    .header(
                        header::LOCATION,
                        "http://127.0.0.1:8788/apps/example/production/",
                    )
                    .body(Body::empty())
                    .unwrap(),
                _ => Response::builder()
                    .status(StatusCode::NOT_FOUND)
                    .body(Body::empty())
                    .unwrap(),
            }
        })
    })
    .await;
    let portal = Portal::new(engine, None);
    let cases = [
        (
            "GET",
            "/?task=example",
            "",
            "",
            200,
            "id=\"task-detail\"",
            "",
        ),
        (
            "GET",
            "/?view=repositories",
            "",
            "",
            200,
            // A marker of the cabinet page that every version has.
            "id=\"global-error\"",
            "",
        ),
        (
            "GET",
            "/static/app.js?v=5",
            "",
            "",
            200,
            "function loadDiff",
            "",
        ),
        ("GET", "/static/validate.cjs", "", "", 404, "", ""),
        ("GET", "/", "", "", 200, "id=\"harness-form\"", ""),
        (
            "GET",
            "/?utm_source=bookmark",
            "",
            "",
            200,
            "id=\"harness-form\"",
            "",
        ),
        (
            "GET",
            "/?view=tasks&create=1",
            "",
            "",
            200,
            "id=\"create-panel\"",
            "",
        ),
        (
            "GET",
            "/?view=overview",
            "",
            "",
            200,
            "id=\"overview-content\"",
            "",
        ),
        (
            "GET",
            "/?system=substrate",
            "",
            "",
            200,
            "id=\"substrate-checks\"",
            "",
        ),
        (
            "GET",
            "/control-center?task=example",
            "",
            "",
            200,
            "id=\"harness-form\"",
            "",
        ),
        (
            "GET",
            "/control-center",
            "",
            "",
            200,
            "id=\"harness-form\"",
            "",
        ),
        ("POST", "/control-center", "", "", 405, "", ""),
        ("GET", "/changes", "", "", 200, "id=\"change-form\"", ""),
        ("GET", "/process", "", "", 200, "id=\"log-form\"", ""),
        ("GET", "/automations", "", "", 200, "id=\"server-form\"", ""),
        ("GET", "/map", "", "", 200, "id=\"live-map\"", ""),
        ("POST", "/changes", "", "", 405, "", ""),
        ("GET", "/invented", "", "", 404, "", ""),
        ("GET", "/", "", "elsewhere.example", 400, "", ""),
        ("POST", "/api/tasks?filter=active", "{}", "", 201, "", ""),
        (
            "GET",
            "/apps/example/production/",
            "",
            "",
            307,
            "",
            "http://127.0.0.1:8788/apps/example/production/",
        ),
    ];
    for (method, path, body, host, status, contains, location) in cases {
        let host = if host.is_empty() {
            "127.0.0.1:8787"
        } else {
            host
        };
        let sent = collect(portal.handle(request(method, path, host, body)).await).await;
        assert_eq!(
            sent.status.as_u16(),
            status,
            "{method} {path} {host}: {}",
            sent.body
        );
        assert!(
            sent.body.contains(contains),
            "{method} {path}: body lacks {contains}"
        );
        assert_eq!(sent.location(), location, "{method} {path}");
        assert_eq!(sent.headers["x-factory-web"], "Rust");
    }
}

#[tokio::test]
async fn engine_down_is_bad_gateway() {
    let portal = Portal::new("127.0.0.1:9".into(), None);
    let sent = collect(
        portal
            .handle(request("GET", "/api/tasks", "127.0.0.1:8787", ""))
            .await,
    )
    .await;
    assert_eq!(sent.status, StatusCode::BAD_GATEWAY);
    assert_eq!(
        sent.body.trim(),
        r#"{"detail":"Конвейер временно недоступен"}"#
    );
}

#[tokio::test]
async fn oidc_flag_off() {
    assert!(
        oidc::settings_from_env("127.0.0.1:8787", |_| String::new())
            .unwrap()
            .is_none()
    );
    let partial = |key: &str| {
        if key == "FACTORY_OIDC_ISSUER" {
            "https://id.example.test".into()
        } else {
            String::new()
        }
    };
    assert!(
        oidc::settings_from_env("127.0.0.1:8787", partial).is_err(),
        "partial OIDC configuration must fail closed"
    );

    let (engine, _) = recording_engine().await;
    let portal = Portal::new(engine, None);
    for (path, status) in [
        ("/", 200),
        ("/api/tasks", 200),
        ("/auth/me", 404),
        ("/auth/login", 404),
        ("/healthz", 204),
    ] {
        let sent = collect(portal.handle(browser(path, &[])).await).await;
        assert_eq!(sent.status.as_u16(), status, "flag off: {path}");
        assert_eq!(sent.location(), "", "flag off: {path}");
        if path == "/" {
            assert!(
                !sent.body.contains("class=\"factory-user\""),
                "unsigned portal pages must omit the user badge"
            );
        }
    }
}

#[test]
fn oidc_settings_from_env() {
    use std::os::unix::fs::PermissionsExt;
    let dir = tempfile::tempdir().unwrap();
    let secret_file = dir.path().join("secret");
    std::fs::write(&secret_file, format!("{SECRET}\n")).unwrap();
    std::fs::set_permissions(&secret_file, std::fs::Permissions::from_mode(0o644)).unwrap();
    let mut env = HashMap::from([
        ("FACTORY_OIDC_ISSUER", "https://id.example.test/".to_owned()),
        ("FACTORY_OIDC_CLIENT_ID", CLIENT_ID.to_owned()),
        (
            "FACTORY_OIDC_CLIENT_SECRET_FILE",
            secret_file.display().to_string(),
        ),
    ]);
    fn lookup(env: &HashMap<&'static str, String>) -> impl Fn(&str) -> String + use<> {
        let env = env.clone();
        move |key: &str| env.get(key).cloned().unwrap_or_default()
    }
    assert!(
        oidc::settings_from_env("127.0.0.1:8797", lookup(&env)).is_err(),
        "world-readable secret file"
    );
    std::fs::set_permissions(&secret_file, std::fs::Permissions::from_mode(0o600)).unwrap();
    let settings = oidc::settings_from_env("127.0.0.1:8797", lookup(&env))
        .unwrap()
        .unwrap();
    assert_eq!(settings.issuer, "https://id.example.test");
    assert_eq!(settings.client_secret, SECRET);
    assert_eq!(
        settings.redirect_url.as_str(),
        "http://127.0.0.1:8797/auth/callback"
    );
    assert_eq!(settings.session_ttl, Duration::from_secs(12 * 3600));

    env.insert("FACTORY_OIDC_SESSION_TTL", "30s".into());
    assert!(
        oidc::settings_from_env("127.0.0.1:8797", lookup(&env)).is_err(),
        "session TTL below 1m"
    );
    env.remove("FACTORY_OIDC_SESSION_TTL");
    env.insert("FACTORY_OIDC_ISSUER", "http://id.example.test".into());
    assert!(
        oidc::settings_from_env("127.0.0.1:8797", lookup(&env)).is_err(),
        "non-https issuer must be rejected"
    );
}

#[tokio::test]
async fn oidc_redirects_to_issuer() {
    let issuer = FakeIssuer::start().await;
    let (engine, seen) = recording_engine().await;
    let portal = Portal::new(engine, Some(issuer.auth()));

    let sent = collect(portal.handle(browser("/?task=example", &[])).await).await;
    assert_eq!(sent.status, StatusCode::FOUND);
    let location = Url::parse(&sent.location()).unwrap();
    let q = query(&location);
    assert!(
        location
            .as_str()
            .starts_with(&format!("{}/oauth2/authorize?", issuer.url)),
        "{location}"
    );
    assert_eq!(q["client_id"], CLIENT_ID);
    assert_eq!(q["response_type"], "code");
    assert_eq!(q["redirect_uri"], "http://127.0.0.1:8787/auth/callback");
    assert_eq!(q["code_challenge_method"], "S256");
    assert_eq!(q["code_challenge"].len(), 43);
    assert!(!q["state"].is_empty() && !q["nonce"].is_empty() && q["scope"].contains("openid"));
    let cookies = sent.cookies();
    assert_eq!(cookies.len(), 1);
    let (_, value, attributes) = &cookies[0];
    assert_eq!(value, &q["state"]);
    assert!(attributes.contains("HttpOnly") && attributes.contains("SameSite=Lax"));
    assert!(attributes.contains("Path=/auth/callback") && !attributes.contains("Domain"));

    for (path, status) in [
        ("/api/tasks", 401),
        ("/static/app.js", 401),
        ("/auth/me", 401),
        ("/healthz", 204),
    ] {
        let plain = Request::builder()
            .uri(path)
            .header(header::HOST, "127.0.0.1:8787")
            .body(Body::empty())
            .unwrap();
        let sent = collect(portal.handle(plain).await).await;
        assert_eq!(sent.status.as_u16(), status, "{path}");
    }
    assert!(
        seen.lock().unwrap().is_empty(),
        "unauthenticated request reached the engine"
    );

    // Non-canonical loopback names are sent to the registered origin first.
    let mut other_name = browser("/", &[]);
    other_name
        .headers_mut()
        .insert(header::HOST, "localhost:8787".parse().unwrap());
    let sent = collect(portal.handle(other_name).await).await;
    assert_eq!(sent.status, StatusCode::FOUND);
    assert_eq!(sent.location(), "http://127.0.0.1:8787/");
}

/// Drives the browser side: portal, fake authorize, callback.
async fn login(portal: &Portal, issuer: &FakeIssuer, path: &str) -> Sent {
    let start = collect(portal.handle(browser(path, &[])).await).await;
    let authorize = Url::parse(&start.location()).unwrap();
    let code = crate::web::random_token();
    issuer.add_code(&code, &authorize);
    let q = query(&authorize);
    let callback = format!(
        "/auth/callback?{}",
        url::form_urlencoded::Serializer::new(String::new())
            .append_pair("code", &code)
            .append_pair("state", &q["state"])
            .append_pair("iss", &issuer.url)
            .finish()
    );
    collect(
        portal
            .handle(browser(&callback, &pairs(start.cookies())))
            .await,
    )
    .await
}

#[tokio::test]
async fn oidc_login_creates_session() {
    let issuer = FakeIssuer::start().await;
    let (engine, seen) = recording_engine().await;
    let portal = Portal::new(engine, Some(issuer.auth()));
    let callback = login(&portal, &issuer, "/?view=repositories").await;
    assert_eq!(callback.status, StatusCode::SEE_OTHER, "{}", callback.body);
    assert_eq!(callback.location(), "/?view=repositories");
    let (name, value, attributes) = callback
        .cookies()
        .into_iter()
        .find(|(name, value, _)| name == "sf_session_8787" && !value.is_empty())
        .expect("session cookie");
    assert!(attributes.contains("HttpOnly") && attributes.contains("SameSite=Lax"));
    assert!(attributes.contains("Path=/;") && !attributes.contains("Domain"));
    let session = vec![(name, value)];

    let me = collect(portal.handle(browser("/auth/me", &session)).await).await;
    assert_eq!(me.status, StatusCode::OK);
    assert_eq!(
        me.body.trim(),
        r#"{"email":"ada@example.test","name":"Ada Lovelace"}"#
    );

    for (path, marker) in [
        ("/", "id=\"harness-form\""),
        ("/control-center", "id=\"harness-form\""),
        ("/?task=example", "id=\"task-detail\""),
    ] {
        let page = collect(portal.handle(browser(path, &session)).await).await;
        assert_eq!(page.status, StatusCode::OK);
        assert!(page.body.contains("class=\"factory-user\"") && page.body.contains("Ada Lovelace"));
        assert!(page.body.contains(marker), "{path} lacks {marker}");
        assert_eq!(page.headers[header::CACHE_CONTROL], "no-store");
    }

    let mut api = request("GET", "/api/tasks", "127.0.0.1:8787", "");
    let cookie_line = format!("{}={}; other=kept", session[0].0, session[0].1);
    api.headers_mut()
        .insert(header::COOKIE, cookie_line.parse().unwrap());
    let sent = collect(portal.handle(api).await).await;
    assert_eq!(sent.status, StatusCode::OK);
    assert_eq!(
        *seen.lock().unwrap(),
        vec!["other=kept".to_owned()],
        "engine must not see portal cookies"
    );

    let logout = collect(portal.handle(browser("/auth/logout", &session)).await).await;
    let target = Url::parse(&logout.location()).unwrap();
    assert_eq!(logout.status, StatusCode::SEE_OTHER);
    assert!(
        target
            .as_str()
            .starts_with(&format!("{}/oauth2/logout?", issuer.url))
    );
    assert_eq!(
        query(&target)["post_logout_redirect_uri"],
        "http://127.0.0.1:8787/"
    );
    let after = collect(portal.handle(browser("/auth/me", &session)).await).await;
    assert_eq!(
        after.status,
        StatusCode::UNAUTHORIZED,
        "session must be revoked after logout"
    );
}

#[tokio::test]
async fn oidc_state_mismatch_rejected() {
    let issuer = FakeIssuer::start().await;
    let (engine, _) = recording_engine().await;
    let portal = Portal::new(engine, Some(issuer.auth()));
    let start = collect(portal.handle(browser("/", &[])).await).await;
    let authorize = Url::parse(&start.location()).unwrap();
    let state = query(&authorize)["state"].clone();
    let state_cookies = pairs(start.cookies());
    let other = collect(portal.handle(browser("/", &[])).await).await;
    let other_state = query(&Url::parse(&other.location()).unwrap())["state"].clone();

    let callback = |code: &str, state: &str| format!("/auth/callback?code={code}&state={state}");
    let tampered = vec![(state_cookies[0].0.clone(), other_state.clone())];
    type Case<'a> = (&'a str, &'a str, &'a [(String, String)]);
    let cases: [Case; 5] = [
        ("no cookie", &state, &[]),
        ("state from other login", &other_state, &state_cookies),
        ("forged state", "forged", &state_cookies),
        ("missing state", "", &state_cookies),
        ("cookie value tampered", &state, &tampered),
    ];
    for (name, state, cookies) in cases {
        let sent = collect(portal.handle(browser(&callback("x", state), cookies)).await).await;
        assert_eq!(sent.status, StatusCode::BAD_REQUEST, "{name}");
        assert!(
            !sent
                .cookies()
                .iter()
                .any(|(n, v, _)| n.starts_with("sf_session_") && !v.is_empty()),
            "{name}: session issued on state mismatch"
        );
    }
    assert_eq!(
        issuer.token_calls.load(Ordering::SeqCst),
        0,
        "code must not be redeemed on state mismatch"
    );

    // A state can be used only once.
    let code = crate::web::random_token();
    issuer.add_code(&code, &authorize);
    let ok = collect(
        portal
            .handle(browser(&callback(&code, &state), &state_cookies))
            .await,
    )
    .await;
    let replay = collect(
        portal
            .handle(browser(&callback(&code, &state), &state_cookies))
            .await,
    )
    .await;
    assert_eq!(
        (ok.status, replay.status),
        (StatusCode::SEE_OTHER, StatusCode::BAD_REQUEST)
    );

    // A response claiming another issuer (RFC 9207 iss) is rejected.
    let start = collect(portal.handle(browser("/", &[])).await).await;
    let state = query(&Url::parse(&start.location()).unwrap())["state"].clone();
    let mixup = format!("/auth/callback?code=x&state={state}&iss=https%3A%2F%2Fevil.example");
    let sent = collect(
        portal
            .handle(browser(&mixup, &pairs(start.cookies())))
            .await,
    )
    .await;
    assert_eq!(sent.status, StatusCode::BAD_REQUEST, "issuer mix-up");
}

#[tokio::test]
async fn id_token_validation() {
    let issuer = FakeIssuer::start().await;
    let auth = issuer.auth();
    let edit = |change: &dyn Fn(&mut Map<String, Value>)| {
        let mut claims = issuer.claims("n");
        change(&mut claims);
        claims
    };
    let cases: Vec<(&str, String, bool)> = vec![
        (
            "valid RS256",
            issuer.sign_rs256(&issuer.claims("n"), "rsa-1"),
            true,
        ),
        ("valid ES256", issuer.sign_es256(&issuer.claims("n")), true),
        (
            "audience list",
            issuer.sign_rs256(
                &edit(&|c| {
                    c.insert("aud".into(), json!(["other", CLIENT_ID]));
                    c.insert("azp".into(), json!(CLIENT_ID));
                }),
                "rsa-1",
            ),
            true,
        ),
        (
            "wrong issuer",
            issuer.sign_rs256(
                &edit(&|c| _ = c.insert("iss".into(), json!("https://evil.example"))),
                "rsa-1",
            ),
            false,
        ),
        (
            "wrong audience",
            issuer.sign_rs256(
                &edit(&|c| _ = c.insert("aud".into(), json!("other-client"))),
                "rsa-1",
            ),
            false,
        ),
        (
            "wrong azp",
            issuer.sign_rs256(
                &edit(&|c| {
                    c.insert("aud".into(), json!([CLIENT_ID, "x"]));
                    c.insert("azp".into(), json!("x"));
                }),
                "rsa-1",
            ),
            false,
        ),
        (
            "expired",
            issuer.sign_rs256(
                &edit(&|c| _ = c.insert("exp".into(), json!(now() - 300))),
                "rsa-1",
            ),
            false,
        ),
        (
            "missing exp",
            issuer.sign_rs256(&edit(&|c| _ = c.remove("exp")), "rsa-1"),
            false,
        ),
        (
            "wrong nonce",
            issuer.sign_rs256(&issuer.claims("other"), "rsa-1"),
            false,
        ),
        (
            "unknown kid",
            issuer.sign_rs256(&issuer.claims("n"), "rsa-unknown"),
            false,
        ),
        (
            "foreign key",
            sign_jwt(
                json!({"alg": "RS256", "kid": "rsa-1"}),
                &issuer.claims("n"),
                |input| rs256_with(foreign_rsa_key(), input),
            ),
            false,
        ),
        (
            "tampered payload",
            {
                let token = issuer.sign_rs256(&issuer.claims("n"), "rsa-1");
                let parts: Vec<&str> = token.split('.').collect();
                let forged = edit(&|c| _ = c.insert("sub".into(), json!("admin")));
                format!(
                    "{}.{}.{}",
                    parts[0],
                    b64(Value::Object(forged).to_string().as_bytes()),
                    parts[2]
                )
            },
            false,
        ),
        (
            "alg none",
            sign_jwt(json!({"alg": "none"}), &issuer.claims("n"), |_| Vec::new()),
            false,
        ),
        (
            "HS256 confusion",
            sign_jwt(
                json!({"alg": "HS256", "kid": "rsa-1"}),
                &issuer.claims("n"),
                |_| b"x".to_vec(),
            ),
            false,
        ),
    ];
    for (name, token, ok) in cases {
        let result = auth.verify_id_token(&token, "n").await;
        assert_eq!(result.is_ok(), ok, "{name}: {result:?}");
    }

    // A bad token from the token endpoint never produces a session.
    let (engine, _) = recording_engine().await;
    let portal = Portal::new(engine, Some(issuer.auth()));
    *issuer.id_token_hook.lock().unwrap() = Some(Box::new(|c| {
        _ = c.insert("aud".into(), json!("someone-else"))
    }));
    let sent = login(&portal, &issuer, "/").await;
    assert_eq!(sent.status, StatusCode::UNAUTHORIZED, "invalid id token");
    assert!(
        !sent
            .cookies()
            .iter()
            .any(|(n, v, _)| n == "sf_session_8787" && !v.is_empty())
    );
}

/// Go's ServeMux redirects non-canonical paths before routing and takes the
/// Host from an absolute-form request target; neither may reach the engine.
#[tokio::test]
async fn non_canonical_requests_never_reach_engine() {
    let (engine, seen) = recording_engine().await;
    let portal = Portal::new(engine, None);
    for (path, location) in [
        ("/api/../openapi.json", "/openapi.json"),
        ("/api/%2e%2e/apps/x?y=1", "/apps/x?y=1"),
        ("//api/tasks", "/api/tasks"),
        ("/api/./tasks/", "/api/tasks/"),
        ("/api/%ff/../../docs", "/docs"),
    ] {
        let sent = collect(
            portal
                .handle(request("GET", path, "127.0.0.1:8787", ""))
                .await,
        )
        .await;
        assert_eq!(sent.status, StatusCode::MOVED_PERMANENTLY, "{path}");
        assert_eq!(sent.location(), location, "{path}");
    }
    assert!(
        seen.lock().unwrap().is_empty(),
        "non-canonical path reached the engine"
    );

    let absolute = Request::builder()
        .uri("http://evil.example/api/tasks")
        .header(header::HOST, "127.0.0.1:8787")
        .body(Body::empty())
        .unwrap();
    let sent = collect(portal.handle(absolute).await).await;
    assert_eq!(
        sent.status,
        StatusCode::BAD_REQUEST,
        "absolute-form target names the host"
    );

    let mut doubled = request("GET", "/api/tasks", "127.0.0.1:8787", "");
    doubled
        .headers_mut()
        .append(header::HOST, "evil.example".parse().unwrap());
    let sent = collect(portal.handle(doubled).await).await;
    assert_eq!(
        sent.status,
        StatusCode::BAD_REQUEST,
        "duplicate Host headers"
    );
    assert!(seen.lock().unwrap().is_empty());
}

/// Strangler routing: ported endpoints go to the Rust engine, the rest of
/// /api stays on the Python engine.
#[tokio::test]
async fn changes_api_goes_to_the_rust_engine() {
    let (python, python_seen) = recording_engine().await;
    let (rust, rust_seen) = recording_engine().await;
    let portal = Portal::new(python, None).with_changes_backend(rust);
    for path in [
        "/api/changes",
        "/api/changes/0123456789abcdef",
        "/api/process/logs",
        "/api/process/logs/demo-tickets/overview",
        "/api/improvements/0123456789abcdef",
        "/api/tasks",
        "/api/changesets",
        "/api/processes",
    ] {
        let sent = collect(
            portal
                .handle(request("GET", path, "127.0.0.1:8787", ""))
                .await,
        )
        .await;
        assert_eq!(sent.status, StatusCode::OK, "{path}");
    }
    assert_eq!(
        rust_seen.lock().unwrap().len(),
        5,
        "/api/changes, /api/process and /api/improvements paths"
    );
    assert_eq!(
        python_seen.lock().unwrap().len(),
        3,
        "/api/tasks and the look-alikes"
    );
}

async fn identity_engine() -> (String, Arc<Mutex<Vec<String>>>) {
    let seen = Arc::new(Mutex::new(Vec::new()));
    let log = seen.clone();
    let address = start_engine(move |request| {
        let user = request
            .headers()
            .get("x-factory-user")
            .map(|v| v.to_str().unwrap().to_owned())
            .unwrap_or_default();
        log.lock().unwrap().push(user);
        Box::pin(async { Response::new(Body::from("[]")) })
    })
    .await;
    (address, seen)
}

/// The engines trust x-factory-user for audit, so only the portal may set it.
#[tokio::test]
async fn the_portal_alone_names_the_user_to_the_engine() {
    let (engine, seen) = identity_engine().await;
    let open = Portal::new(engine.clone(), None);
    let mut forged = request("POST", "/api/changes/x/approve", "127.0.0.1:8787", "");
    forged
        .headers_mut()
        .insert("x-factory-user", "Admin".parse().unwrap());
    collect(open.handle(forged).await).await;
    assert_eq!(
        *seen.lock().unwrap(),
        vec![String::new()],
        "a client-supplied user is dropped"
    );

    let issuer = FakeIssuer::start().await;
    let guarded = Portal::new(engine, Some(issuer.auth()));
    let callback = login(&guarded, &issuer, "/").await;
    let session: Vec<(String, String)> = pairs(callback.cookies())
        .into_iter()
        .filter(|(n, v)| n == "sf_session_8787" && !v.is_empty())
        .collect();
    let mut signed_in = request("POST", "/api/changes/x/approve", "127.0.0.1:8787", "");
    signed_in.headers_mut().insert(
        header::COOKIE,
        format!("{}={}", session[0].0, session[0].1)
            .parse()
            .unwrap(),
    );
    signed_in
        .headers_mut()
        .insert("x-factory-user", "Admin".parse().unwrap());
    collect(guarded.handle(signed_in).await).await;
    assert_eq!(
        seen.lock().unwrap()[1],
        "Ada%20Lovelace%20%3Cada%40example.test%3E"
    );
}

/// Ported read endpoints go to the Rust engine; writes and everything not yet
/// ported stay on the Python engine.
#[tokio::test]
async fn ported_reads_go_to_the_rust_engine() {
    let (python, python_seen) = recording_engine().await;
    let (rust, rust_seen) = recording_engine().await;
    let portal = Portal::new(python, None).with_reads_backend(rust);
    let rust_paths = [
        ("GET", "/api/tasks"),
        ("GET", "/api/tasks/0eacd3b55651"),
        ("GET", "/api/tasks/0eacd3b55651/files"),
        ("GET", "/api/tasks/0eacd3b55651/source.zip"),
        ("GET", "/api/tasks/0eacd3b55651/diff"),
        ("HEAD", "/api/tasks/0eacd3b55651/changes.patch"),
    ];
    let python_paths = [
        ("POST", "/api/tasks"),
        ("POST", "/api/tasks/0eacd3b55651/approve"),
        ("GET", "/api/tasks/0eacd3b55651/runtime-logs"),
        ("GET", "/api/status"),
        ("GET", "/api/tasks/0eacd3b55651/files/extra"),
    ];
    for (method, path) in rust_paths.iter().chain(&python_paths) {
        collect(
            portal
                .handle(request(method, path, "127.0.0.1:8787", ""))
                .await,
        )
        .await;
    }
    assert_eq!(rust_seen.lock().unwrap().len(), rust_paths.len());
    assert_eq!(python_seen.lock().unwrap().len(), python_paths.len());
}

/// External systems call workflow webhooks without a portal session: the
/// token in the path protects them. Everything else still needs sign-in, and
/// the workflow API goes to the Rust engine.
#[tokio::test]
async fn webhooks_bypass_sign_in_and_reach_the_rust_engine() {
    let (python, python_seen) = recording_engine().await;
    let (rust, rust_seen) = recording_engine().await;
    let issuer = FakeIssuer::start().await;
    let portal = Portal::new(python, Some(issuer.auth())).with_changes_backend(rust);
    let hook = collect(
        portal
            .handle(request(
                "POST",
                "/hooks/insight-to-ticket/0123abcd",
                "127.0.0.1:8787",
                "{}",
            ))
            .await,
    )
    .await;
    assert_eq!(hook.status, StatusCode::OK);
    assert_eq!(
        rust_seen.lock().unwrap().len(),
        1,
        "the webhook reached the Rust engine"
    );
    let api = collect(
        portal
            .handle(request("GET", "/api/workflows", "127.0.0.1:8787", ""))
            .await,
    )
    .await;
    assert_eq!(
        api.status,
        StatusCode::UNAUTHORIZED,
        "the workflow API needs sign-in"
    );
    assert!(python_seen.lock().unwrap().is_empty());
}

/// External agents reach the factory's MCP server with a bearer key and no
/// portal session; managing the keys still needs sign-in.
#[tokio::test]
async fn the_mcp_endpoint_bypasses_sign_in_and_keys_do_not() {
    let (python, python_seen) = recording_engine().await;
    let (rust, rust_seen) = recording_engine().await;
    let issuer = FakeIssuer::start().await;
    let portal = Portal::new(python, Some(issuer.auth())).with_changes_backend(rust);
    let mcp = collect(
        portal
            .handle(request("POST", "/mcp", "127.0.0.1:8787", "{}"))
            .await,
    )
    .await;
    assert_eq!(mcp.status, StatusCode::OK);
    assert_eq!(
        rust_seen.lock().unwrap().len(),
        1,
        "/mcp reached the Rust engine"
    );
    let keys = collect(
        portal
            .handle(request("GET", "/api/mcp/keys", "127.0.0.1:8787", ""))
            .await,
    )
    .await;
    assert_eq!(keys.status, StatusCode::UNAUTHORIZED, "keys need sign-in");
    let nested = collect(
        portal
            .handle(request("POST", "/mcp/extra", "127.0.0.1:8787", "{}"))
            .await,
    )
    .await;
    assert_eq!(
        nested.status,
        StatusCode::UNAUTHORIZED,
        "only /mcp itself is open"
    );
    assert!(python_seen.lock().unwrap().is_empty());
}

#[tokio::test]
async fn the_workflow_api_goes_to_the_rust_engine() {
    let (python, _) = recording_engine().await;
    let (rust, rust_seen) = recording_engine().await;
    let portal = Portal::new(python, None).with_changes_backend(rust);
    for path in [
        "/api/workflows",
        "/api/workflows/catalog",
        "/api/mcp/keys",
        "/api/templates",
        "/api/me",
        "/api/ownership",
        "/api/workflows/executions/0123456789abcdef",
    ] {
        collect(
            portal
                .handle(request("GET", path, "127.0.0.1:8787", ""))
                .await,
        )
        .await;
    }
    assert_eq!(rust_seen.lock().unwrap().len(), 7);
}

#[test]
fn a_public_listen_needs_sign_in() {
    assert!(crate::web::listen_allowed("127.0.0.1:8787", false).is_ok());
    assert!(
        crate::web::listen_allowed("0.0.0.0:8787", false).is_err(),
        "never exposed without sign-in"
    );
    assert!(crate::web::listen_allowed("0.0.0.0:8787", true).is_ok());
    assert!(crate::web::listen_allowed("8787", true).is_err());
}

/// The Rust engine listens on loopback and trusts the portal: requests to it
/// carry its own loopback Host (a rebound browser page cannot) and the
/// page's host separately; clients cannot set that header.
#[tokio::test]
async fn the_rust_engine_gets_a_loopback_host_and_the_page_host() {
    let seen = Arc::new(Mutex::new(Vec::new()));
    let log = seen.clone();
    let rust = start_engine(move |request| {
        let header = |name: &str| {
            request
                .headers()
                .get(name)
                .map(|v| v.to_str().unwrap().to_owned())
                .unwrap_or_default()
        };
        log.lock()
            .unwrap()
            .push((header("host"), header("x-factory-host")));
        Box::pin(async { Response::new(Body::from("[]")) })
    })
    .await;
    let (python, _) = recording_engine().await;
    let portal = Portal::new(python, None).with_changes_backend(rust.clone());
    let mut forged = request("GET", "/api/workflows", "127.0.0.1:8787", "");
    forged.headers_mut().insert(
        "x-factory-host",
        http::HeaderValue::from_static("evil.example"),
    );
    collect(portal.handle(forged).await).await;
    assert_eq!(seen.lock().unwrap()[0], (rust, "127.0.0.1:8787".to_owned()));
}

#[test]
fn display_names_cannot_pose_as_an_email() {
    assert_eq!(
        crate::portal::user_label("Ада", "ada@example.test").as_deref(),
        Some("Ада <ada@example.test>")
    );
    assert_eq!(
        crate::portal::user_label("Evil <boss@example.test>", "").as_deref(),
        Some("Evil boss@example.test")
    );
    assert_eq!(crate::portal::user_label("", ""), None);
}

/// Behind a TLS ingress: an https callback on the public host, a client
/// secret readable by the container's group (Kubernetes fsGroup), never by
/// others; plain http stays loopback-only.
#[test]
fn oidc_works_behind_a_tls_ingress() {
    use std::os::unix::fs::PermissionsExt;
    let dir = tempfile::tempdir().unwrap();
    let secret_file = dir.path().join("secret");
    std::fs::write(&secret_file, format!("{SECRET}\n")).unwrap();
    std::fs::set_permissions(&secret_file, std::fs::Permissions::from_mode(0o440)).unwrap();
    let env = HashMap::from([
        ("FACTORY_OIDC_ISSUER", "https://id.example.test".to_owned()),
        ("FACTORY_OIDC_CLIENT_ID", CLIENT_ID.to_owned()),
        (
            "FACTORY_OIDC_CLIENT_SECRET_FILE",
            secret_file.display().to_string(),
        ),
        (
            "FACTORY_OIDC_REDIRECT_URL",
            "https://factory.example.com/auth/callback".to_owned(),
        ),
    ]);
    let lookup = |env: HashMap<&'static str, String>| {
        move |key: &str| env.get(key).cloned().unwrap_or_default()
    };
    let settings = oidc::settings_from_env("0.0.0.0:8787", lookup(env.clone()))
        .unwrap()
        .unwrap();
    assert_eq!(
        settings.redirect_url.as_str(),
        "https://factory.example.com/auth/callback"
    );
    let mut plain = env.clone();
    plain.insert(
        "FACTORY_OIDC_REDIRECT_URL",
        "http://factory.example.com/auth/callback".to_owned(),
    );
    assert!(
        oidc::settings_from_env("0.0.0.0:8787", lookup(plain)).is_err(),
        "http only on loopback"
    );
    std::fs::set_permissions(&secret_file, std::fs::Permissions::from_mode(0o444)).unwrap();
    assert!(
        oidc::settings_from_env("0.0.0.0:8787", lookup(env)).is_err(),
        "readable by others"
    );
}

/// The portal answers its public host (from the OIDC callback) as well as loopback.
#[tokio::test]
async fn the_public_host_is_served() {
    let (python, _) = recording_engine().await;
    let issuer = FakeIssuer::start().await;
    let portal = Portal::new(python.clone(), Some(issuer.auth())).with_changes_backend(python);
    let host = portal
        .public_host()
        .expect("an OIDC callback host")
        .to_owned();
    let ok = collect(portal.handle(request("GET", "/healthz", &host, "")).await).await;
    assert_eq!(ok.status, StatusCode::NO_CONTENT);
    let other = collect(
        portal
            .handle(request("GET", "/healthz", "elsewhere.example", ""))
            .await,
    )
    .await;
    assert_eq!(other.status, StatusCode::BAD_REQUEST);
}
