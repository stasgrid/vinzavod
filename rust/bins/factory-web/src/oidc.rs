//! Optional OpenID Connect sign-in (Authorization Code + PKCE) against the
//! shared Thunder identity provider. It is enabled only when FACTORY_OIDC_ISSUER,
//! FACTORY_OIDC_CLIENT_ID and a client secret file are configured; otherwise the
//! portal behaves exactly as before. Behaviour matches the former Go portal.

use std::collections::{BTreeMap, HashMap};
use std::os::unix::fs::PermissionsExt;
use std::path::PathBuf;
use std::sync::{Arc, Mutex};
use std::time::{Duration, SystemTime, UNIX_EPOCH};

use base64::Engine;
use base64::engine::general_purpose::URL_SAFE_NO_PAD;
use http::request::Parts;
use http::{HeaderMap, HeaderValue, Method, StatusCode, header};
use ring::signature::{
    ECDSA_P256_SHA256_FIXED, RSA_PKCS1_2048_8192_SHA256, RsaPublicKeyComponents, UnparsedPublicKey,
};
use serde::Deserialize;
use serde::de::DeserializeOwned;
use serde_json::{Map, Value};
use sha2::{Digest, Sha256};
use subtle::ConstantTimeEq;
use url::Url;

use crate::web::{self, Reply};

const DEFAULT_SCOPES: &str = "openid profile email";
const DEFAULT_SESSION_TTL: Duration = Duration::from_secs(12 * 3600);
const LOGIN_TTL: Duration = Duration::from_secs(10 * 60);
const CLOCK_SKEW: f64 = 60.0;
const MAX_PENDING_LOGINS: usize = 2048;
const MAX_SESSIONS: usize = 4096;
const JWKS_REFETCH_MINIMUM: Duration = Duration::from_secs(30);
const MAX_RESPONSE_BYTES: usize = 1 << 20;

pub struct Settings {
    pub issuer: String,
    pub client_id: String,
    pub client_secret: String,
    /// http://127.0.0.1:8787/auth/callback
    pub redirect_url: Url,
    pub scopes: String,
    pub session_ttl: Duration,
    pub http: reqwest::Client,
}

/// Returns `None` when OIDC is not configured at all. A partial configuration
/// is an error so the portal never silently runs open.
pub fn settings_from_env(
    listen: &str,
    getenv: impl Fn(&str) -> String,
) -> Result<Option<Settings>, String> {
    let issuer = getenv("FACTORY_OIDC_ISSUER")
        .trim()
        .trim_end_matches('/')
        .to_owned();
    let client_id = getenv("FACTORY_OIDC_CLIENT_ID").trim().to_owned();
    if issuer.is_empty() && client_id.is_empty() {
        return Ok(None);
    }
    if issuer.is_empty() || client_id.is_empty() {
        return Err("OIDC needs both FACTORY_OIDC_ISSUER and FACTORY_OIDC_CLIENT_ID".into());
    }
    match Url::parse(&issuer) {
        Ok(u)
            if u.scheme() == "https"
                && u.host_str().is_some()
                && u.query().is_none()
                && u.fragment().is_none() => {}
        _ => return Err("FACTORY_OIDC_ISSUER must be an https URL".into()),
    }

    let secret_file = match getenv("FACTORY_OIDC_CLIENT_SECRET_FILE").trim() {
        "" => {
            let home = getenv("HOME");
            if home.is_empty() {
                return Err("HOME is not set; set FACTORY_OIDC_CLIENT_SECRET_FILE".into());
            }
            PathBuf::from(home).join(".config/software-factory/oidc-client-secret")
        }
        path => PathBuf::from(path),
    };
    let metadata =
        std::fs::metadata(&secret_file).map_err(|e| format!("OIDC client secret file: {e}"))?;
    // Group read is how Kubernetes hands secret files to a container's fsGroup.
    if metadata.permissions().mode() & 0o007 != 0 {
        return Err("OIDC client secret file must not be readable by others (chmod 600)".into());
    }
    let client_secret = std::fs::read_to_string(&secret_file)
        .map_err(|e| format!("OIDC client secret file: {e}"))?
        .trim()
        .to_owned();
    if client_secret.is_empty() {
        return Err("OIDC client secret file is empty".into());
    }

    let redirect = match getenv("FACTORY_OIDC_REDIRECT_URL").trim() {
        "" => format!("http://{listen}/auth/callback"),
        value => value.to_owned(),
    };
    // http on loopback (behind a local proxy) or https on the public host
    // (behind a TLS ingress).
    let redirect_url = match Url::parse(&redirect) {
        Ok(u)
            if ((u.scheme() == "http" && web::is_local_host(&url_authority(&u)))
                || (u.scheme() == "https" && u.host_str().is_some()))
                && u.path() == "/auth/callback"
                && u.query().is_none()
                && u.fragment().is_none() =>
        {
            u
        }
        _ => {
            return Err(
                "FACTORY_OIDC_REDIRECT_URL must be http://<loopback>:<port>/auth/callback or https://<host>/auth/callback".into(),
            );
        }
    };

    let session_ttl = match getenv("FACTORY_OIDC_SESSION_TTL").trim() {
        "" => DEFAULT_SESSION_TTL,
        value => match parse_go_duration(value) {
            Some(ttl) if ttl >= Duration::from_secs(60) => ttl,
            _ => {
                return Err("FACTORY_OIDC_SESSION_TTL must be a Go duration of at least 1m".into());
            }
        },
    };
    let scopes = match getenv("FACTORY_OIDC_SCOPES").trim() {
        "" => DEFAULT_SCOPES.to_owned(),
        value => value.to_owned(),
    };

    let mut builder = reqwest::Client::builder()
        .no_proxy() // the identity provider is local; never route it via a proxy
        .connect_timeout(Duration::from_secs(5))
        .timeout(Duration::from_secs(10))
        .pool_max_idle_per_host(4)
        .pool_idle_timeout(Duration::from_secs(60))
        .min_tls_version(reqwest::tls::Version::TLS_1_2)
        .redirect(reqwest::redirect::Policy::none());
    let ca_file = getenv("FACTORY_OIDC_CA_FILE");
    let ca_file = ca_file.trim();
    if !ca_file.is_empty() {
        let pem = std::fs::read(ca_file).ok();
        let certs = pem
            .and_then(|pem| reqwest::Certificate::from_pem_bundle(&pem).ok())
            .unwrap_or_default();
        if certs.is_empty() {
            return Err("FACTORY_OIDC_CA_FILE must contain a PEM certificate".into());
        }
        for cert in certs {
            builder = builder.add_root_certificate(cert);
        }
    }
    let http = builder
        .build()
        .map_err(|e| format!("OIDC HTTP client: {e}"))?;
    Ok(Some(Settings {
        issuer,
        client_id,
        client_secret,
        redirect_url,
        scopes,
        session_ttl,
        http,
    }))
}

/// host[:port] of a URL, like Go's URL.Host.
fn url_authority(url: &Url) -> String {
    let host = url.host_str().unwrap_or("");
    match url.port() {
        Some(port) => format!("{host}:{port}"),
        None => host.to_owned(),
    }
}

/// Go's time.ParseDuration for non-negative values ("12h", "90m", "1h30m").
fn parse_go_duration(text: &str) -> Option<Duration> {
    let mut rest = text.strip_prefix('+').unwrap_or(text);
    if rest == "0" {
        return Some(Duration::ZERO);
    }
    if rest.is_empty() {
        return None;
    }
    let mut nanos = 0f64;
    while !rest.is_empty() {
        let end = rest
            .find(|c: char| !(c.is_ascii_digit() || c == '.'))
            .unwrap_or(rest.len());
        let number = &rest[..end];
        if number.is_empty() || number == "." {
            return None;
        }
        let value: f64 = number.parse().ok()?;
        rest = &rest[end..];
        let end = rest
            .find(|c: char| c.is_ascii_digit() || c == '.')
            .unwrap_or(rest.len());
        let scale = match &rest[..end] {
            "ns" => 1.0,
            "us" | "µs" | "μs" => 1e3,
            "ms" => 1e6,
            "s" => 1e9,
            "m" => 60e9,
            "h" => 3600e9,
            _ => return None,
        };
        nanos += value * scale;
        rest = &rest[end..];
    }
    Some(Duration::from_nanos(nanos as u64))
}

#[derive(Deserialize, Default)]
#[serde(default)]
struct ProviderMetadata {
    issuer: String,
    authorization_endpoint: String,
    token_endpoint: String,
    jwks_uri: String,
    end_session_endpoint: String,
}

struct PendingLogin {
    nonce: String,
    verifier: String,
    next: String,
    expires: SystemTime,
}

#[derive(Clone)]
pub struct Session {
    pub name: String,
    pub email: String,
    #[allow(dead_code)] // kept for audit parity with the Go portal
    pub subject: String,
    expires: SystemTime,
}

/// JWKS keys as raw components; ring checks them when verifying (an invalid
/// EC point or a modulus outside 2048..=8192 bits never verifies anything).
#[derive(Clone)]
enum SigningKey {
    Rsa {
        n: Vec<u8>,
        e: Vec<u8>,
    },
    /// Uncompressed SEC1 point: 0x04 || x || y.
    P256(Vec<u8>),
    /// Accepted in JWKS like the Go portal, but never used: only ES256 is verified.
    P384,
}

/// Which JWKS keys may verify a token whose header names no kid.
#[derive(Clone, Copy, PartialEq, Eq)]
enum KeyFamily {
    Rsa,
    Ec,
}

/// Cached discovery document and JWKS keys.
#[derive(Default)]
struct FetchState {
    provider: Option<Arc<ProviderMetadata>>,
    keys: HashMap<String, SigningKey>,
    keys_fetched: Option<SystemTime>,
}

#[derive(Default)]
struct LoginState {
    pending: HashMap<String, PendingLogin>,
    sessions: HashMap<String, Session>,
}

pub struct OidcAuth {
    cfg: Settings,
    session_cookie: String,
    tx_cookie: String,
    /// http://127.0.0.1:8787
    origin: String,
    redirect_host: String,
    fetch: tokio::sync::Mutex<FetchState>, // serializes discovery/JWKS fetches
    logins: Mutex<LoginState>,
}

impl OidcAuth {
    pub fn new(mut cfg: Settings) -> Self {
        cfg.issuer = cfg.issuer.trim_end_matches('/').to_owned();
        if cfg.scopes.is_empty() {
            cfg.scopes = DEFAULT_SCOPES.to_owned();
        }
        if cfg.session_ttl.is_zero() {
            cfg.session_ttl = DEFAULT_SESSION_TTL;
        }
        // Cookies are not port-scoped; the port in the name keeps the real portal
        // and a verification instance on another loopback port independent.
        let suffix = cfg.redirect_url.port_or_known_default().unwrap_or(80);
        let redirect_host = url_authority(&cfg.redirect_url);
        Self {
            session_cookie: format!("sf_session_{suffix}"),
            tx_cookie: format!("sf_oidc_{suffix}"),
            origin: format!("{}://{redirect_host}", cfg.redirect_url.scheme()),
            redirect_host,
            cfg,
            fetch: Default::default(),
            logins: Default::default(),
        }
    }

    /// A poisoned lock only means another request panicked mid-update; the
    /// maps stay usable, so keep serving instead of failing every request.
    fn logins(&self) -> std::sync::MutexGuard<'_, LoginState> {
        self.logins
            .lock()
            .unwrap_or_else(std::sync::PoisonError::into_inner)
    }

    pub fn issuer(&self) -> &str {
        &self.cfg.issuer
    }
    pub fn client_id(&self) -> &str {
        &self.cfg.client_id
    }
    /// The host of the registered callback: the portal's public host.
    pub fn public_host(&self) -> &str {
        &self.redirect_host
    }
    pub fn redirect_url(&self) -> &str {
        self.cfg.redirect_url.as_str()
    }

    /// Guards every route except /healthz and /auth/*. `Ok(Some)` carries the
    /// signed-in user, `Ok(None)` lets /healthz through, `Err` is the reply.
    #[allow(clippy::result_large_err)] // the reply is returned immediately, never stored
    pub async fn guard(&self, parts: &Parts, host: &str) -> Result<Option<Session>, Reply> {
        let path = parts.uri.path();
        // Workflow webhooks and the MCP endpoint are called by other systems
        // without a session: the token in the path or the bearer key protects them.
        if path == "/healthz" || path == "/mcp" || path.starts_with("/hooks/") {
            return Ok(None);
        }
        // Cookies and the registered callback belong to one canonical origin.
        if host != self.redirect_host && is_navigation(parts) {
            let target = format!("{}{}", self.origin, web::request_uri(parts));
            return Err(web::redirect(&parts.method, StatusCode::FOUND, &target));
        }
        if path.starts_with("/auth/") {
            let mut reply = self.auth_route(parts).await;
            reply
                .headers_mut()
                .insert(header::CACHE_CONTROL, HeaderValue::from_static("no-store"));
            return Err(reply);
        }
        match self.current_session(parts) {
            Some(session) => Ok(Some(session)),
            None if is_navigation(parts) => {
                Err(self.begin_login(parts, web::request_uri(parts)).await)
            }
            None => Err(login_required()),
        }
    }

    async fn auth_route(&self, parts: &Parts) -> Reply {
        let get = web::is_get(&parts.method);
        match parts.uri.path() {
            "/auth/login" if get => {
                self.begin_login(parts, &web::query_param(parts, "next"))
                    .await
            }
            "/auth/callback" if get => self.handle_callback(parts).await,
            "/auth/logout" if get || parts.method == Method::POST => {
                self.handle_logout(parts).await
            }
            "/auth/me" if get => self.handle_me(parts),
            "/auth/logout" => web::method_not_allowed("GET, HEAD, POST"),
            "/auth/login" | "/auth/callback" | "/auth/me" => web::method_not_allowed("GET, HEAD"),
            _ => web::not_found(),
        }
    }

    fn tx_cookie_name(&self, state: &str) -> String {
        let sum = Sha256::digest(state.as_bytes());
        format!("{}_{}", self.tx_cookie, hex::encode(&sum[..8]))
    }

    async fn begin_login(&self, parts: &Parts, next: &str) -> Reply {
        let provider = match self.discover().await {
            Ok(provider) => provider,
            Err(e) => {
                tracing::warn!("oidc discovery: {e}");
                return auth_error_page(
                    StatusCode::BAD_GATEWAY,
                    "Сервис входа Thunder временно недоступен.",
                );
            }
        };
        let (state, nonce, verifier) = (
            web::random_token(),
            web::random_token(),
            web::random_token(),
        );
        let now = SystemTime::now();
        {
            let mut login = self.logins();
            login.pending.retain(|_, p| now <= p.expires);
            if login.pending.len() >= MAX_PENDING_LOGINS {
                drop(login);
                return auth_error_page(
                    StatusCode::SERVICE_UNAVAILABLE,
                    "Слишком много незавершённых входов, повторите позже.",
                );
            }
            login.pending.insert(
                state.clone(),
                PendingLogin {
                    nonce: nonce.clone(),
                    verifier: verifier.clone(),
                    next: safe_next(next),
                    expires: now + LOGIN_TTL,
                },
            );
        }

        let challenge = URL_SAFE_NO_PAD.encode(Sha256::digest(verifier.as_bytes()));
        let Ok(mut target) = Url::parse(&provider.authorization_endpoint) else {
            return auth_error_page(
                StatusCode::BAD_GATEWAY,
                "Сервис входа Thunder временно недоступен.",
            );
        };
        override_query(
            &mut target,
            &[
                ("response_type", "code"),
                ("client_id", self.cfg.client_id.as_str()),
                ("redirect_uri", self.cfg.redirect_url.as_str()),
                ("scope", self.cfg.scopes.as_str()),
                ("state", state.as_str()),
                ("nonce", nonce.as_str()),
                ("code_challenge", challenge.as_str()),
                ("code_challenge_method", "S256"),
            ],
        );

        let mut reply = web::redirect(&parts.method, StatusCode::FOUND, target.as_str());
        let headers = reply.headers_mut();
        headers.insert(header::CACHE_CONTROL, HeaderValue::from_static("no-store"));
        headers.append(
            header::SET_COOKIE,
            web::set_cookie(
                &self.tx_cookie_name(&state),
                &state,
                "/auth/callback",
                LOGIN_TTL.as_secs() as i64,
            ),
        );
        reply
    }

    async fn handle_callback(&self, parts: &Parts) -> Reply {
        let state = web::query_param(parts, "state");
        if state.is_empty() {
            return auth_error_page(
                StatusCode::BAD_REQUEST,
                "Ответ сервиса входа не содержит state.",
            );
        }
        let cookie_name = self.tx_cookie_name(&state);
        let matches = web::cookie(parts, &cookie_name)
            .is_some_and(|value| bool::from(value.as_bytes().ct_eq(state.as_bytes())));
        if !matches {
            return auth_error_page(
                StatusCode::BAD_REQUEST,
                "Параметр state не совпадает с начатым входом. Начните вход заново.",
            );
        }
        let clear_tx = web::set_cookie(&cookie_name, "", "/auth/callback", -1);
        let mut reply = self.complete_login(parts, &state).await;
        reply.headers_mut().append(header::SET_COOKIE, clear_tx);
        reply
    }

    async fn complete_login(&self, parts: &Parts, state: &str) -> Reply {
        let pending = self.logins().pending.remove(state); // one-time use
        let Some(pending) = pending.filter(|p| SystemTime::now() <= p.expires) else {
            return auth_error_page(
                StatusCode::BAD_REQUEST,
                "Попытка входа устарела. Начните вход заново.",
            );
        };
        let error = web::query_param(parts, "error");
        if !error.is_empty() {
            tracing::warn!("oidc authorization error: {error}");
            return auth_error_page(
                StatusCode::UNAUTHORIZED,
                &format!("Сервис входа отклонил запрос ({error})."),
            );
        }
        // RFC 9207: reject responses that claim to come from a different issuer.
        let iss = web::query_param(parts, "iss");
        if !iss.is_empty() && iss.trim_end_matches('/') != self.cfg.issuer {
            return auth_error_page(
                StatusCode::BAD_REQUEST,
                "Ответ получен от неизвестного сервиса входа.",
            );
        }
        let code = web::query_param(parts, "code");
        if code.is_empty() {
            return auth_error_page(
                StatusCode::BAD_REQUEST,
                "Ответ сервиса входа не содержит код авторизации.",
            );
        }
        let raw_id_token = match self.exchange(&code, &pending.verifier).await {
            Ok(token) => token,
            Err(e) => {
                tracing::warn!("oidc token exchange: {e}");
                return auth_error_page(
                    StatusCode::BAD_GATEWAY,
                    "Не удалось получить токен от сервиса входа.",
                );
            }
        };
        let claims = match self.verify_id_token(&raw_id_token, &pending.nonce).await {
            Ok(claims) => claims,
            Err(e) => {
                tracing::warn!("oidc id token rejected: {e}");
                return auth_error_page(
                    StatusCode::UNAUTHORIZED,
                    "Токен сервиса входа не прошёл проверку.",
                );
            }
        };
        let session_cookie = self.start_session(&claims);
        let mut reply = web::redirect(&parts.method, StatusCode::SEE_OTHER, &pending.next);
        reply
            .headers_mut()
            .append(header::SET_COOKIE, session_cookie);
        reply
    }

    fn start_session(&self, claims: &Map<String, Value>) -> HeaderValue {
        let text = |key: &str| {
            claims
                .get(key)
                .and_then(Value::as_str)
                .unwrap_or("")
                .trim()
                .to_owned()
        };
        let mut name = text("name");
        if name.is_empty() {
            name = format!("{} {}", text("given_name"), text("family_name"))
                .trim()
                .to_owned();
        }
        for key in ["preferred_username", "username", "email", "sub"] {
            if name.is_empty() {
                name = text(key);
            }
        }
        let mut email = text("email");
        for key in ["username", "preferred_username"] {
            let value = text(key);
            if email.is_empty() && value.contains('@') {
                email = value;
            }
        }
        let id = web::random_token();
        let now = SystemTime::now();
        {
            let mut login = self.logins();
            login.sessions.retain(|_, s| now <= s.expires);
            if login.sessions.len() >= MAX_SESSIONS {
                // bounded memory: drop an arbitrary old session
                if let Some(key) = login.sessions.keys().next().cloned() {
                    login.sessions.remove(&key);
                }
            }
            login.sessions.insert(
                id.clone(),
                Session {
                    name,
                    email,
                    subject: text("sub"),
                    expires: now + self.cfg.session_ttl,
                },
            );
        }
        web::set_cookie(
            &self.session_cookie,
            &id,
            "/",
            self.cfg.session_ttl.as_secs() as i64,
        )
    }

    fn current_session(&self, parts: &Parts) -> Option<Session> {
        let id = web::cookie(parts, &self.session_cookie).filter(|v| !v.is_empty())?;
        let mut login = self.logins();
        let session = login.sessions.get(&id)?;
        if SystemTime::now() > session.expires {
            login.sessions.remove(&id);
            return None;
        }
        Some(session.clone())
    }

    fn handle_me(&self, parts: &Parts) -> Reply {
        match self.current_session(parts) {
            Some(s) => web::json(
                StatusCode::OK,
                &BTreeMap::from([("email", s.email), ("name", s.name)]),
            ),
            None => login_required(),
        }
    }

    /// Ends the portal session and the shared Thunder session, so the next
    /// sign-in anywhere asks for the password again.
    async fn handle_logout(&self, parts: &Parts) -> Reply {
        if let Some(id) = web::cookie(parts, &self.session_cookie) {
            self.logins().sessions.remove(&id);
        }
        let mut target = "/".to_owned();
        if web::query_param(parts, "local") != "1"
            && let Ok(provider) = self.discover().await
            && !provider.end_session_endpoint.is_empty()
            && let Ok(mut url) = Url::parse(&provider.end_session_endpoint)
        {
            let back = format!("{}/", self.origin);
            override_query(
                &mut url,
                &[
                    ("client_id", self.cfg.client_id.as_str()),
                    ("post_logout_redirect_uri", back.as_str()),
                ],
            );
            target = url.into();
        }
        let mut reply = web::redirect(&parts.method, StatusCode::SEE_OTHER, &target);
        reply.headers_mut().append(
            header::SET_COOKIE,
            web::set_cookie(&self.session_cookie, "", "/", -1),
        );
        reply
    }

    async fn get_json<T: DeserializeOwned>(&self, endpoint: &str) -> Result<T, String> {
        let response = self
            .cfg
            .http
            .get(endpoint)
            .header(header::ACCEPT, "application/json")
            .send()
            .await
            .map_err(|e| e.to_string())?;
        if response.status() != StatusCode::OK {
            return Err(format!(
                "GET {endpoint}: HTTP {}",
                response.status().as_u16()
            ));
        }
        let body = read_limited(response).await?;
        serde_json::from_slice(&body).map_err(|e| format!("GET {endpoint}: {e}"))
    }

    async fn discover(&self) -> Result<Arc<ProviderMetadata>, String> {
        let mut fetch = self.fetch.lock().await;
        if let Some(provider) = &fetch.provider {
            return Ok(provider.clone());
        }
        let meta: ProviderMetadata = self
            .get_json(&format!(
                "{}/.well-known/openid-configuration",
                self.cfg.issuer
            ))
            .await?;
        if meta.issuer.trim_end_matches('/') != self.cfg.issuer {
            return Err(format!(
                "discovery issuer {:?} does not match {:?}",
                meta.issuer, self.cfg.issuer
            ));
        }
        for endpoint in [
            &meta.authorization_endpoint,
            &meta.token_endpoint,
            &meta.jwks_uri,
        ] {
            match Url::parse(endpoint) {
                Ok(u) if u.scheme() == "https" && u.host_str().is_some_and(|h| !h.is_empty()) => {}
                _ => {
                    return Err(
                        "discovery document lacks https authorization/token/jwks endpoints".into(),
                    );
                }
            }
        }
        let meta = Arc::new(meta);
        fetch.provider = Some(meta.clone());
        Ok(meta)
    }

    async fn exchange(&self, code: &str, verifier: &str) -> Result<String, String> {
        let provider = self.discover().await?;
        let response = self
            .cfg
            .http
            .post(&provider.token_endpoint)
            .header(header::ACCEPT, "application/json")
            .form(&[
                ("grant_type", "authorization_code"),
                ("code", code),
                ("redirect_uri", self.cfg.redirect_url.as_str()),
                ("client_id", self.cfg.client_id.as_str()),
                ("client_secret", self.cfg.client_secret.as_str()),
                ("code_verifier", verifier),
            ])
            .send()
            .await
            .map_err(|e| e.to_string())?;
        let status = response.status();
        #[derive(Deserialize, Default)]
        #[serde(default)]
        struct TokenResponse {
            id_token: String,
            error: String,
        }
        let body: TokenResponse = read_limited(response)
            .await
            .ok()
            .and_then(|b| serde_json::from_slice(&b).ok())
            .unwrap_or_default();
        if status != StatusCode::OK {
            return Err(format!(
                "token endpoint HTTP {} {}",
                status.as_u16(),
                body.error
            ));
        }
        if body.id_token.is_empty() {
            return Err("token response has no id_token".into());
        }
        Ok(body.id_token)
    }

    /// The JWKS key for kid, refetching JWKS (rate-limited) when the key is
    /// unknown so Thunder key rotation is picked up.
    async fn signing_key(&self, kid: &str, family: KeyFamily) -> Result<SigningKey, String> {
        let provider = self.discover().await?;
        let mut fetch = self.fetch.lock().await;
        let lookup = |keys: &HashMap<String, SigningKey>| -> Option<SigningKey> {
            if !kid.is_empty() {
                return keys.get(kid).cloned();
            }
            let mut only = None;
            for key in keys.values() {
                if matches!(key, SigningKey::Rsa { .. }) == (family == KeyFamily::Rsa) {
                    if only.is_some() {
                        return None; // ambiguous without kid
                    }
                    only = Some(key.clone());
                }
            }
            only
        };
        if let Some(key) = lookup(&fetch.keys) {
            return Ok(key);
        }
        if let Some(fetched) = fetch.keys_fetched
            && SystemTime::now()
                .duration_since(fetched)
                .unwrap_or_default()
                < JWKS_REFETCH_MINIMUM
        {
            return Err("unknown signing key".into());
        }
        #[derive(Deserialize)]
        struct KeySet {
            #[serde(default)]
            keys: Vec<Jwk>,
        }
        let set: KeySet = self.get_json(&provider.jwks_uri).await?;
        let mut keys = HashMap::new();
        for (i, jwk) in set.keys.iter().enumerate() {
            if let Ok(key) = parse_jwk(jwk) {
                let id = if jwk.kid.is_empty() {
                    format!("#{i}")
                } else {
                    jwk.kid.clone()
                };
                keys.insert(id, key);
            }
        }
        fetch.keys = keys;
        fetch.keys_fetched = Some(SystemTime::now());
        lookup(&fetch.keys).ok_or_else(|| "unknown signing key".into())
    }

    pub(crate) async fn verify_id_token(
        &self,
        raw: &str,
        nonce: &str,
    ) -> Result<Map<String, Value>, String> {
        let parts: Vec<&str> = raw.split('.').collect();
        let [header_b64, payload_b64, signature_b64] = parts[..] else {
            return Err("malformed JWT".into());
        };
        #[derive(Deserialize, Default)]
        #[serde(default)]
        struct JwtHeader {
            alg: String,
            kid: String,
        }
        let header: JwtHeader = URL_SAFE_NO_PAD
            .decode(header_b64)
            .ok()
            .and_then(|json| serde_json::from_slice(&json).ok())
            .ok_or("malformed JWT header")?;
        let signature = URL_SAFE_NO_PAD
            .decode(signature_b64)
            .map_err(|_| "malformed JWT signature")?;
        let signed = format!("{header_b64}.{payload_b64}");
        match header.alg.as_str() {
            "RS256" => {
                let SigningKey::Rsa { n, e } =
                    self.signing_key(&header.kid, KeyFamily::Rsa).await?
                else {
                    return Err("invalid signature".into());
                };
                let key = RsaPublicKeyComponents { n: &n, e: &e };
                if key
                    .verify(&RSA_PKCS1_2048_8192_SHA256, signed.as_bytes(), &signature)
                    .is_err()
                {
                    return Err("invalid signature".into());
                }
            }
            "ES256" => {
                let SigningKey::P256(point) = self.signing_key(&header.kid, KeyFamily::Ec).await?
                else {
                    return Err("invalid signature".into());
                };
                let key = UnparsedPublicKey::new(&ECDSA_P256_SHA256_FIXED, &point);
                if signature.len() != 64 || key.verify(signed.as_bytes(), &signature).is_err() {
                    return Err("invalid signature".into());
                }
            }
            alg => return Err(format!("unsupported alg {alg:?}")),
        }

        let claims: Map<String, Value> = URL_SAFE_NO_PAD
            .decode(payload_b64)
            .ok()
            .and_then(|json| serde_json::from_slice(&json).ok())
            .ok_or("malformed JWT payload")?;
        let iss = claims.get("iss").and_then(Value::as_str).unwrap_or("");
        if iss.trim_end_matches('/') != self.cfg.issuer {
            return Err("issuer mismatch".into());
        }
        let audiences: Vec<&str> = match claims.get("aud") {
            Some(Value::String(aud)) => vec![aud.as_str()],
            Some(Value::Array(list)) => list.iter().filter_map(Value::as_str).collect(),
            _ => vec![],
        };
        if !audiences.contains(&self.cfg.client_id.as_str()) {
            return Err("audience mismatch".into());
        }
        if let Some(azp) = claims.get("azp").and_then(Value::as_str)
            && !azp.is_empty()
            && azp != self.cfg.client_id
        {
            return Err("authorized party mismatch".into());
        }
        let now = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap_or_default()
            .as_secs_f64();
        // Whole seconds, like Go's time.Unix(int64(f), 0).
        let numeric = |key: &str| claims.get(key).and_then(Value::as_f64).map(|f| f.trunc());
        match numeric("exp") {
            Some(exp) if now < exp + CLOCK_SKEW => {}
            _ => return Err("token expired".into()),
        }
        if numeric("nbf").is_some_and(|nbf| now + CLOCK_SKEW < nbf) {
            return Err("token not yet valid".into());
        }
        if numeric("iat").is_some_and(|iat| now + CLOCK_SKEW < iat) {
            return Err("token issued in the future".into());
        }
        let got = claims.get("nonce").and_then(Value::as_str).unwrap_or("");
        if !bool::from(got.as_bytes().ct_eq(nonce.as_bytes())) {
            return Err("nonce mismatch".into());
        }
        Ok(claims)
    }

    /// Keeps portal session cookies away from the engine and anything it proxies.
    pub fn strip_auth_cookies(&self, headers: &mut HeaderMap) {
        let lines: Vec<String> = headers
            .get_all(header::COOKIE)
            .iter()
            .filter_map(|v| v.to_str().ok())
            .map(str::to_owned)
            .collect();
        let tx_prefix = format!("{}_", self.tx_cookie);
        let mut kept = Vec::new();
        let mut removed = false;
        for pair in lines.iter().flat_map(|line| line.split(';')) {
            let pair = pair.trim();
            let Some((name, _)) = pair.split_once('=') else {
                continue;
            };
            if name == self.session_cookie || name.starts_with(&tx_prefix) {
                removed = true;
            } else {
                kept.push(pair);
            }
        }
        if !removed {
            return; // leave unrelated cookies byte-for-byte untouched
        }
        headers.remove(header::COOKIE);
        if !kept.is_empty()
            && let Ok(value) = HeaderValue::from_str(&kept.join("; "))
        {
            headers.insert(header::COOKIE, value);
        }
    }
}

#[derive(Deserialize, Default)]
#[serde(default)]
struct Jwk {
    kty: String,
    kid: String,
    #[serde(rename = "use")]
    use_: String,
    n: String,
    e: String,
    crv: String,
    x: String,
    y: String,
}

fn parse_jwk(k: &Jwk) -> Result<SigningKey, &'static str> {
    if !k.use_.is_empty() && k.use_ != "sig" {
        return Err("not a signing key");
    }
    match k.kty.as_str() {
        "RSA" => {
            let (Ok(n), Ok(e)) = (URL_SAFE_NO_PAD.decode(&k.n), URL_SAFE_NO_PAD.decode(&k.e))
            else {
                return Err("malformed RSA key");
            };
            if e.is_empty() || e.len() > 4 {
                return Err("malformed RSA key");
            }
            let exponent = e.iter().fold(0u64, |acc, b| (acc << 8) | u64::from(*b));
            if bit_length(&n) < 2048 || exponent < 3 {
                return Err("weak RSA key");
            }
            Ok(SigningKey::Rsa { n, e })
        }
        "EC" => {
            let (Ok(x), Ok(y)) = (URL_SAFE_NO_PAD.decode(&k.x), URL_SAFE_NO_PAD.decode(&k.y))
            else {
                return Err("malformed EC key");
            };
            match k.crv.as_str() {
                "P-256" if x.len() == 32 && y.len() == 32 => {
                    Ok(SigningKey::P256([&[4u8][..], &x, &y].concat()))
                }
                "P-384" if x.len() == 48 && y.len() == 48 => Ok(SigningKey::P384),
                "P-256" | "P-384" => Err("malformed EC key"),
                _ => Err("unsupported EC curve"),
            }
        }
        _ => Err("unsupported key type"),
    }
}

/// Bits in a big-endian unsigned integer, ignoring leading zero bytes.
fn bit_length(bytes: &[u8]) -> usize {
    match bytes.iter().position(|b| *b != 0) {
        Some(first) => (bytes.len() - first) * 8 - bytes[first].leading_zeros() as usize,
        None => 0,
    }
}

async fn read_limited(mut response: reqwest::Response) -> Result<Vec<u8>, String> {
    let mut body = Vec::new();
    while let Some(chunk) = response.chunk().await.map_err(|e| e.to_string())? {
        if body.len() + chunk.len() > MAX_RESPONSE_BYTES {
            return Err("response exceeds 1 MiB".into());
        }
        body.extend_from_slice(&chunk);
    }
    Ok(body)
}

/// Replaces the given query parameters and re-encodes the query like Go's
/// url.Values.Encode: keys sorted, other values kept in order.
fn override_query(url: &mut Url, overrides: &[(&str, &str)]) {
    let mut query: BTreeMap<String, Vec<String>> = BTreeMap::new();
    for (key, value) in url.query_pairs() {
        query
            .entry(key.into_owned())
            .or_default()
            .push(value.into_owned());
    }
    for (key, value) in overrides {
        query.insert((*key).to_owned(), vec![(*value).to_owned()]);
    }
    let mut out = url::form_urlencoded::Serializer::new(String::new());
    for (key, values) in &query {
        for value in values {
            out.append_pair(key, value);
        }
    }
    url.set_query(Some(&out.finish()));
}

fn is_navigation(parts: &Parts) -> bool {
    if !web::is_get(&parts.method) {
        return false;
    }
    let header_value = |name| {
        parts
            .headers
            .get(name)
            .and_then(|v: &HeaderValue| v.to_str().ok())
            .unwrap_or("")
    };
    match header_value("sec-fetch-mode") {
        "" => header_value(header::ACCEPT.as_str()).contains("text/html"),
        mode => mode == "navigate",
    }
}

fn login_required() -> Reply {
    web::json(
        StatusCode::UNAUTHORIZED,
        &BTreeMap::from([("detail", "Требуется вход"), ("login", "/auth/login")]),
    )
}

fn auth_error_page(status: StatusCode, message: &str) -> Reply {
    let mut reply = web::html(
        status,
        format!(
            "<!doctype html><html lang=\"ru\"><meta charset=\"utf-8\"><title>Вход в Винзавод</title>\
             <body style=\"font-family:sans-serif;max-width:36rem;margin:4rem auto;padding:0 1rem\">\
             <h1>Не удалось войти</h1><p>{}</p><p><a href=\"/auth/login\">Повторить вход</a></p></body></html>",
            web::html_escape(message)
        ),
    );
    reply
        .headers_mut()
        .insert(header::CACHE_CONTROL, HeaderValue::from_static("no-store"));
    reply
}

/// Keeps post-login redirects on this origin.
fn safe_next(next: &str) -> String {
    let unsafe_target = !next.starts_with('/')
        || next.starts_with("//")
        || next.starts_with("/\\")
        || next.starts_with("/auth/")
        || next.contains(['\r', '\n']);
    if unsafe_target {
        "/".into()
    } else {
        next.into()
    }
}

/// Injected into the portal header when OIDC is on, so the shared index.html
/// stays untouched.
fn user_badge(s: &Session) -> String {
    let label = if s.name.is_empty() { &s.email } else { &s.name };
    let title = if s.email.is_empty() { label } else { &s.email };
    format!(
        "<span class=\"factory-user\" style=\"display:inline-flex;align-items:center;gap:6px;max-width:40vw\">\
         <span title=\"{}\" style=\"overflow:hidden;text-overflow:ellipsis\">{}</span>\
         <a href=\"/auth/logout\" style=\"color:inherit\">Выйти</a></span>",
        web::html_escape(title),
        web::html_escape(label)
    )
}

pub fn inject_user_badge(page: &[u8], s: &Session) -> Vec<u8> {
    let badge = user_badge(s);
    for (anchor, after) in [
        (&b"<div class=\"top-status\">"[..], true),
        (&b"</header>"[..], false),
    ] {
        if let Some(i) = page.windows(anchor.len()).position(|w| w == anchor) {
            let at = if after { i + anchor.len() } else { i };
            return [&page[..at], badge.as_bytes(), &page[at..]].concat();
        }
    }
    page.to_vec()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn go_durations() {
        assert_eq!(
            parse_go_duration("12h"),
            Some(Duration::from_secs(12 * 3600))
        );
        assert_eq!(parse_go_duration("1h30m"), Some(Duration::from_secs(5400)));
        assert_eq!(parse_go_duration("1.5m"), Some(Duration::from_secs(90)));
        assert_eq!(parse_go_duration("0"), Some(Duration::ZERO));
        for bad in ["", "12", "h", "-5m", "5x", "."] {
            assert_eq!(parse_go_duration(bad), None, "{bad}");
        }
    }

    #[test]
    fn safe_next_keeps_redirects_local() {
        assert_eq!(safe_next("/?view=repositories"), "/?view=repositories");
        for bad in [
            "https://evil.example",
            "//evil.example",
            "/\\evil",
            "/auth/logout",
            "/x\r\nSet-Cookie: a=b",
            "",
        ] {
            assert_eq!(safe_next(bad), "/", "{bad:?}");
        }
    }
}
