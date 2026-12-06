package main

import (
	"context"
	"crypto"
	"crypto/ecdsa"
	"crypto/elliptic"
	"crypto/rand"
	"crypto/rsa"
	"crypto/sha256"
	"encoding/base64"
	"encoding/json"
	"math/big"
	"net/http"
	"net/http/httptest"
	"net/url"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"testing"
	"time"
)

const testClientID = "software-factory-portal"
const testSecret = "test-client-secret"

func b64(b []byte) string { return base64.RawURLEncoding.EncodeToString(b) }

type fakeIssuer struct {
	t      *testing.T
	server *httptest.Server
	rsaKey *rsa.PrivateKey
	ecKey  *ecdsa.PrivateKey

	mu          sync.Mutex
	codes       map[string]fakeGrant // code -> grant
	tokenCalls  int
	idTokenHook func(claims map[string]any)
}

type fakeGrant struct{ challenge, nonce, redirect string }

func newFakeIssuer(t *testing.T) *fakeIssuer {
	t.Helper()
	rsaKey, err := rsa.GenerateKey(rand.Reader, 2048)
	if err != nil {
		t.Fatal(err)
	}
	ecKey, err := ecdsa.GenerateKey(elliptic.P256(), rand.Reader)
	if err != nil {
		t.Fatal(err)
	}
	f := &fakeIssuer{t: t, rsaKey: rsaKey, ecKey: ecKey, codes: map[string]fakeGrant{}}
	mux := http.NewServeMux()
	mux.HandleFunc("GET /.well-known/openid-configuration", func(w http.ResponseWriter, r *http.Request) {
		base := f.server.URL
		_ = json.NewEncoder(w).Encode(map[string]string{
			"issuer": base, "authorization_endpoint": base + "/oauth2/authorize",
			"token_endpoint": base + "/oauth2/token", "jwks_uri": base + "/oauth2/jwks",
			"end_session_endpoint": base + "/oauth2/logout",
		})
	})
	mux.HandleFunc("GET /oauth2/jwks", func(w http.ResponseWriter, r *http.Request) {
		pad := func(b []byte) []byte { return append(make([]byte, 32-len(b)), b...) }
		_ = json.NewEncoder(w).Encode(map[string]any{"keys": []map[string]string{
			{"kty": "RSA", "kid": "rsa-1", "use": "sig", "alg": "RS256",
				"n": b64(rsaKey.N.Bytes()), "e": b64(big.NewInt(int64(rsaKey.E)).Bytes())},
			{"kty": "EC", "kid": "ec-1", "use": "sig", "crv": "P-256",
				"x": b64(pad(ecKey.X.Bytes())), "y": b64(pad(ecKey.Y.Bytes()))},
		}})
	})
	mux.HandleFunc("POST /oauth2/token", func(w http.ResponseWriter, r *http.Request) {
		f.mu.Lock()
		f.tokenCalls++
		grant, ok := f.codes[r.PostFormValue("code")]
		delete(f.codes, r.PostFormValue("code"))
		f.mu.Unlock()
		sum := sha256.Sum256([]byte(r.PostFormValue("code_verifier")))
		if !ok || r.PostFormValue("grant_type") != "authorization_code" ||
			r.PostFormValue("client_id") != testClientID || r.PostFormValue("client_secret") != testSecret ||
			r.PostFormValue("redirect_uri") != grant.redirect || b64(sum[:]) != grant.challenge {
			w.WriteHeader(http.StatusBadRequest)
			_, _ = w.Write([]byte(`{"error":"invalid_grant"}`))
			return
		}
		claims := f.claims(grant.nonce)
		if f.idTokenHook != nil {
			f.idTokenHook(claims)
		}
		_ = json.NewEncoder(w).Encode(map[string]string{"access_token": "opaque", "token_type": "Bearer",
			"id_token": f.signRS256(claims, "rsa-1")})
	})
	f.server = httptest.NewTLSServer(mux)
	t.Cleanup(f.server.Close)
	return f
}

func (f *fakeIssuer) claims(nonce string) map[string]any {
	now := time.Now().Unix()
	return map[string]any{"iss": f.server.URL, "sub": "user-1", "aud": testClientID, "exp": now + 900,
		"iat": now, "nonce": nonce, "given_name": "Ada", "family_name": "Lovelace", "email": "ada@example.test"}
}

func signJWT(t *testing.T, header, claims map[string]any, sign func([]byte) []byte) string {
	t.Helper()
	h, _ := json.Marshal(header)
	c, _ := json.Marshal(claims)
	input := b64(h) + "." + b64(c)
	return input + "." + b64(sign([]byte(input)))
}

func (f *fakeIssuer) signRS256(claims map[string]any, kid string) string {
	return signJWT(f.t, map[string]any{"alg": "RS256", "kid": kid, "typ": "JWT"}, claims, func(in []byte) []byte {
		sum := sha256.Sum256(in)
		sig, err := rsa.SignPKCS1v15(rand.Reader, f.rsaKey, crypto.SHA256, sum[:])
		if err != nil {
			f.t.Fatal(err)
		}
		return sig
	})
}

func (f *fakeIssuer) signES256(claims map[string]any) string {
	return signJWT(f.t, map[string]any{"alg": "ES256", "kid": "ec-1"}, claims, func(in []byte) []byte {
		sum := sha256.Sum256(in)
		r, s, err := ecdsa.Sign(rand.Reader, f.ecKey, sum[:])
		if err != nil {
			f.t.Fatal(err)
		}
		out := make([]byte, 64)
		r.FillBytes(out[:32])
		s.FillBytes(out[32:])
		return out
	})
}

func (f *fakeIssuer) auth() *oidcAuth {
	redirect, _ := url.Parse("http://127.0.0.1:8787/auth/callback")
	return newOIDCAuth(oidcSettings{Issuer: f.server.URL, ClientID: testClientID, ClientSecret: testSecret,
		RedirectURL: redirect, HTTPClient: f.server.Client()})
}

func browserRequest(method, path string, cookies []*http.Cookie) *http.Request {
	req := httptest.NewRequest(method, "http://127.0.0.1:8787"+path, nil)
	req.Header.Set("Sec-Fetch-Mode", "navigate")
	req.Header.Set("Accept", "text/html")
	for _, c := range cookies {
		req.AddCookie(c)
	}
	return req
}

func testEngine(t *testing.T, seenCookies *[]string) *url.URL {
	engine := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		*seenCookies = append(*seenCookies, r.Header.Get("Cookie"))
		w.WriteHeader(http.StatusOK)
		_, _ = w.Write([]byte(`[]`))
	}))
	t.Cleanup(engine.Close)
	upstream, _ := url.Parse(engine.URL)
	return upstream
}

func TestOIDCFlagOff(t *testing.T) {
	settings, err := oidcSettingsFromEnv("127.0.0.1:8787", func(string) string { return "" })
	if settings != nil || err != nil {
		t.Fatalf("expected OIDC off with empty environment, got %v %v", settings, err)
	}
	partial := map[string]string{"FACTORY_OIDC_ISSUER": "https://id.example.test"}
	if _, err := oidcSettingsFromEnv("127.0.0.1:8787", func(k string) string { return partial[k] }); err == nil {
		t.Fatal("partial OIDC configuration must fail closed")
	}
	var seen []string
	handler := newPortal(testEngine(t, &seen), nil)
	for path, status := range map[string]int{"/": 200, "/api/tasks": 200, "/auth/me": 404, "/auth/login": 404, "/healthz": 204} {
		res := httptest.NewRecorder()
		handler.ServeHTTP(res, browserRequest("GET", path, nil))
		if res.Code != status || res.Header().Get("Location") != "" {
			t.Fatalf("flag off: %s status %d location %q", path, res.Code, res.Header().Get("Location"))
		}
		if path == "/" && strings.Contains(res.Body.String(), "factory-user") {
			t.Fatal("flag off must serve index.html unchanged")
		}
	}
}

func TestOIDCSettingsFromEnv(t *testing.T) {
	dir := t.TempDir()
	secretFile := filepath.Join(dir, "secret")
	if err := os.WriteFile(secretFile, []byte(testSecret+"\n"), 0o644); err != nil {
		t.Fatal(err)
	}
	env := map[string]string{"FACTORY_OIDC_ISSUER": "https://id.example.test/", "FACTORY_OIDC_CLIENT_ID": testClientID,
		"FACTORY_OIDC_CLIENT_SECRET_FILE": secretFile}
	getenv := func(k string) string { return env[k] }
	if _, err := oidcSettingsFromEnv("127.0.0.1:8797", getenv); err == nil {
		t.Fatal("world-readable secret file must be rejected")
	}
	if err := os.Chmod(secretFile, 0o600); err != nil {
		t.Fatal(err)
	}
	settings, err := oidcSettingsFromEnv("127.0.0.1:8797", getenv)
	if err != nil {
		t.Fatal(err)
	}
	if settings.Issuer != "https://id.example.test" || settings.ClientSecret != testSecret ||
		settings.RedirectURL.String() != "http://127.0.0.1:8797/auth/callback" {
		t.Fatalf("unexpected settings: %+v", settings)
	}
	env["FACTORY_OIDC_ISSUER"] = "http://id.example.test"
	if _, err := oidcSettingsFromEnv("127.0.0.1:8797", getenv); err == nil {
		t.Fatal("non-https issuer must be rejected")
	}
}

func TestOIDCRedirectsToIssuer(t *testing.T) {
	issuer := newFakeIssuer(t)
	var seen []string
	handler := newPortal(testEngine(t, &seen), issuer.auth())

	res := httptest.NewRecorder()
	handler.ServeHTTP(res, browserRequest("GET", "/?task=example", nil))
	if res.Code != http.StatusFound {
		t.Fatalf("status %d, want redirect", res.Code)
	}
	location, _ := url.Parse(res.Header().Get("Location"))
	q := location.Query()
	if !strings.HasPrefix(location.String(), issuer.server.URL+"/oauth2/authorize?") ||
		q.Get("client_id") != testClientID || q.Get("response_type") != "code" ||
		q.Get("redirect_uri") != "http://127.0.0.1:8787/auth/callback" || q.Get("code_challenge_method") != "S256" ||
		len(q.Get("code_challenge")) != 43 || q.Get("state") == "" || q.Get("nonce") == "" ||
		!strings.Contains(q.Get("scope"), "openid") {
		t.Fatalf("unexpected authorization request: %s", location)
	}
	cookies := res.Result().Cookies()
	if len(cookies) != 1 || cookies[0].Value != q.Get("state") || !cookies[0].HttpOnly ||
		cookies[0].SameSite != http.SameSiteLaxMode || cookies[0].Path != "/auth/callback" {
		t.Fatalf("unexpected state cookie: %+v", cookies)
	}

	for path, status := range map[string]int{"/api/tasks": 401, "/static/app.js": 401, "/auth/me": 401, "/healthz": 204} {
		req := httptest.NewRequest("GET", "http://127.0.0.1:8787"+path, nil)
		res := httptest.NewRecorder()
		handler.ServeHTTP(res, req)
		if res.Code != status {
			t.Fatalf("%s: status %d, want %d", path, res.Code, status)
		}
	}
	if len(seen) != 0 {
		t.Fatal("unauthenticated request reached the engine")
	}
	// Non-canonical loopback names are sent to the registered origin first.
	req := browserRequest("GET", "/", nil)
	req.Host = "localhost:8787"
	res = httptest.NewRecorder()
	handler.ServeHTTP(res, req)
	if res.Code != http.StatusFound || res.Header().Get("Location") != "http://127.0.0.1:8787/" {
		t.Fatalf("expected canonical-origin redirect, got %d %q", res.Code, res.Header().Get("Location"))
	}
}

// login drives the browser side: portal -> fake authorize -> callback.
func login(t *testing.T, handler http.Handler, issuer *fakeIssuer, path string) (*httptest.ResponseRecorder, []*http.Cookie) {
	t.Helper()
	res := httptest.NewRecorder()
	handler.ServeHTTP(res, browserRequest("GET", path, nil))
	location, _ := url.Parse(res.Header().Get("Location"))
	q := location.Query()
	code := randomToken()
	issuer.mu.Lock()
	issuer.codes[code] = fakeGrant{challenge: q.Get("code_challenge"), nonce: q.Get("nonce"), redirect: q.Get("redirect_uri")}
	issuer.mu.Unlock()
	callback := httptest.NewRecorder()
	handler.ServeHTTP(callback, browserRequest("GET", "/auth/callback?"+url.Values{
		"code": {code}, "state": {q.Get("state")}, "iss": {issuer.server.URL}}.Encode(), res.Result().Cookies()))
	return callback, callback.Result().Cookies()
}

func TestOIDCLoginCreatesSession(t *testing.T) {
	issuer := newFakeIssuer(t)
	var seen []string
	handler := newPortal(testEngine(t, &seen), issuer.auth())
	res, cookies := login(t, handler, issuer, "/?view=repositories")
	if res.Code != http.StatusSeeOther || res.Header().Get("Location") != "/?view=repositories" {
		t.Fatalf("callback %d %q: %s", res.Code, res.Header().Get("Location"), res.Body.String())
	}
	var session *http.Cookie
	for _, c := range cookies {
		if c.Name == "sf_session_8787" && c.Value != "" {
			session = c
		}
	}
	if session == nil || !session.HttpOnly || session.SameSite != http.SameSiteLaxMode || session.Path != "/" || session.Domain != "" {
		t.Fatalf("unexpected session cookie: %+v", cookies)
	}

	me := httptest.NewRecorder()
	handler.ServeHTTP(me, browserRequest("GET", "/auth/me", []*http.Cookie{session}))
	if me.Code != 200 || strings.TrimSpace(me.Body.String()) != `{"email":"ada@example.test","name":"Ada Lovelace"}` {
		t.Fatalf("/auth/me: %d %s", me.Code, me.Body.String())
	}
	index := httptest.NewRecorder()
	handler.ServeHTTP(index, browserRequest("GET", "/", []*http.Cookie{session}))
	if index.Code != 200 || !strings.Contains(index.Body.String(), `class="factory-user"`) ||
		!strings.Contains(index.Body.String(), "Ada Lovelace") || !strings.Contains(index.Body.String(), `id="task-detail"`) {
		t.Fatalf("index with session: %d", index.Code)
	}
	api := httptest.NewRequest("GET", "http://127.0.0.1:8787/api/tasks", nil)
	api.AddCookie(session)
	api.AddCookie(&http.Cookie{Name: "other", Value: "kept"})
	apiRes := httptest.NewRecorder()
	handler.ServeHTTP(apiRes, api)
	if apiRes.Code != 200 || len(seen) != 1 || seen[0] != "other=kept" {
		t.Fatalf("proxied API: %d, engine saw cookies %q", apiRes.Code, seen)
	}

	logout := httptest.NewRecorder()
	handler.ServeHTTP(logout, browserRequest("GET", "/auth/logout", []*http.Cookie{session}))
	target, _ := url.Parse(logout.Header().Get("Location"))
	if logout.Code != http.StatusSeeOther || !strings.HasPrefix(target.String(), issuer.server.URL+"/oauth2/logout?") ||
		target.Query().Get("post_logout_redirect_uri") != "http://127.0.0.1:8787/" {
		t.Fatalf("logout: %d %s", logout.Code, target)
	}
	after := httptest.NewRecorder()
	handler.ServeHTTP(after, browserRequest("GET", "/auth/me", []*http.Cookie{session}))
	if after.Code != http.StatusUnauthorized {
		t.Fatal("session must be revoked after logout")
	}
}

func TestOIDCStateMismatchRejected(t *testing.T) {
	issuer := newFakeIssuer(t)
	var seen []string
	handler := newPortal(testEngine(t, &seen), issuer.auth())
	start := httptest.NewRecorder()
	handler.ServeHTTP(start, browserRequest("GET", "/", nil))
	location, _ := url.Parse(start.Header().Get("Location"))
	state := location.Query().Get("state")
	stateCookies := start.Result().Cookies()

	other := httptest.NewRecorder() // a second, unrelated login attempt
	handler.ServeHTTP(other, browserRequest("GET", "/", nil))
	otherLocation, _ := url.Parse(other.Header().Get("Location"))
	otherState := otherLocation.Query().Get("state")

	cases := map[string]struct {
		state   string
		cookies []*http.Cookie
	}{
		"no cookie":              {state, nil},
		"state from other login": {otherState, stateCookies},
		"forged state":           {"forged", stateCookies},
		"missing state":          {"", stateCookies},
		"cookie value tampered":  {state, []*http.Cookie{{Name: stateCookies[0].Name, Value: otherState}}},
	}
	for name, test := range cases {
		res := httptest.NewRecorder()
		handler.ServeHTTP(res, browserRequest("GET", "/auth/callback?"+url.Values{"code": {"x"}, "state": {test.state}}.Encode(), test.cookies))
		if res.Code != http.StatusBadRequest {
			t.Fatalf("%s: status %d, want 400", name, res.Code)
		}
		for _, c := range res.Result().Cookies() {
			if strings.HasPrefix(c.Name, "sf_session_") && c.Value != "" {
				t.Fatalf("%s: session issued on state mismatch", name)
			}
		}
	}
	if issuer.tokenCalls != 0 {
		t.Fatal("code must not be redeemed when state does not match")
	}
	// A state can be used only once.
	code := randomToken()
	issuer.codes[code] = fakeGrant{challenge: location.Query().Get("code_challenge"), nonce: location.Query().Get("nonce"),
		redirect: location.Query().Get("redirect_uri")}
	ok := httptest.NewRecorder()
	handler.ServeHTTP(ok, browserRequest("GET", "/auth/callback?"+url.Values{"code": {code}, "state": {state}}.Encode(), stateCookies))
	replay := httptest.NewRecorder()
	handler.ServeHTTP(replay, browserRequest("GET", "/auth/callback?"+url.Values{"code": {code}, "state": {state}}.Encode(), stateCookies))
	if ok.Code != http.StatusSeeOther || replay.Code != http.StatusBadRequest {
		t.Fatalf("first callback %d, replay %d", ok.Code, replay.Code)
	}
	// A response claiming another issuer (RFC 9207 iss) is rejected.
	start = httptest.NewRecorder()
	handler.ServeHTTP(start, browserRequest("GET", "/", nil))
	location, _ = url.Parse(start.Header().Get("Location"))
	mixup := httptest.NewRecorder()
	handler.ServeHTTP(mixup, browserRequest("GET", "/auth/callback?"+url.Values{"code": {"x"}, "state": {location.Query().Get("state")},
		"iss": {"https://evil.example"}}.Encode(), start.Result().Cookies()))
	if mixup.Code != http.StatusBadRequest {
		t.Fatalf("issuer mix-up: status %d", mixup.Code)
	}
}

func TestIDTokenValidation(t *testing.T) {
	issuer := newFakeIssuer(t)
	auth := issuer.auth()
	otherKey, _ := rsa.GenerateKey(rand.Reader, 2048)
	ctx := context.Background()
	cases := []struct {
		name  string
		token func() string
		ok    bool
	}{
		{"valid RS256", func() string { return issuer.signRS256(issuer.claims("n"), "rsa-1") }, true},
		{"valid ES256", func() string { return issuer.signES256(issuer.claims("n")) }, true},
		{"audience list", func() string {
			c := issuer.claims("n")
			c["aud"] = []string{"other", testClientID}
			c["azp"] = testClientID
			return issuer.signRS256(c, "rsa-1")
		}, true},
		{"wrong issuer", func() string {
			c := issuer.claims("n")
			c["iss"] = "https://evil.example"
			return issuer.signRS256(c, "rsa-1")
		}, false},
		{"wrong audience", func() string { c := issuer.claims("n"); c["aud"] = "other-client"; return issuer.signRS256(c, "rsa-1") }, false},
		{"wrong azp", func() string {
			c := issuer.claims("n")
			c["aud"] = []string{testClientID, "x"}
			c["azp"] = "x"
			return issuer.signRS256(c, "rsa-1")
		}, false},
		{"expired", func() string {
			c := issuer.claims("n")
			c["exp"] = time.Now().Add(-5 * time.Minute).Unix()
			return issuer.signRS256(c, "rsa-1")
		}, false},
		{"missing exp", func() string { c := issuer.claims("n"); delete(c, "exp"); return issuer.signRS256(c, "rsa-1") }, false},
		{"wrong nonce", func() string { return issuer.signRS256(issuer.claims("other"), "rsa-1") }, false},
		{"unknown kid", func() string { return issuer.signRS256(issuer.claims("n"), "rsa-unknown") }, false},
		{"foreign key", func() string {
			return signJWT(t, map[string]any{"alg": "RS256", "kid": "rsa-1"}, issuer.claims("n"), func(in []byte) []byte {
				sum := sha256.Sum256(in)
				sig, _ := rsa.SignPKCS1v15(rand.Reader, otherKey, crypto.SHA256, sum[:])
				return sig
			})
		}, false},
		{"tampered payload", func() string {
			parts := strings.Split(issuer.signRS256(issuer.claims("n"), "rsa-1"), ".")
			c := issuer.claims("n")
			c["sub"] = "admin"
			raw, _ := json.Marshal(c)
			return parts[0] + "." + b64(raw) + "." + parts[2]
		}, false},
		{"alg none", func() string {
			return signJWT(t, map[string]any{"alg": "none"}, issuer.claims("n"), func([]byte) []byte { return nil })
		}, false},
		{"HS256 confusion", func() string {
			return signJWT(t, map[string]any{"alg": "HS256", "kid": "rsa-1"}, issuer.claims("n"), func([]byte) []byte { return []byte("x") })
		}, false},
	}
	for _, test := range cases {
		t.Run(test.name, func(t *testing.T) {
			_, err := auth.verifyIDToken(ctx, test.token(), "n")
			if (err == nil) != test.ok {
				t.Fatalf("verify error %v, want ok=%v", err, test.ok)
			}
		})
	}

	// A bad token from the token endpoint never produces a session.
	handler := newPortal(testEngine(t, new([]string)), issuer.auth())
	issuer.idTokenHook = func(c map[string]any) { c["aud"] = "someone-else" }
	res, cookies := login(t, handler, issuer, "/")
	if res.Code != http.StatusUnauthorized {
		t.Fatalf("invalid id token: status %d", res.Code)
	}
	for _, c := range cookies {
		if c.Name == "sf_session_8787" && c.Value != "" {
			t.Fatal("session issued for invalid id token")
		}
	}
}
