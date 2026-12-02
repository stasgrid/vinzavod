//! S3: the change API the portal exposes at /api/changes.

use std::sync::Arc;
use std::time::Duration;

use axum::Router;
use axum::body::Body;
use axum::http::{Request, StatusCode};
use change_factory::{
    ChangePlan, EvalMismatch, Intent, Model, Regulation, RegulationIssue, Rules, Ticket,
};
use factory_engine::{Engine, demo};
use http_body_util::BodyExt;
use serde_json::{Value, json};
use tower::ServiceExt;

/// A model that always proposes the narrow GPU-quota intent and finds no
/// contradictions; its labels are irrelevant to the HTTP contract.
struct Scripted;

impl Model for Scripted {
    fn plan(&self, _request: &str, _rules: &Rules) -> Result<ChangePlan, String> {
        Ok(ChangePlan {
            understanding: "запросы на квоту GPU до 8 штук".into(),
            mechanism: "новый интент".into(),
            source_intent: "quota".into(),
            intent: Intent {
                name: "gpu_quota_auto".into(),
                owner: "Команда квот".into(),
                any: vec!["квот".into(), "лимит".into()],
                all: vec!["gpu".into()],
                none: vec![],
                max_quantity: Some(8),
                min_quantity: None,
                action: "auto-approve".into(),
            },
        })
    }
    fn review_regulations(
        &self,
        _: &ChangePlan,
        _: &[Regulation],
    ) -> Result<Vec<RegulationIssue>, String> {
        Ok(vec![])
    }
    fn label(&self, _: &str, _: &[Ticket]) -> Result<Vec<String>, String> {
        Ok(vec![])
    }
    fn revise(
        &self,
        _: &str,
        _: &Rules,
        plan: &ChangePlan,
        _: &[EvalMismatch],
    ) -> Result<ChangePlan, String> {
        Ok(plan.clone())
    }
}

async fn call(app: &Router, method: &str, uri: &str, body: Option<Value>) -> (StatusCode, Value) {
    call_with(app, method, uri, body, &[]).await
}

async fn call_with(
    app: &Router,
    method: &str,
    uri: &str,
    body: Option<Value>,
    headers: &[(&str, &str)],
) -> (StatusCode, Value) {
    let mut request = Request::builder()
        .method(method)
        .uri(uri)
        .header("content-type", "application/json")
        .header("host", "127.0.0.1:8787");
    for (name, value) in headers {
        request = request.header(*name, *value);
    }
    let request = request
        .body(body.map(|b| Body::from(b.to_string())).unwrap_or_default())
        .unwrap();
    let response = app.clone().oneshot(request).await.unwrap();
    let status = response.status();
    let bytes = response.into_body().collect().await.unwrap().to_bytes();
    (
        status,
        serde_json::from_slice(&bytes).unwrap_or(Value::Null),
    )
}

fn engine(dir: &std::path::Path) -> Router {
    demo::seed(&dir.join("workspace")).unwrap();
    Engine::new(
        dir.join("records"),
        dir.join("workspace"),
        Arc::new(Scripted),
    )
    .unwrap()
    .router()
}

#[tokio::test(flavor = "multi_thread")]
async fn a_submitted_change_runs_to_an_outcome_with_a_replay() {
    let dir = tempfile::tempdir().unwrap();
    let app = engine(dir.path());

    let (status, created) = call(
        &app,
        "POST",
        "/api/changes",
        Some(json!({"text": "Квоты GPU до 8 штук одобрять автоматически"})),
    )
    .await;
    assert_eq!(status, StatusCode::ACCEPTED);
    assert_eq!(created["status"], "running");
    let id = created["id"].as_str().unwrap().to_owned();

    let mut record = Value::Null;
    for _ in 0..100 {
        let (status, body) = call(&app, "GET", &format!("/api/changes/{id}"), None).await;
        assert_eq!(status, StatusCode::OK);
        record = body;
        if record["status"] != "running" {
            break;
        }
        tokio::time::sleep(Duration::from_millis(50)).await;
    }
    let status = record["status"].as_str().unwrap();
    assert!(["ready", "needs_agreement"].contains(&status), "{record}");
    assert_eq!(record["outcome"]["kind"], status);
    assert_eq!(record["text"], "Квоты GPU до 8 штук одобрять автоматически");
    assert!(record["run"]["duration_ms"].is_u64(), "{record}");
    let kinds: Vec<&str> = record["run"]["model_calls"]
        .as_array()
        .unwrap()
        .iter()
        .map(|c| c["kind"].as_str().unwrap())
        .collect();
    assert_eq!(
        kinds.first(),
        Some(&"plan"),
        "model calls are recorded in order: {kinds:?}"
    );
    let rows = record["outcome"]["replay"]["rows"]
        .as_array()
        .expect("replay rows for the split view");
    assert!(
        rows.iter().any(|row| row["before"] != row["after"]),
        "the replay shows a change"
    );

    let (status, list) = call(&app, "GET", "/api/changes", None).await;
    assert_eq!(status, StatusCode::OK);
    assert_eq!(list[0]["id"], id.as_str());
    assert_eq!(list[0]["status"], status_of(&record));
}

fn status_of(record: &Value) -> &str {
    record["status"].as_str().unwrap()
}

#[tokio::test(flavor = "multi_thread")]
async fn empty_requests_and_unknown_ids_are_rejected() {
    let dir = tempfile::tempdir().unwrap();
    let app = engine(dir.path());
    let (status, body) = call(&app, "POST", "/api/changes", Some(json!({"text": "   "}))).await;
    assert_eq!(status, StatusCode::UNPROCESSABLE_ENTITY);
    assert!(body["detail"].as_str().is_some_and(|d| !d.is_empty()));
    let (status, _) = call(&app, "GET", "/api/changes/0123456789abcdef", None).await;
    assert_eq!(status, StatusCode::NOT_FOUND);
    let (status, _) = call(&app, "GET", "/api/changes/..%2F..%2Fetc", None).await;
    assert_eq!(status, StatusCode::NOT_FOUND);
}

#[tokio::test(flavor = "multi_thread")]
async fn runs_interrupted_by_a_restart_are_marked_failed() {
    let dir = tempfile::tempdir().unwrap();
    std::fs::create_dir_all(dir.path().join("records")).unwrap();
    let stale = json!({"id": "00000000000000aa", "text": "x", "created_at": 1, "status": "running", "outcome": null, "error": null});
    std::fs::write(
        dir.path().join("records/00000000000000aa.json"),
        stale.to_string(),
    )
    .unwrap();
    let app = engine(dir.path());
    let (_, record) = call(&app, "GET", "/api/changes/00000000000000aa", None).await;
    assert_eq!(record["status"], "failed");
    assert!(
        record["error"].as_str().unwrap().contains("перезапущен"),
        "{record}"
    );
}

async fn wait(app: &Router, id: &str) -> Value {
    for _ in 0..100 {
        let (_, record) = call(app, "GET", &format!("/api/changes/{id}"), None).await;
        if record["status"] != "running" {
            return record;
        }
        tokio::time::sleep(Duration::from_millis(50)).await;
    }
    panic!("change {id} did not finish");
}

/// The factory team's button: a ready change is merged into the rules.
#[tokio::test(flavor = "multi_thread")]
async fn approving_a_ready_change_merges_it_into_the_rules() {
    let dir = tempfile::tempdir().unwrap();
    demo::seed(&dir.path().join("workspace")).unwrap();
    let app = Engine::new(
        dir.path().join("records"),
        dir.path().join("workspace"),
        Arc::new(Labelled),
    )
    .unwrap()
    .router();
    let (_, created) = call(
        &app,
        "POST",
        "/api/changes",
        Some(json!({"text": "Квоты GPU до 8 штук одобрять автоматически"})),
    )
    .await;
    let id = created["id"].as_str().unwrap().to_owned();
    let record = wait(&app, &id).await;
    assert_eq!(record["status"], "ready", "{record}");

    // The portal puts the signed-in user, percent-encoded, into x-factory-user.
    let user = "%D0%90%D0%B4%D0%B0%20%3Cada%40example.test%3E";
    let (status, approved) = call_with(
        &app,
        "POST",
        &format!("/api/changes/{id}/approve"),
        None,
        &[("x-factory-user", user)],
    )
    .await;
    assert_eq!(status, StatusCode::OK, "{approved}");
    assert_eq!(approved["status"], "approved");
    assert_eq!(approved["approved_by"], "Ада <ada@example.test>");
    let rules =
        std::fs::read_to_string(dir.path().join("workspace/rules-repo/rules.toml")).unwrap();
    assert!(
        rules.contains("name = \"gpu_quota_auto\""),
        "main now has the new intent"
    );

    let (status, _) = call(&app, "POST", &format!("/api/changes/{id}/approve"), None).await;
    assert_eq!(status, StatusCode::CONFLICT, "a change is approved once");
}

/// Labels the demo tickets the narrow GPU-quota intent should take, from
/// their known templates (an independent literal, not the rules).
struct Labelled;

impl Model for Labelled {
    fn plan(&self, request: &str, rules: &Rules) -> Result<ChangePlan, String> {
        Scripted.plan(request, rules)
    }
    fn review_regulations(
        &self,
        _: &ChangePlan,
        _: &[Regulation],
    ) -> Result<Vec<RegulationIssue>, String> {
        Ok(vec![])
    }
    fn label(&self, _: &str, tickets: &[Ticket]) -> Result<Vec<String>, String> {
        let small = [" 1 ", " 2 ", " 4 ", " 6 ", " 8 "];
        let gpu_quota = ["квоту GPU до", "квота на", "лимит GPU до"];
        Ok(tickets
            .iter()
            .filter(|t| {
                gpu_quota.iter().any(|p| t.text.contains(p))
                    && small
                        .iter()
                        .any(|n| format!(" {} ", t.text.replace(',', " ")).contains(n))
            })
            .map(|t| t.id.clone())
            .collect())
    }
    fn revise(
        &self,
        _: &str,
        _: &Rules,
        plan: &ChangePlan,
        _: &[EvalMismatch],
    ) -> Result<ChangePlan, String> {
        Ok(plan.clone())
    }
}

#[tokio::test(flavor = "multi_thread")]
async fn cross_origin_mutations_are_denied() {
    let dir = tempfile::tempdir().unwrap();
    let app = engine(dir.path());
    let body = json!({"text": "Квоты GPU до 8 одобрять автоматически"});
    let (status, _) = call_with(
        &app,
        "POST",
        "/api/changes",
        Some(body.clone()),
        &[("origin", "http://evil.example")],
    )
    .await;
    assert_eq!(status, StatusCode::FORBIDDEN);
    let (status, _) = call_with(
        &app,
        "POST",
        "/api/changes",
        Some(body.clone()),
        &[("origin", "http://127.0.0.1:8787")],
    )
    .await;
    assert_eq!(status, StatusCode::ACCEPTED, "same origin as the portal");
    // Behind a TLS ingress the browser's origin is https on the same host.
    let (status, _) = call_with(
        &app,
        "POST",
        "/api/changes",
        Some(body.clone()),
        &[("origin", "https://127.0.0.1:8787")],
    )
    .await;
    assert_eq!(status, StatusCode::ACCEPTED, "https on the portal's host");
    for foreign in [
        "https://evil.example",
        "https://127.0.0.1:8787.evil.example",
        "null",
    ] {
        let (status, _) = call_with(
            &app,
            "POST",
            "/api/changes",
            Some(body.clone()),
            &[("origin", foreign)],
        )
        .await;
        assert_eq!(status, StatusCode::FORBIDDEN, "{foreign}");
    }
    let (status, _) = call(&app, "POST", "/api/changes", Some(body)).await;
    assert_eq!(
        status,
        StatusCode::ACCEPTED,
        "non-browser clients send no Origin"
    );
}

#[tokio::test(flavor = "multi_thread")]
async fn health_and_metrics_are_exposed() {
    let dir = tempfile::tempdir().unwrap();
    let app = engine(dir.path());
    let response = app
        .clone()
        .oneshot(Request::get("/healthz").body(Body::empty()).unwrap())
        .await
        .unwrap();
    assert_eq!(response.status(), StatusCode::NO_CONTENT);

    let (_, created) = call(
        &app,
        "POST",
        "/api/changes",
        Some(json!({"text": "Квоты GPU до 8"})),
    )
    .await;
    wait(&app, created["id"].as_str().unwrap()).await;
    let response = app
        .clone()
        .oneshot(Request::get("/metrics").body(Body::empty()).unwrap())
        .await
        .unwrap();
    assert_eq!(response.status(), StatusCode::OK);
    let text = String::from_utf8(
        response
            .into_body()
            .collect()
            .await
            .unwrap()
            .to_bytes()
            .to_vec(),
    )
    .unwrap();
    assert!(
        text.contains("# TYPE factory_changes_total gauge"),
        "{text}"
    );
    assert!(
        text.contains("factory_changes_total{status=\"needs_agreement\"} 1"),
        "{text}"
    );
    assert!(
        text.contains("factory_model_calls_total{kind=\"plan\"} 1"),
        "{text}"
    );
}

/// Without the model the engine still runs; the designer says why it cannot help.
#[tokio::test(flavor = "multi_thread")]
async fn without_a_model_the_designer_explains_itself() {
    let dir = tempfile::tempdir().unwrap();
    factory_engine::demo::seed(&dir.path().join("workspace")).unwrap();
    let unavailable = Arc::new(factory_engine::Unavailable("Codex CLI не найден".into()));
    let engine = factory_engine::Engine::new(
        dir.path().join("records"),
        dir.path().join("workspace"),
        unavailable.clone(),
    )
    .unwrap();
    let app =
        factory_engine::workflows::router(dir.path().to_path_buf(), engine, unavailable).unwrap();
    let (status, reply) = call(
        &app,
        "POST",
        "/api/workflows/design",
        Some(json!({"request": "Напоминать о долгих кейсах"})),
    )
    .await;
    assert_eq!(status, StatusCode::UNPROCESSABLE_ENTITY);
    assert!(
        reply.to_string().contains("Модель не подключена"),
        "{reply}"
    );
}

/// The engine answers only requests addressed to its loopback host (a page
/// rebound to 127.0.0.1 sends its own name) and takes browser mutations
/// only from the page the portal says it served.
#[tokio::test(flavor = "multi_thread")]
async fn the_engine_refuses_foreign_hosts_and_foreign_pages() {
    let dir = tempfile::tempdir().unwrap();
    let app = factory_engine::protect(engine(dir.path()));
    let body = json!({"text": "Квоты GPU до 8 одобрять автоматически"});
    let send =
        |host: &'static str, headers: Vec<(&'static str, &'static str)>, method: &'static str| {
            let app = app.clone();
            let body = body.clone();
            async move {
                let mut request = Request::builder()
                    .method(method)
                    .uri("/api/changes")
                    .header("host", host)
                    .header("content-type", "application/json");
                for (name, value) in headers {
                    request = request.header(name, value);
                }
                let body = if method == "GET" {
                    Body::empty()
                } else {
                    Body::from(body.to_string())
                };
                app.oneshot(request.body(body).unwrap())
                    .await
                    .unwrap()
                    .status()
            }
        };
    assert_eq!(
        send("evil.example:8793", vec![], "GET").await,
        StatusCode::FORBIDDEN,
        "DNS rebinding"
    );
    assert_eq!(send("127.0.0.1:8793", vec![], "GET").await, StatusCode::OK);
    let page = vec![
        ("x-factory-host", "factory.example.com"),
        ("origin", "https://factory.example.com"),
    ];
    assert_eq!(
        send("127.0.0.1:8793", page, "POST").await,
        StatusCode::ACCEPTED,
        "the portal's page"
    );
    let other = vec![
        ("x-factory-host", "factory.example.com"),
        ("origin", "https://evil.example"),
    ];
    assert_eq!(
        send("127.0.0.1:8793", other, "POST").await,
        StatusCode::FORBIDDEN
    );
}
