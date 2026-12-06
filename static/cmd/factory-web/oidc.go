package main

// Optional OpenID Connect sign-in (Authorization Code + PKCE) against the
// shared Thunder identity provider. It is enabled only when FACTORY_OIDC_ISSUER,
// FACTORY_OIDC_CLIENT_ID and a client secret file are configured; otherwise the
// portal behaves exactly as before.

import (
	"bytes"
	"context"
	"crypto"
	"crypto/ecdh"
	"crypto/ecdsa"
	"crypto/elliptic"
	"crypto/rand"
	"crypto/rsa"
	"crypto/sha256"
	"crypto/subtle"
	"crypto/tls"
	"crypto/x509"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"html"
	"io"
	"log"
	"math/big"
	"net"
	"net/http"
	"net/url"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"time"
)

const (
	defaultScopes      = "openid profile email"
	defaultSessionTTL  = 12 * time.Hour
	loginTTL           = 10 * time.Minute
	clockSkew          = 60 * time.Second
	maxPendingLogins   = 2048
	maxSessions        = 4096
	jwksRefetchMinimum = 30 * time.Second
	maxResponseBytes   = 1 << 20
)

type oidcSettings struct {
	Issuer       string
	ClientID     string
	ClientSecret string
	RedirectURL  *url.URL // http://127.0.0.1:8787/auth/callback
	Scopes       string
	SessionTTL   time.Duration
	HTTPClient   *http.Client
}

// oidcSettingsFromEnv returns nil settings when OIDC is not configured at all.
// A partial configuration is an error so the portal never silently runs open.
func oidcSettingsFromEnv(listen string, getenv func(string) string) (*oidcSettings, error) {
	issuer := strings.TrimRight(strings.TrimSpace(getenv("FACTORY_OIDC_ISSUER")), "/")
	clientID := strings.TrimSpace(getenv("FACTORY_OIDC_CLIENT_ID"))
	if issuer == "" && clientID == "" {
		return nil, nil
	}
	if issuer == "" || clientID == "" {
		return nil, errors.New("OIDC needs both FACTORY_OIDC_ISSUER and FACTORY_OIDC_CLIENT_ID")
	}
	issuerURL, err := url.Parse(issuer)
	if err != nil || issuerURL.Scheme != "https" || issuerURL.Host == "" || issuerURL.RawQuery != "" || issuerURL.Fragment != "" {
		return nil, errors.New("FACTORY_OIDC_ISSUER must be an https URL")
	}

	secretFile := strings.TrimSpace(getenv("FACTORY_OIDC_CLIENT_SECRET_FILE"))
	if secretFile == "" {
		home := getenv("HOME")
		if home == "" {
			return nil, errors.New("HOME is not set; set FACTORY_OIDC_CLIENT_SECRET_FILE")
		}
		secretFile = filepath.Join(home, ".config/software-factory/oidc-client-secret")
	}
	info, err := os.Stat(secretFile)
	if err != nil {
		return nil, fmt.Errorf("OIDC client secret file: %w", err)
	}
	if info.Mode().Perm()&0o077 != 0 {
		return nil, errors.New("OIDC client secret file must not be readable by group or others (chmod 600)")
	}
	raw, err := os.ReadFile(secretFile)
	if err != nil {
		return nil, fmt.Errorf("OIDC client secret file: %w", err)
	}
	secret := strings.TrimSpace(string(raw))
	if secret == "" {
		return nil, errors.New("OIDC client secret file is empty")
	}

	redirect := strings.TrimSpace(getenv("FACTORY_OIDC_REDIRECT_URL"))
	if redirect == "" {
		redirect = "http://" + listen + "/auth/callback"
	}
	redirectURL, err := url.Parse(redirect)
	if err != nil || redirectURL.Scheme != "http" || !isLocalHost(redirectURL.Host) ||
		redirectURL.Path != "/auth/callback" || redirectURL.RawQuery != "" || redirectURL.Fragment != "" {
		return nil, errors.New("FACTORY_OIDC_REDIRECT_URL must be http://<loopback>:<port>/auth/callback")
	}

	ttl := defaultSessionTTL
	if value := strings.TrimSpace(getenv("FACTORY_OIDC_SESSION_TTL")); value != "" {
		if ttl, err = time.ParseDuration(value); err != nil || ttl < time.Minute {
			return nil, errors.New("FACTORY_OIDC_SESSION_TTL must be a Go duration of at least 1m")
		}
	}
	scopes := strings.TrimSpace(getenv("FACTORY_OIDC_SCOPES"))
	if scopes == "" {
		scopes = defaultScopes
	}

	roots, err := x509.SystemCertPool()
	if err != nil {
		roots = x509.NewCertPool()
	}
	if caFile := strings.TrimSpace(getenv("FACTORY_OIDC_CA_FILE")); caFile != "" {
		pem, err := os.ReadFile(caFile)
		if err != nil || !roots.AppendCertsFromPEM(pem) {
			return nil, errors.New("FACTORY_OIDC_CA_FILE must contain a PEM certificate")
		}
	}
	transport := &http.Transport{
		Proxy:               nil, // the identity provider is local; never route it via a proxy
		DialContext:         (&net.Dialer{Timeout: 5 * time.Second}).DialContext,
		TLSClientConfig:     &tls.Config{RootCAs: roots, MinVersion: tls.VersionTLS12},
		TLSHandshakeTimeout: 5 * time.Second,
		MaxIdleConns:        4,
		IdleConnTimeout:     60 * time.Second,
	}
	return &oidcSettings{
		Issuer: issuer, ClientID: clientID, ClientSecret: secret, RedirectURL: redirectURL,
		Scopes: scopes, SessionTTL: ttl,
		HTTPClient: &http.Client{Transport: transport, Timeout: 10 * time.Second,
			CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }},
	}, nil
}

type providerMetadata struct {
	Issuer                string `json:"issuer"`
	AuthorizationEndpoint string `json:"authorization_endpoint"`
	TokenEndpoint         string `json:"token_endpoint"`
	JWKSURI               string `json:"jwks_uri"`
	EndSessionEndpoint    string `json:"end_session_endpoint"`
}

type pendingLogin struct {
	nonce, verifier, next string
	expires               time.Time
}

type portalSession struct {
	Name, Email, Subject string
	expires              time.Time
}

type oidcAuth struct {
	cfg           oidcSettings
	sessionCookie string
	txCookie      string
	origin        string // http://127.0.0.1:8787
	now           func() time.Time

	fetchMu     sync.Mutex // serializes discovery/JWKS fetches
	provider    *providerMetadata
	keys        map[string]crypto.PublicKey
	keysFetched time.Time

	mu       sync.Mutex
	pending  map[string]*pendingLogin
	sessions map[string]*portalSession
}

func newOIDCAuth(cfg oidcSettings) *oidcAuth {
	if cfg.SessionTTL == 0 {
		cfg.SessionTTL = defaultSessionTTL
	}
	if cfg.Scopes == "" {
		cfg.Scopes = defaultScopes
	}
	if cfg.HTTPClient == nil {
		cfg.HTTPClient = &http.Client{Timeout: 10 * time.Second}
	}
	cfg.Issuer = strings.TrimRight(cfg.Issuer, "/")
	// Cookies are not port-scoped; the port in the name keeps the real portal
	// and a verification instance on another loopback port independent.
	suffix := cfg.RedirectURL.Port()
	if suffix == "" {
		suffix = "80"
	}
	return &oidcAuth{
		cfg: cfg, sessionCookie: "sf_session_" + suffix, txCookie: "sf_oidc_" + suffix,
		origin: cfg.RedirectURL.Scheme + "://" + cfg.RedirectURL.Host, now: time.Now,
		pending: map[string]*pendingLogin{}, sessions: map[string]*portalSession{},
	}
}

type sessionKey struct{}

func sessionFrom(r *http.Request) *portalSession {
	s, _ := r.Context().Value(sessionKey{}).(*portalSession)
	return s
}

// wrap guards every route except /healthz and /auth/*.
func (a *oidcAuth) wrap(next http.Handler) http.Handler {
	routes := http.NewServeMux()
	routes.HandleFunc("GET /auth/login", a.handleLogin)
	routes.HandleFunc("GET /auth/callback", a.handleCallback)
	routes.HandleFunc("GET /auth/logout", a.handleLogout)
	routes.HandleFunc("POST /auth/logout", a.handleLogout)
	routes.HandleFunc("GET /auth/me", a.handleMe)
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path == "/healthz" {
			next.ServeHTTP(w, r)
			return
		}
		// Cookies and the registered callback belong to one canonical origin.
		if r.Host != a.cfg.RedirectURL.Host && isNavigation(r) {
			http.Redirect(w, r, a.origin+r.URL.RequestURI(), http.StatusFound)
			return
		}
		if strings.HasPrefix(r.URL.Path, "/auth/") {
			w.Header().Set("Cache-Control", "no-store")
			routes.ServeHTTP(w, r)
			return
		}
		session := a.currentSession(r)
		if session == nil {
			if isNavigation(r) {
				a.beginLogin(w, r, r.URL.RequestURI())
				return
			}
			writeJSON(w, http.StatusUnauthorized, map[string]string{"detail": "Требуется вход", "login": "/auth/login"})
			return
		}
		next.ServeHTTP(w, r.WithContext(context.WithValue(r.Context(), sessionKey{}, session)))
	})
}

func isNavigation(r *http.Request) bool {
	if r.Method != http.MethodGet && r.Method != http.MethodHead {
		return false
	}
	if mode := r.Header.Get("Sec-Fetch-Mode"); mode != "" {
		return mode == "navigate"
	}
	return strings.Contains(r.Header.Get("Accept"), "text/html")
}

func writeJSON(w http.ResponseWriter, status int, value any) {
	w.Header().Set("Content-Type", "application/json; charset=utf-8")
	w.Header().Set("Cache-Control", "no-store")
	w.WriteHeader(status)
	_ = json.NewEncoder(w).Encode(value)
}

func authErrorPage(w http.ResponseWriter, status int, message string) {
	w.Header().Set("Content-Type", "text/html; charset=utf-8")
	w.Header().Set("Cache-Control", "no-store")
	w.WriteHeader(status)
	fmt.Fprintf(w, `<!doctype html><html lang="ru"><meta charset="utf-8"><title>Вход в Винзавод</title>`+
		`<body style="font-family:sans-serif;max-width:36rem;margin:4rem auto;padding:0 1rem">`+
		`<h1>Не удалось войти</h1><p>%s</p><p><a href="/auth/login">Повторить вход</a></p></body></html>`, html.EscapeString(message))
}

func randomToken() string {
	b := make([]byte, 32)
	if _, err := rand.Read(b); err != nil {
		panic(err)
	}
	return base64.RawURLEncoding.EncodeToString(b)
}

// safeNext keeps post-login redirects on this origin.
func safeNext(next string) string {
	if !strings.HasPrefix(next, "/") || strings.HasPrefix(next, "//") || strings.HasPrefix(next, "/\\") ||
		strings.HasPrefix(next, "/auth/") || strings.ContainsAny(next, "\r\n") {
		return "/"
	}
	return next
}

func (a *oidcAuth) txCookieName(state string) string {
	sum := sha256.Sum256([]byte(state))
	return a.txCookie + "_" + hex.EncodeToString(sum[:8])
}

func (a *oidcAuth) handleLogin(w http.ResponseWriter, r *http.Request) {
	a.beginLogin(w, r, r.URL.Query().Get("next"))
}

func (a *oidcAuth) beginLogin(w http.ResponseWriter, r *http.Request, next string) {
	provider, err := a.discover(r.Context())
	if err != nil {
		log.Printf("oidc discovery: %v", err)
		authErrorPage(w, http.StatusBadGateway, "Сервис входа Thunder временно недоступен.")
		return
	}
	state, nonce, verifier := randomToken(), randomToken(), randomToken()
	now := a.now()
	a.mu.Lock()
	for key, p := range a.pending {
		if now.After(p.expires) {
			delete(a.pending, key)
		}
	}
	if len(a.pending) >= maxPendingLogins {
		a.mu.Unlock()
		authErrorPage(w, http.StatusServiceUnavailable, "Слишком много незавершённых входов, повторите позже.")
		return
	}
	a.pending[state] = &pendingLogin{nonce: nonce, verifier: verifier, next: safeNext(next), expires: now.Add(loginTTL)}
	a.mu.Unlock()

	http.SetCookie(w, &http.Cookie{Name: a.txCookieName(state), Value: state, Path: "/auth/callback",
		MaxAge: int(loginTTL / time.Second), HttpOnly: true, SameSite: http.SameSiteLaxMode})
	challenge := sha256.Sum256([]byte(verifier))
	query := url.Values{
		"response_type":         {"code"},
		"client_id":             {a.cfg.ClientID},
		"redirect_uri":          {a.cfg.RedirectURL.String()},
		"scope":                 {a.cfg.Scopes},
		"state":                 {state},
		"nonce":                 {nonce},
		"code_challenge":        {base64.RawURLEncoding.EncodeToString(challenge[:])},
		"code_challenge_method": {"S256"},
	}
	target, _ := url.Parse(provider.AuthorizationEndpoint)
	merged := target.Query()
	for key, values := range query {
		merged[key] = values
	}
	target.RawQuery = merged.Encode()
	w.Header().Set("Cache-Control", "no-store")
	http.Redirect(w, r, target.String(), http.StatusFound)
}

func (a *oidcAuth) handleCallback(w http.ResponseWriter, r *http.Request) {
	query := r.URL.Query()
	state := query.Get("state")
	if state == "" {
		authErrorPage(w, http.StatusBadRequest, "Ответ сервиса входа не содержит state.")
		return
	}
	cookieName := a.txCookieName(state)
	cookie, err := r.Cookie(cookieName)
	if err != nil || subtle.ConstantTimeCompare([]byte(cookie.Value), []byte(state)) != 1 {
		authErrorPage(w, http.StatusBadRequest, "Параметр state не совпадает с начатым входом. Начните вход заново.")
		return
	}
	http.SetCookie(w, &http.Cookie{Name: cookieName, Value: "", Path: "/auth/callback", MaxAge: -1,
		HttpOnly: true, SameSite: http.SameSiteLaxMode})
	a.mu.Lock()
	pending := a.pending[state]
	delete(a.pending, state) // one-time use
	a.mu.Unlock()
	if pending == nil || a.now().After(pending.expires) {
		authErrorPage(w, http.StatusBadRequest, "Попытка входа устарела. Начните вход заново.")
		return
	}
	if e := query.Get("error"); e != "" {
		log.Printf("oidc authorization error: %s", e)
		authErrorPage(w, http.StatusUnauthorized, "Сервис входа отклонил запрос ("+e+").")
		return
	}
	// RFC 9207: reject responses that claim to come from a different issuer.
	if iss := query.Get("iss"); iss != "" && strings.TrimRight(iss, "/") != a.cfg.Issuer {
		authErrorPage(w, http.StatusBadRequest, "Ответ получен от неизвестного сервиса входа.")
		return
	}
	code := query.Get("code")
	if code == "" {
		authErrorPage(w, http.StatusBadRequest, "Ответ сервиса входа не содержит код авторизации.")
		return
	}
	rawIDToken, err := a.exchange(r.Context(), code, pending.verifier)
	if err != nil {
		log.Printf("oidc token exchange: %v", err)
		authErrorPage(w, http.StatusBadGateway, "Не удалось получить токен от сервиса входа.")
		return
	}
	claims, err := a.verifyIDToken(r.Context(), rawIDToken, pending.nonce)
	if err != nil {
		log.Printf("oidc id token rejected: %v", err)
		authErrorPage(w, http.StatusUnauthorized, "Токен сервиса входа не прошёл проверку.")
		return
	}
	a.startSession(w, claims)
	http.Redirect(w, r, pending.next, http.StatusSeeOther)
}

func (a *oidcAuth) startSession(w http.ResponseWriter, claims map[string]any) {
	str := func(key string) string { s, _ := claims[key].(string); return strings.TrimSpace(s) }
	name := str("name")
	if name == "" {
		name = strings.TrimSpace(str("given_name") + " " + str("family_name"))
	}
	for _, key := range []string{"preferred_username", "username", "email", "sub"} {
		if name == "" {
			name = str(key)
		}
	}
	email := str("email")
	if email == "" {
		for _, key := range []string{"username", "preferred_username"} {
			if v := str(key); email == "" && strings.Contains(v, "@") {
				email = v
			}
		}
	}
	id := randomToken()
	now := a.now()
	a.mu.Lock()
	for key, s := range a.sessions {
		if now.After(s.expires) {
			delete(a.sessions, key)
		}
	}
	if len(a.sessions) >= maxSessions { // bounded memory: drop an arbitrary old session
		for key := range a.sessions {
			delete(a.sessions, key)
			break
		}
	}
	a.sessions[id] = &portalSession{Name: name, Email: email, Subject: str("sub"), expires: now.Add(a.cfg.SessionTTL)}
	a.mu.Unlock()
	http.SetCookie(w, &http.Cookie{Name: a.sessionCookie, Value: id, Path: "/", MaxAge: int(a.cfg.SessionTTL / time.Second),
		HttpOnly: true, SameSite: http.SameSiteLaxMode})
}

func (a *oidcAuth) currentSession(r *http.Request) *portalSession {
	cookie, err := r.Cookie(a.sessionCookie)
	if err != nil || cookie.Value == "" {
		return nil
	}
	a.mu.Lock()
	defer a.mu.Unlock()
	s := a.sessions[cookie.Value]
	if s == nil {
		return nil
	}
	if a.now().After(s.expires) {
		delete(a.sessions, cookie.Value)
		return nil
	}
	return s
}

func (a *oidcAuth) handleMe(w http.ResponseWriter, r *http.Request) {
	s := a.currentSession(r)
	if s == nil {
		writeJSON(w, http.StatusUnauthorized, map[string]string{"detail": "Требуется вход", "login": "/auth/login"})
		return
	}
	writeJSON(w, http.StatusOK, map[string]string{"name": s.Name, "email": s.Email})
}

// handleLogout ends the portal session and the shared Thunder session, so the
// next sign-in anywhere asks for the password again.
func (a *oidcAuth) handleLogout(w http.ResponseWriter, r *http.Request) {
	if cookie, err := r.Cookie(a.sessionCookie); err == nil {
		a.mu.Lock()
		delete(a.sessions, cookie.Value)
		a.mu.Unlock()
	}
	http.SetCookie(w, &http.Cookie{Name: a.sessionCookie, Value: "", Path: "/", MaxAge: -1,
		HttpOnly: true, SameSite: http.SameSiteLaxMode})
	target := "/"
	if r.URL.Query().Get("local") != "1" {
		if provider, err := a.discover(r.Context()); err == nil && provider.EndSessionEndpoint != "" {
			if u, err := url.Parse(provider.EndSessionEndpoint); err == nil {
				q := u.Query()
				q.Set("client_id", a.cfg.ClientID)
				q.Set("post_logout_redirect_uri", a.origin+"/")
				u.RawQuery = q.Encode()
				target = u.String()
			}
		}
	}
	http.Redirect(w, r, target, http.StatusSeeOther)
}

func (a *oidcAuth) getJSON(ctx context.Context, endpoint string, into any) error {
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, endpoint, nil)
	if err != nil {
		return err
	}
	req.Header.Set("Accept", "application/json")
	res, err := a.cfg.HTTPClient.Do(req)
	if err != nil {
		return err
	}
	defer res.Body.Close()
	if res.StatusCode != http.StatusOK {
		return fmt.Errorf("GET %s: HTTP %d", endpoint, res.StatusCode)
	}
	return json.NewDecoder(io.LimitReader(res.Body, maxResponseBytes)).Decode(into)
}

func (a *oidcAuth) discover(ctx context.Context) (*providerMetadata, error) {
	a.fetchMu.Lock()
	defer a.fetchMu.Unlock()
	if a.provider != nil {
		return a.provider, nil
	}
	var meta providerMetadata
	if err := a.getJSON(ctx, a.cfg.Issuer+"/.well-known/openid-configuration", &meta); err != nil {
		return nil, err
	}
	if strings.TrimRight(meta.Issuer, "/") != a.cfg.Issuer {
		return nil, fmt.Errorf("discovery issuer %q does not match %q", meta.Issuer, a.cfg.Issuer)
	}
	for _, endpoint := range []string{meta.AuthorizationEndpoint, meta.TokenEndpoint, meta.JWKSURI} {
		u, err := url.Parse(endpoint)
		if endpoint == "" || err != nil || u.Scheme != "https" || u.Host == "" {
			return nil, errors.New("discovery document lacks https authorization/token/jwks endpoints")
		}
	}
	a.provider = &meta
	return a.provider, nil
}

func (a *oidcAuth) exchange(ctx context.Context, code, verifier string) (string, error) {
	provider, err := a.discover(ctx)
	if err != nil {
		return "", err
	}
	form := url.Values{
		"grant_type":    {"authorization_code"},
		"code":          {code},
		"redirect_uri":  {a.cfg.RedirectURL.String()},
		"client_id":     {a.cfg.ClientID},
		"client_secret": {a.cfg.ClientSecret},
		"code_verifier": {verifier},
	}
	req, err := http.NewRequestWithContext(ctx, http.MethodPost, provider.TokenEndpoint, strings.NewReader(form.Encode()))
	if err != nil {
		return "", err
	}
	req.Header.Set("Content-Type", "application/x-www-form-urlencoded")
	req.Header.Set("Accept", "application/json")
	res, err := a.cfg.HTTPClient.Do(req)
	if err != nil {
		return "", err
	}
	defer res.Body.Close()
	var body struct {
		IDToken string `json:"id_token"`
		Error   string `json:"error"`
	}
	_ = json.NewDecoder(io.LimitReader(res.Body, maxResponseBytes)).Decode(&body)
	if res.StatusCode != http.StatusOK {
		return "", fmt.Errorf("token endpoint HTTP %d %s", res.StatusCode, body.Error)
	}
	if body.IDToken == "" {
		return "", errors.New("token response has no id_token")
	}
	return body.IDToken, nil
}

type jsonWebKey struct {
	Kty string `json:"kty"`
	Kid string `json:"kid"`
	Use string `json:"use"`
	Alg string `json:"alg"`
	N   string `json:"n"`
	E   string `json:"e"`
	Crv string `json:"crv"`
	X   string `json:"x"`
	Y   string `json:"y"`
}

func parseJWK(k jsonWebKey) (crypto.PublicKey, error) {
	if k.Use != "" && k.Use != "sig" {
		return nil, errors.New("not a signing key")
	}
	switch k.Kty {
	case "RSA":
		n, err1 := base64.RawURLEncoding.DecodeString(k.N)
		e, err2 := base64.RawURLEncoding.DecodeString(k.E)
		if err1 != nil || err2 != nil || len(e) == 0 || len(e) > 4 {
			return nil, errors.New("malformed RSA key")
		}
		key := &rsa.PublicKey{N: new(big.Int).SetBytes(n), E: int(new(big.Int).SetBytes(e).Int64())}
		if key.N.BitLen() < 2048 || key.E < 3 {
			return nil, errors.New("weak RSA key")
		}
		return key, nil
	case "EC":
		var curve elliptic.Curve
		switch k.Crv {
		case "P-256":
			curve = elliptic.P256()
		case "P-384":
			curve = elliptic.P384()
		default:
			return nil, errors.New("unsupported EC curve")
		}
		size := (curve.Params().BitSize + 7) / 8
		x, err1 := base64.RawURLEncoding.DecodeString(k.X)
		y, err2 := base64.RawURLEncoding.DecodeString(k.Y)
		if err1 != nil || err2 != nil || len(x) != size || len(y) != size {
			return nil, errors.New("malformed EC key")
		}
		// crypto/ecdh validates that the point is on the curve.
		check := ecdh.P256()
		if k.Crv == "P-384" {
			check = ecdh.P384()
		}
		if _, err := check.NewPublicKey(append(append([]byte{4}, x...), y...)); err != nil {
			return nil, errors.New("invalid EC point")
		}
		return &ecdsa.PublicKey{Curve: curve, X: new(big.Int).SetBytes(x), Y: new(big.Int).SetBytes(y)}, nil
	}
	return nil, errors.New("unsupported key type")
}

// signingKey returns the JWKS key for kid, refetching JWKS (rate-limited) when
// the key is unknown so Thunder key rotation is picked up.
func (a *oidcAuth) signingKey(ctx context.Context, kid, kty string) (crypto.PublicKey, error) {
	provider, err := a.discover(ctx)
	if err != nil {
		return nil, err
	}
	a.fetchMu.Lock()
	defer a.fetchMu.Unlock()
	lookup := func() crypto.PublicKey {
		if kid != "" {
			return a.keys[kid]
		}
		var only crypto.PublicKey
		for _, key := range a.keys {
			_, isRSA := key.(*rsa.PublicKey)
			if (kty == "RSA") == isRSA {
				if only != nil {
					return nil // ambiguous without kid
				}
				only = key
			}
		}
		return only
	}
	if key := lookup(); key != nil {
		return key, nil
	}
	if !a.keysFetched.IsZero() && a.now().Sub(a.keysFetched) < jwksRefetchMinimum {
		return nil, errors.New("unknown signing key")
	}
	var set struct {
		Keys []jsonWebKey `json:"keys"`
	}
	if err := a.getJSON(ctx, provider.JWKSURI, &set); err != nil {
		return nil, err
	}
	keys := map[string]crypto.PublicKey{}
	for i, k := range set.Keys {
		key, err := parseJWK(k)
		if err != nil {
			continue
		}
		id := k.Kid
		if id == "" {
			id = fmt.Sprintf("#%d", i)
		}
		keys[id] = key
	}
	a.keys, a.keysFetched = keys, a.now()
	if key := lookup(); key != nil {
		return key, nil
	}
	return nil, errors.New("unknown signing key")
}

func (a *oidcAuth) verifyIDToken(ctx context.Context, raw, nonce string) (map[string]any, error) {
	parts := strings.Split(raw, ".")
	if len(parts) != 3 {
		return nil, errors.New("malformed JWT")
	}
	headerJSON, err := base64.RawURLEncoding.DecodeString(parts[0])
	if err != nil {
		return nil, errors.New("malformed JWT header")
	}
	var header struct {
		Alg string `json:"alg"`
		Kid string `json:"kid"`
	}
	if err := json.Unmarshal(headerJSON, &header); err != nil {
		return nil, errors.New("malformed JWT header")
	}
	signature, err := base64.RawURLEncoding.DecodeString(parts[2])
	if err != nil {
		return nil, errors.New("malformed JWT signature")
	}
	signed := []byte(parts[0] + "." + parts[1])
	switch header.Alg {
	case "RS256":
		key, err := a.signingKey(ctx, header.Kid, "RSA")
		if err != nil {
			return nil, err
		}
		pub, ok := key.(*rsa.PublicKey)
		digest := sha256.Sum256(signed)
		if !ok || rsa.VerifyPKCS1v15(pub, crypto.SHA256, digest[:], signature) != nil {
			return nil, errors.New("invalid signature")
		}
	case "ES256":
		key, err := a.signingKey(ctx, header.Kid, "EC")
		if err != nil {
			return nil, err
		}
		pub, ok := key.(*ecdsa.PublicKey)
		digest := sha256.Sum256(signed)
		if !ok || pub.Curve != elliptic.P256() || len(signature) != 64 ||
			!ecdsa.Verify(pub, digest[:], new(big.Int).SetBytes(signature[:32]), new(big.Int).SetBytes(signature[32:])) {
			return nil, errors.New("invalid signature")
		}
	default:
		return nil, fmt.Errorf("unsupported alg %q", header.Alg)
	}

	payload, err := base64.RawURLEncoding.DecodeString(parts[1])
	if err != nil {
		return nil, errors.New("malformed JWT payload")
	}
	decoder := json.NewDecoder(bytes.NewReader(payload))
	decoder.UseNumber()
	var claims map[string]any
	if err := decoder.Decode(&claims); err != nil {
		return nil, errors.New("malformed JWT payload")
	}
	if iss, _ := claims["iss"].(string); strings.TrimRight(iss, "/") != a.cfg.Issuer {
		return nil, errors.New("issuer mismatch")
	}
	var audiences []string
	switch aud := claims["aud"].(type) {
	case string:
		audiences = []string{aud}
	case []any:
		for _, v := range aud {
			if s, ok := v.(string); ok {
				audiences = append(audiences, s)
			}
		}
	}
	found := false
	for _, aud := range audiences {
		found = found || aud == a.cfg.ClientID
	}
	if !found {
		return nil, errors.New("audience mismatch")
	}
	if azp, ok := claims["azp"].(string); ok && azp != "" && azp != a.cfg.ClientID {
		return nil, errors.New("authorized party mismatch")
	}
	now := a.now()
	numeric := func(key string) (time.Time, bool) {
		n, ok := claims[key].(json.Number)
		if !ok {
			return time.Time{}, false
		}
		f, err := n.Float64()
		if err != nil {
			return time.Time{}, false
		}
		return time.Unix(int64(f), 0), true
	}
	exp, ok := numeric("exp")
	if !ok || !now.Before(exp.Add(clockSkew)) {
		return nil, errors.New("token expired")
	}
	if nbf, ok := numeric("nbf"); ok && now.Add(clockSkew).Before(nbf) {
		return nil, errors.New("token not yet valid")
	}
	if iat, ok := numeric("iat"); ok && now.Add(clockSkew).Before(iat) {
		return nil, errors.New("token issued in the future")
	}
	if got, _ := claims["nonce"].(string); subtle.ConstantTimeCompare([]byte(got), []byte(nonce)) != 1 {
		return nil, errors.New("nonce mismatch")
	}
	return claims, nil
}

// userBadge is injected into the portal header when OIDC is on, so the shared
// index.html stays untouched.
func userBadge(s *portalSession) string {
	label := s.Name
	if label == "" {
		label = s.Email
	}
	title := s.Email
	if title == "" {
		title = label
	}
	return `<span class="factory-user" style="display:inline-flex;align-items:center;gap:6px;max-width:40vw">` +
		`<span title="` + html.EscapeString(title) + `" style="overflow:hidden;text-overflow:ellipsis">` +
		html.EscapeString(label) + `</span>` +
		`<a href="/auth/logout" style="color:inherit">Выйти</a></span>`
}

func injectUserBadge(page []byte, s *portalSession) []byte {
	badge := []byte(userBadge(s))
	for _, anchor := range [][]byte{[]byte(`<div class="top-status">`), []byte(`</header>`)} {
		if i := bytes.Index(page, anchor); i >= 0 {
			at := i
			if anchor[1] != '/' {
				at = i + len(anchor)
			}
			out := make([]byte, 0, len(page)+len(badge))
			out = append(append(append(out, page[:at]...), badge...), page[at:]...)
			return out
		}
	}
	return page
}

// stripAuthCookies keeps portal session cookies away from the engine and
// anything it proxies.
func (a *oidcAuth) stripAuthCookies(h http.Header) {
	cookies := (&http.Request{Header: http.Header{"Cookie": h.Values("Cookie")}}).Cookies()
	var kept []string
	removed := false
	for _, c := range cookies {
		if c.Name == a.sessionCookie || strings.HasPrefix(c.Name, a.txCookie+"_") {
			removed = true
			continue
		}
		kept = append(kept, c.Name+"="+c.Value)
	}
	if !removed {
		return // leave unrelated cookies byte-for-byte untouched
	}
	h.Del("Cookie")
	if len(kept) > 0 {
		h.Set("Cookie", strings.Join(kept, "; "))
	}
}
