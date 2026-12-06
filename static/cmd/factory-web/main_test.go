package main

import (
	"io"
	"net/http"
	"net/http/httptest"
	"net/url"
	"strings"
	"testing"
)

func TestPortalRoutes(t *testing.T) {
	engine := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch r.URL.Path {
		case "/api/tasks":
			body, _ := io.ReadAll(r.Body)
			if r.Method != "POST" || string(body) != "{}" ||
				r.URL.Query().Get("filter") != "active" ||
				r.Host != "127.0.0.1:8787" ||
				r.Header.Get("Origin") != "http://127.0.0.1:8787" {
				t.Error("proxy changed the original API request")
			}
			w.WriteHeader(http.StatusCreated)
		case "/apps/example/production/":
			w.Header().Set("Location", "http://127.0.0.1:8788/apps/example/production/")
			w.WriteHeader(http.StatusTemporaryRedirect)
		default:
			http.NotFound(w, r)
		}
	}))
	defer engine.Close()

	upstream, err := url.Parse(engine.URL)
	if err != nil {
		t.Fatal(err)
	}
	handler := portalHandler(upstream)
	tests := []struct {
		method, path, body, host string
		status                   int
		contains                 string
		location                 string
	}{
		{"GET", "/?task=example", "", "", 200, `id="task-detail"`, ""},
		{"GET", "/?view=repositories", "", "", 200, `id="create-branch-form"`, ""},
		{"GET", "/static/app.js?v=5", "", "", 200, "renderChecks", ""},
		{"GET", "/static/validate.cjs", "", "", 404, "", ""},
		{"GET", "/invented", "", "", 404, "", ""},
		{"GET", "/", "", "elsewhere.example", 400, "", ""},
		{"POST", "/api/tasks?filter=active", "{}", "", 201, "", ""},
		{"GET", "/apps/example/production/", "", "", 307, "", "http://127.0.0.1:8788/apps/example/production/"},
	}
	for _, test := range tests {
		t.Run(test.method+" "+test.path+" "+test.host, func(t *testing.T) {
			req := httptest.NewRequest(test.method, "http://127.0.0.1:8787"+test.path, strings.NewReader(test.body))
			if test.host != "" {
				req.Host = test.host
			}
			req.Header.Set("Origin", "http://127.0.0.1:8787")
			res := httptest.NewRecorder()
			handler.ServeHTTP(res, req)
			if res.Code != test.status {
				t.Fatalf("status %d, want %d: %s", res.Code, test.status, res.Body.String())
			}
			if !strings.Contains(res.Body.String(), test.contains) || res.Header().Get("Location") != test.location {
				t.Fatalf("unexpected body or redirect: %s, %v", res.Body.String(), res.Header())
			}
		})
	}
}
