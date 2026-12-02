package main

import (
	"errors"
	"flag"
	"log"
	"net"
	"net/http"
	"net/http/httputil"
	"net/url"
	"os"
	"strings"
	"time"

	"software-factory/web"
)

func isLocalHost(authority string) bool {
	host, _, err := net.SplitHostPort(authority)
	if err != nil {
		host = strings.Trim(authority, "[]")
	}
	return host == "localhost" || net.ParseIP(host).IsLoopback()
}

func portalHandler(upstream *url.URL) http.Handler {
	return newPortal(upstream, nil)
}

// newPortal serves the portal; auth is nil unless OIDC sign-in is configured.
func newPortal(upstream *url.URL, auth *oidcAuth) http.Handler {
	proxy := &httputil.ReverseProxy{
		Rewrite: func(r *httputil.ProxyRequest) {
			r.SetURL(upstream)
			// The engine validates Origin against the Host sent by the browser.
			r.Out.Host = r.In.Host
			if auth != nil {
				auth.stripAuthCookies(r.Out.Header)
			}
		},
		ErrorHandler: func(w http.ResponseWriter, r *http.Request, err error) {
			log.Printf("factory engine %s %s: %v", r.Method, r.URL.Path, err)
			w.Header().Set("Content-Type", "application/json; charset=utf-8")
			w.WriteHeader(http.StatusBadGateway)
			_, _ = w.Write([]byte(`{"detail":"Конвейер временно недоступен"}`))
		},
	}

	routes := http.NewServeMux()
	routes.HandleFunc("GET /{$}", func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Cache-Control", "no-cache")
		if session := sessionFrom(r); auth != nil && session != nil {
			page, err := static.Files.ReadFile("index.html")
			if err != nil {
				http.Error(w, "index unavailable", http.StatusInternalServerError)
				return
			}
			w.Header().Set("Cache-Control", "no-store")
			w.Header().Set("Content-Type", "text/html; charset=utf-8")
			_, _ = w.Write(injectUserBadge(page, session))
			return
		}
		http.ServeFileFS(w, r, static.Files, "index.html")
	})
	routes.Handle("GET /static/", http.StripPrefix("/static", http.FileServerFS(static.Files)))
	routes.HandleFunc("GET /healthz", func(w http.ResponseWriter, _ *http.Request) {
		w.WriteHeader(http.StatusNoContent)
	})
	for _, path := range []string{"/api/", "/apps/", "/docs", "/docs/oauth2-redirect", "/redoc", "/openapi.json"} {
		routes.Handle(path, proxy)
	}

	var handler http.Handler = routes
	if auth != nil {
		handler = auth.wrap(routes)
	}
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if !isLocalHost(r.Host) {
			http.Error(w, "Invalid host header", http.StatusBadRequest)
			return
		}
		w.Header().Set("X-Factory-Web", "Go")
		w.Header().Set("X-Content-Type-Options", "nosniff")
		handler.ServeHTTP(w, r)
	})
}

func main() {
	listen := flag.String("listen", "127.0.0.1:8787", "loopback web address")
	backend := flag.String("backend", "http://127.0.0.1:8792", "internal factory API address")
	flag.Parse()

	upstream, err := url.Parse(*backend)
	if err != nil || upstream.Scheme != "http" || !isLocalHost(upstream.Host) ||
		upstream.User != nil || upstream.Path != "" || upstream.RawQuery != "" || upstream.Fragment != "" {
		log.Fatal("backend must be a loopback HTTP origin")
	}
	if _, _, err := net.SplitHostPort(*listen); err != nil || !isLocalHost(*listen) {
		log.Fatal("listen must be a loopback host and port")
	}

	settings, err := oidcSettingsFromEnv(*listen, os.Getenv)
	if err != nil {
		log.Fatalf("OIDC configuration: %v", err)
	}
	var auth *oidcAuth
	if settings != nil {
		auth = newOIDCAuth(*settings)
		log.Printf("OIDC sign-in enabled: issuer %s, client %s, callback %s", settings.Issuer, settings.ClientID, settings.RedirectURL)
	}

	server := &http.Server{
		Addr:              *listen,
		Handler:           newPortal(upstream, auth),
		ReadHeaderTimeout: 5 * time.Second,
		IdleTimeout:       60 * time.Second,
	}
	log.Printf("Software Factory listening on http://%s", *listen)
	if err := server.ListenAndServe(); err != nil && !errors.Is(err, http.ErrServerClosed) {
		log.Fatal(err)
	}
}
