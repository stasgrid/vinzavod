//! W2: the workflow API with a real MCP client against a JSON-RPC MCP server
//! (initialize, tools/list, tools/call over Streamable HTTP, JSON responses).

use std::sync::{Arc, Mutex};

use axum::Router;
use axum::body::Body;
use axum::http::{Request, StatusCode};
use change_factory::{ChangePlan, EvalMismatch, Model, Regulation, RegulationIssue, Rules, Ticket};
use http_body_util::BodyExt;
use serde_json::{Value, json};
use tower::ServiceExt;

/// A tracker's MCP server: search_issues (read-only) and create_issue.
async fn tracker_mcp() -> (String, Arc<Mutex<Vec<Value>>>) {
    let calls = Arc::new(Mutex::new(Vec::new()));
    let seen = calls.clone();
    let app = Router::new().route(
        "/mcp",
        axum::routing::post(move |headers: axum::http::HeaderMap, axum::Json(request): axum::Json<Value>| {
            let seen = seen.clone();
            async move {
                assert_eq!(
                    headers.get("authorization").and_then(|v| v.to_str().ok()),
                    Some("Bearer tracker-key-123"),
                    "the registry's secret is sent"
                );
                let id = request["id"].clone();
                let reply = |result: Value| {
                    axum::response::Response::builder()
                        .header("content-type", "application/json")
                        .body(Body::from(json!({"jsonrpc": "2.0", "id": id, "result": result}).to_string()))
                        .unwrap()
                };
                match request["method"].as_str().unwrap_or("") {
                    "initialize" => reply(json!({
                        "protocolVersion": "2025-06-18", "capabilities": {"tools": {}},
                        "serverInfo": {"name": "tracker", "version": "1.0"}
                    })),
                    "tools/list" => reply(json!({"tools": [
                        {"name": "search_issues", "description": "Найти задачи",
                         "inputSchema": {"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]},
                         "annotations": {"readOnlyHint": true}},
                        {"name": "create_issue", "description": "Создать задачу",
                         "inputSchema": {"type": "object", "properties": {"title": {"type": "string"}}, "required": ["title"]}}
                    ]})),
                    "tools/call" => {
                        seen.lock().unwrap().push(request["params"].clone());
                        reply(json!({"content": [{"type": "text", "text": "OPS-42"}], "structuredContent": {"issue": "OPS-42"}}))
                    }
                    method if request.get("id").is_none() || method.starts_with("notifications/") => {
                        axum::response::Response::builder().status(StatusCode::ACCEPTED).body(Body::empty()).unwrap()
                    }
                    _ => axum::response::Response::builder()
                        .header("content-type", "application/json")
                        .body(Body::from(
                            json!({"jsonrpc": "2.0", "id": id, "error": {"code": -32601, "message": "Method not found"}}).to_string(),
                        ))
                        .unwrap(),
                }
            }
        }),
    );
    let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
    let url = format!("http://{}/mcp", listener.local_addr().unwrap());
    tokio::spawn(async move { axum::serve(listener, app).await.unwrap() });
    (url, calls)
}

/// Scripted designer: answers in order; records what it was asked.
#[derive(Default)]
struct Designer {
    asked: Mutex<Vec<Value>>,
}

impl factory_engine::workflows::Designer for Designer {
    fn draft(&self, _instructions: &str, input: Value) -> Result<Value, String> {
        let mut asked = self.asked.lock().unwrap();
        asked.push(input);
        let unguarded = json!({
            "id": "remind-slow-quota", "name": "Напоминание о долгих квотах", "trigger": {"kind": "webhook"}, "start": "slow",
            "nodes": [
                {"id": "slow", "kind": "condition", "rule": {"left": "{{ trigger.body.cycle_minutes }}", "op": "gt", "right": 100},
                 "then": "create", "else": null},
                {"id": "create", "kind": "mcp", "server": "tracker", "tool": "create_issue",
                 "arguments": {"title": "Долгий кейс {{ trigger.body.case_id }}"}, "next": null}
            ]
        });
        if asked.len() == 1 {
            return Ok(unguarded);
        }
        let mut fixed = unguarded;
        fixed["nodes"][0]["then"] = json!("ask");
        fixed["nodes"].as_array_mut().unwrap().push(
            json!({"id": "ask", "kind": "approval", "message": "Создать задачу по {{ trigger.body.case_id }}?", "then": "create", "else": null}),
        );
        // The designer anchors the workflow on the map: a real transition of
        // the log first, then a made-up one.
        let (from, to) = if asked.len() == 2 {
            ("Создан", "Решён")
        } else {
            ("Создан", "Выдумано")
        };
        fixed["anchor"] =
            json!({"log": "other-log", "place": {"kind": "transition", "from": from, "to": to}});
        Ok(fixed)
    }
}

struct Idle;
impl Model for Idle {
    fn plan(&self, _: &str, _: &Rules) -> Result<ChangePlan, String> {
        Err("not used".into())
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

async fn call(
    app: &Router,
    method: &str,
    uri: &str,
    body: Option<Value>,
    user: Option<&str>,
) -> (StatusCode, Value) {
    let mut request = Request::builder()
        .method(method)
        .uri(uri)
        .header("host", "127.0.0.1:8787");
    if let Some(user) = user {
        request = request.header("x-factory-user", user);
    }
    let request = match body {
        Some(body) => request
            .header("content-type", "application/json")
            .body(Body::from(body.to_string())),
        None => request.body(Body::empty()),
    }
    .unwrap();
    let response = app.clone().oneshot(request).await.unwrap();
    let status = response.status();
    let bytes = response.into_body().collect().await.unwrap().to_bytes();
    (
        status,
        serde_json::from_slice(&bytes).unwrap_or(Value::Null),
    )
}

const ADA: &str = "%D0%90%D0%B4%D0%B0"; // Ада

struct Setup {
    app: Router,
    designer: Arc<Designer>,
    mcp_calls: Arc<Mutex<Vec<Value>>>,
    dir: tempfile::TempDir,
}

async fn setup() -> Setup {
    let dir = tempfile::tempdir().unwrap();
    std::fs::create_dir_all(dir.path().join("workflows")).unwrap();
    let secrets = dir.path().join("workflows/secrets.env");
    std::fs::write(
        &secrets,
        "TRACKER_KEY=tracker-key-123\nCHAT_HOOK=http://127.0.0.1:9/hooks/chat-s3cret\n",
    )
    .unwrap();
    std::fs::set_permissions(
        &secrets,
        std::os::unix::fs::PermissionsExt::from_mode(0o600),
    )
    .unwrap();
    factory_engine::demo::seed(&dir.path().join("workspace")).unwrap();
    let engine = factory_engine::Engine::new(
        dir.path().join("records"),
        dir.path().join("workspace"),
        Arc::new(Idle),
    )
    .unwrap();
    let designer = Arc::new(Designer::default());
    let app = engine
        .clone()
        .router()
        .merge(factory_engine::process::router(dir.path().to_path_buf()).unwrap())
        .merge(
            // The fake tracker listens on loopback.
            factory_engine::workflows::router_with_egress(
                dir.path().to_path_buf(),
                engine,
                designer.clone(),
                factory_engine::egress::Egress::AllowLoopback,
            )
            .unwrap(),
        );
    let (url, mcp_calls) = tracker_mcp().await;
    let (status, server) = call(
        &app,
        "POST",
        "/api/workflows/servers",
        Some(json!({"name": "tracker", "url": url, "secret": "TRACKER_KEY", "owner": "ITSM"})),
        None,
    )
    .await;
    assert_eq!(status, StatusCode::CREATED, "{server}");
    Setup {
        app,
        designer,
        mcp_calls,
        dir,
    }
}

fn guarded() -> Value {
    json!({
        "id": "insight-to-ticket", "name": "Задача по находке", "trigger": {"kind": "webhook"}, "start": "find",
        "nodes": [
            {"id": "find", "kind": "mcp", "server": "tracker", "tool": "search_issues",
             "arguments": {"query": "{{ trigger.body.topic }}"}, "next": "ask"},
            {"id": "ask", "kind": "approval", "message": "Создать задачу «{{ trigger.body.topic }}»?", "then": "create", "else": null},
            {"id": "create", "kind": "mcp", "server": "tracker", "tool": "create_issue",
             "arguments": {"title": "{{ trigger.body.topic }}"}, "next": "tell"},
            {"id": "tell", "kind": "set", "fields": {"issue": "{{ nodes.create.issue }}", "hook": "{{ secrets.CHAT_HOOK }}"}, "next": null}
        ]
    })
}

#[tokio::test(flavor = "multi_thread")]
async fn the_catalog_comes_from_the_servers_and_changing_tools_need_permission() {
    let s = setup().await;
    let (status, refreshed) = call(
        &s.app,
        "POST",
        "/api/workflows/servers/tracker/refresh",
        None,
        None,
    )
    .await;
    assert_eq!(status, StatusCode::OK, "{refreshed}");
    let (_, catalog) = call(&s.app, "GET", "/api/workflows/catalog", None, None).await;
    let tools: Vec<(String, bool)> = catalog
        .as_array()
        .unwrap()
        .iter()
        .map(|t| {
            (
                t["tool"].as_str().unwrap().to_owned(),
                t["writes"].as_bool().unwrap(),
            )
        })
        .collect();
    assert_eq!(
        tools,
        vec![("search_issues".to_owned(), false)],
        "changing tools wait for an explicit permission"
    );
    let (status, _) = call(
        &s.app,
        "POST",
        "/api/workflows/servers/tracker/tools/create_issue",
        Some(json!({"allowed": true})),
        Some(ADA),
    )
    .await;
    assert_eq!(status, StatusCode::OK);
    let (_, catalog) = call(&s.app, "GET", "/api/workflows/catalog", None, None).await;
    let created = catalog
        .as_array()
        .unwrap()
        .iter()
        .find(|t| t["tool"] == "create_issue")
        .expect("now allowed")
        .clone();
    assert_eq!(
        created["writes"], true,
        "no readOnlyHint: treated as changing"
    );
    let (_, servers) = call(&s.app, "GET", "/api/workflows/servers", None, None).await;
    assert!(
        !servers.to_string().contains("tracker-key-123"),
        "secret values never leave the engine"
    );
    let (_, names) = call(&s.app, "GET", "/api/workflows/secrets", None, None).await;
    assert_eq!(names, json!(["CHAT_HOOK", "TRACKER_KEY"]), "names only");
}

#[tokio::test(flavor = "multi_thread")]
async fn a_saved_workflow_runs_from_its_webhook_through_an_approval_to_the_tool() {
    let s = setup().await;
    call(
        &s.app,
        "POST",
        "/api/workflows/servers/tracker/refresh",
        None,
        None,
    )
    .await;
    call(
        &s.app,
        "POST",
        "/api/workflows/servers/tracker/tools/create_issue",
        Some(json!({"allowed": true})),
        Some(ADA),
    )
    .await;

    let mut unguarded = guarded();
    unguarded["start"] = json!("create");
    let (status, refused) = call(
        &s.app,
        "PUT",
        "/api/workflows/insight-to-ticket",
        Some(unguarded),
        Some(ADA),
    )
    .await;
    assert_eq!(status, StatusCode::UNPROCESSABLE_ENTITY);
    assert!(refused.to_string().contains("согласования"), "{refused}");

    let (status, saved) = call(
        &s.app,
        "PUT",
        "/api/workflows/insight-to-ticket",
        Some(guarded()),
        Some(ADA),
    )
    .await;
    assert_eq!(status, StatusCode::OK, "{saved}");
    let hook = saved["webhook"].as_str().unwrap().to_owned();
    assert!(hook.starts_with("/hooks/insight-to-ticket/"), "{hook}");
    let (_, shown) = call(
        &s.app,
        "GET",
        "/api/workflows/insight-to-ticket",
        None,
        None,
    )
    .await;
    assert_eq!(
        shown["history"][0]["author"], "Ада",
        "every save is a commit with its author"
    );

    let (status, _) = call(
        &s.app,
        "POST",
        "/hooks/insight-to-ticket/wrong-token",
        Some(json!({"topic": "x"})),
        None,
    )
    .await;
    assert_eq!(status, StatusCode::NOT_FOUND);
    let (status, started) = call(
        &s.app,
        "POST",
        &hook,
        Some(json!({"topic": "Ускорить проверку лимитов"})),
        None,
    )
    .await;
    assert_eq!(status, StatusCode::ACCEPTED, "{started}");
    assert_eq!(started["status"], "waiting_approval");
    let execution = started["id"].as_str().unwrap().to_owned();
    assert_eq!(
        s.mcp_calls.lock().unwrap().len(),
        1,
        "only the search so far"
    );

    let (status, done) = call(
        &s.app,
        "POST",
        &format!("/api/workflows/executions/{execution}/decision"),
        Some(json!({"approved": true})),
        Some(ADA),
    )
    .await;
    assert_eq!(status, StatusCode::OK, "{done}");
    assert_eq!(done["status"], "succeeded", "{done}");
    assert_eq!(done["outputs"]["ask"]["by"], "Ада");
    assert_eq!(done["outputs"]["tell"]["issue"], "OPS-42");
    let record = done.to_string();
    assert!(
        !record.contains("chat-s3cret") && !record.contains("tracker-key-123"),
        "{record}"
    );
    let calls = s.mcp_calls.lock().unwrap().clone();
    assert_eq!(calls[1]["name"], "create_issue");
    assert_eq!(
        calls[1]["arguments"],
        json!({"title": "Ускорить проверку лимитов"})
    );

    let (_, list) = call(
        &s.app,
        "GET",
        "/api/workflows/insight-to-ticket/executions",
        None,
        None,
    )
    .await;
    assert_eq!(list[0]["id"], execution.as_str());
    drop(s.dir);
}

#[tokio::test(flavor = "multi_thread")]
async fn executions_become_an_event_log_for_process_mining() {
    let s = setup().await;
    call(
        &s.app,
        "POST",
        "/api/workflows/servers/tracker/refresh",
        None,
        None,
    )
    .await;
    let manual = json!({
        "id": "lookup", "name": "Поиск", "trigger": {"kind": "manual"}, "start": "find",
        "nodes": [{"id": "find", "kind": "mcp", "server": "tracker", "tool": "search_issues",
                   "arguments": {"query": "{{ trigger.q }}"}, "next": null}]
    });
    call(
        &s.app,
        "PUT",
        "/api/workflows/lookup",
        Some(manual),
        Some(ADA),
    )
    .await;
    for q in ["a", "b", "c"] {
        let (status, run) = call(
            &s.app,
            "POST",
            "/api/workflows/lookup/run",
            Some(json!({"input": {"q": q}})),
            Some(ADA),
        )
        .await;
        assert_eq!(status, StatusCode::OK, "{run}");
        assert_eq!(run["status"], "succeeded");
    }
    let (status, log) = call(
        &s.app,
        "POST",
        "/api/workflows/lookup/process-log",
        None,
        None,
    )
    .await;
    assert_eq!(status, StatusCode::CREATED, "{log}");
    assert_eq!(
        (log["cases"].as_u64(), log["events"].as_u64()),
        (Some(3), Some(3))
    );
    let (_, overview) = call(
        &s.app,
        "GET",
        &format!("/api/process/logs/{}/overview", log["id"].as_str().unwrap()),
        None,
        None,
    )
    .await;
    assert_eq!(overview["variants"][0]["cases"], 3);
}

#[test]
fn schedules_are_due_after_their_interval() {
    use factory_engine::workflows::schedule_due;
    assert!(schedule_due(15, None, 1_000_000));
    assert!(!schedule_due(15, Some(1_000_000), 1_000_000 + 14 * 60_000));
    assert!(schedule_due(15, Some(1_000_000), 1_000_000 + 15 * 60_000));
}

/// Automation in words: the model drafts, the center's rules check, errors
/// go back for a fix; with a log, the draft is dry-run on its cases.
#[tokio::test(flavor = "multi_thread")]
async fn a_request_in_words_becomes_a_checked_workflow_tried_on_a_log() {
    let s = setup().await;
    call(
        &s.app,
        "POST",
        "/api/workflows/servers/tracker/refresh",
        None,
        None,
    )
    .await;
    call(
        &s.app,
        "POST",
        "/api/workflows/servers/tracker/tools/create_issue",
        Some(json!({"allowed": true})),
        Some(ADA),
    )
    .await;
    let csv = "case,activity,time,team\nA,Создан,2026-11-02T09:00:00Z,L1\nA,Решён,2026-11-02T09:30:00Z,L1\n\
               B,Создан,2026-11-02T09:00:00Z,L1\nB,Решён,2026-11-02T12:00:00Z,Квоты\n";
    let upload =
        "/api/process/logs?name=q&case=case&activity=activity&timestamp=time&resource=team";
    let request = Request::builder()
        .method("POST")
        .uri(upload)
        .header("host", "127.0.0.1:8787")
        .header("content-type", "text/csv")
        .body(Body::from(csv))
        .unwrap();
    let response = s.app.clone().oneshot(request).await.unwrap();
    let log: Value =
        serde_json::from_slice(&response.into_body().collect().await.unwrap().to_bytes()).unwrap();

    let body = json!({"request": "Если кейс идёт дольше 100 минут — создать задачу в трекере", "log": log["id"]});
    let (status, design) = call(
        &s.app,
        "POST",
        "/api/workflows/design",
        Some(body),
        Some(ADA),
    )
    .await;
    assert_eq!(status, StatusCode::OK, "{design}");
    assert_eq!(
        design["attempts"], 2,
        "the first draft broke the approval rule and was fixed"
    );
    assert!(
        design["workflow"]["nodes"]
            .as_array()
            .unwrap()
            .iter()
            .any(|n| n["kind"] == "approval")
    );
    // B ran 180 min, A 30 min: only B reaches the approval
    assert_eq!(design["simulation"]["triggered_cases"], json!(["B"]));
    assert_eq!(design["simulation"]["approvals"], 1);
    assert!(
        design["trigger_fields"]
            .as_array()
            .unwrap()
            .iter()
            .any(|f| f == "cycle_minutes")
    );
    // Anchored to the log the user chose, at a place that exists there.
    assert_eq!(design["workflow"]["anchor"]["log"], log["id"]);
    assert_eq!(design["workflow"]["anchor"]["place"]["to"], "Решён");
    let asked = s.designer.asked.lock().unwrap()[0].clone();
    assert!(
        asked["process"]["activities"]
            .as_array()
            .unwrap()
            .iter()
            .any(|a| a == "Решён"),
        "the designer sees the steps of the process: {asked}"
    );

    let body = json!({"request": "То же самое ещё раз", "log": log["id"]});
    let (status, design) = call(
        &s.app,
        "POST",
        "/api/workflows/design",
        Some(body),
        Some(ADA),
    )
    .await;
    assert_eq!(status, StatusCode::OK, "{design}");
    assert!(
        design["workflow"].get("anchor").is_none(),
        "a place missing from the log is dropped"
    );
}

/// With the production egress policy a workflow cannot reach the engine
/// itself (which trusts the portal's user header on loopback), other local
/// services or cloud metadata, and loopback MCP servers cannot be registered.
#[tokio::test(flavor = "multi_thread")]
async fn workflows_cannot_reach_local_services_or_metadata() {
    let dir = tempfile::tempdir().unwrap();
    factory_engine::demo::seed(&dir.path().join("workspace")).unwrap();
    let engine = factory_engine::Engine::new(
        dir.path().join("records"),
        dir.path().join("workspace"),
        Arc::new(Idle),
    )
    .unwrap();
    let app = factory_engine::workflows::router_with_egress(
        dir.path().to_path_buf(),
        engine,
        Arc::new(Designer::default()),
        factory_engine::egress::Egress::Strict,
    )
    .unwrap();
    let hits = Arc::new(Mutex::new(0));
    let seen = hits.clone();
    let local = Router::new().fallback(move || {
        let seen = seen.clone();
        async move {
            *seen.lock().unwrap() += 1;
            "ok"
        }
    });
    let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
    let port = listener.local_addr().unwrap().port();
    tokio::spawn(async move { axum::serve(listener, local).await.unwrap() });

    for (id, url) in [
        ("to-engine", format!("http://127.0.0.1:{port}/api/mcp/keys")),
        ("to-localhost", format!("http://localhost:{port}/")),
        (
            "to-metadata",
            "http://169.254.169.254/latest/meta-data/".to_owned(),
        ),
    ] {
        let workflow = json!({"id": id, "name": id, "trigger": {"kind": "manual"}, "start": "call",
            "nodes": [{"id": "call", "kind": "http", "method": "POST", "url": url,
                       "headers": {"x-factory-user": "Admin"}, "next": null}]});
        let (status, saved) = call(
            &app,
            "PUT",
            &format!("/api/workflows/{id}"),
            Some(workflow),
            Some(ADA),
        )
        .await;
        assert_eq!(status, StatusCode::OK, "{saved}");
        let (_, run) = call(
            &app,
            "POST",
            &format!("/api/workflows/{id}/run"),
            Some(json!({"input": {}})),
            Some(ADA),
        )
        .await;
        assert_eq!(run["status"], "failed", "{run}");
        assert!(run.to_string().contains("запрещён"), "{run}");
    }
    assert_eq!(
        *hits.lock().unwrap(),
        0,
        "nothing reached the local service"
    );

    let (status, reply) = call(
        &app,
        "POST",
        "/api/workflows/servers",
        Some(json!({"name": "local", "url": format!("http://127.0.0.1:{port}/mcp")})),
        Some(ADA),
    )
    .await;
    assert_eq!(status, StatusCode::UNPROCESSABLE_ENTITY, "{reply}");
}

/// Executions are kept for a retention period; those still waiting for a
/// human decision are kept whatever their age.
#[test]
fn old_executions_are_pruned_but_waiting_ones_are_kept() {
    let dir = tempfile::tempdir().unwrap();
    let executions = dir.path().join("workflows/executions");
    std::fs::create_dir_all(&executions).unwrap();
    let now = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .unwrap()
        .as_millis() as u64;
    let day = 24 * 3_600_000u64;
    let write = |id: &str, status: &str, age_days: u64| {
        let execution = json!({"id": id, "workflow": "w", "status": status, "trigger": {}, "steps": [], "outputs": {},
            "waiting": null, "approval_message": null, "error": null, "started_ms": now - age_days * day, "finished_ms": null});
        std::fs::write(executions.join(format!("{id}.json")), execution.to_string()).unwrap();
    };
    write("00000000000000a1", "succeeded", 120);
    write("00000000000000a2", "failed", 91);
    write("00000000000000a3", "waiting_approval", 400);
    write("00000000000000a4", "succeeded", 10);
    write("00000000000000a5", "waiting_timer", 120);
    let removed = factory_engine::workflows::prune_executions(dir.path(), 90, now);
    assert_eq!(removed, 2);
    let mut left: Vec<String> = std::fs::read_dir(&executions)
        .unwrap()
        .map(|e| e.unwrap().file_name().to_string_lossy().into_owned())
        .collect();
    left.sort();
    assert_eq!(
        left,
        [
            "00000000000000a3.json",
            "00000000000000a4.json",
            "00000000000000a5.json"
        ],
        "waiting runs stay"
    );
}

#[test]
fn daily_schedules_run_once_a_day_after_their_time() {
    use factory_engine::workflows::daily_due;
    // 2026-11-26 is a Thursday; 06:30 UTC is 09:30 in Moscow.
    let at = |s: &str| s.parse::<jiff::Timestamp>().unwrap().as_millisecond() as u64;
    let msk = 180;
    assert!(
        !daily_due("09:30", false, msk, None, at("2026-11-26T06:29:00Z")),
        "not yet"
    );
    assert!(daily_due(
        "09:30",
        false,
        msk,
        None,
        at("2026-11-26T06:31:00Z")
    ));
    assert!(
        !daily_due(
            "09:30",
            false,
            msk,
            Some(at("2026-11-26T06:31:00Z")),
            at("2026-11-26T08:00:00Z")
        ),
        "once a day"
    );
    assert!(
        daily_due(
            "09:30",
            false,
            msk,
            Some(at("2026-11-26T06:31:00Z")),
            at("2026-11-27T06:31:00Z")
        ),
        "next day"
    );
    // Saturday: skipped when weekdays only.
    assert!(!daily_due(
        "09:30",
        true,
        msk,
        None,
        at("2026-11-28T07:00:00Z")
    ));
    assert!(daily_due(
        "09:30",
        false,
        msk,
        None,
        at("2026-11-28T07:00:00Z")
    ));
    // Late in the Moscow evening is already the next day in local time.
    assert!(daily_due(
        "00:10",
        false,
        msk,
        Some(at("2026-11-25T21:20:00Z")),
        at("2026-11-26T21:15:00Z")
    ));
}

async fn hook_of(s: &Setup, workflow: Value) -> String {
    let id = workflow["id"].as_str().unwrap().to_owned();
    let (status, saved) = call(
        &s.app,
        "PUT",
        &format!("/api/workflows/{id}"),
        Some(workflow),
        Some(ADA),
    )
    .await;
    assert_eq!(status, StatusCode::OK, "{saved}");
    saved["webhook"].as_str().unwrap().to_owned()
}

/// Production controls of automations: pause, deduplication of repeated
/// events, durable waits woken by the scheduler, and re-runs.
#[tokio::test(flavor = "multi_thread")]
async fn automations_pause_deduplicate_wait_and_rerun() {
    let s = setup().await;
    let hook = hook_of(&s, json!({"id": "sla-watch", "name": "SLA", "start": "pause",
        "trigger": {"kind": "webhook", "dedupe_key": "{{ trigger.body.case_id }}", "dedupe_hours": 24},
        "nodes": [
            {"id": "pause", "kind": "wait", "minutes": 120, "next": "mark"},
            {"id": "mark", "kind": "set", "fields": {"case": "{{ trigger.body.case_id }}"}, "next": null}
        ]})).await;

    let (status, first) = call(&s.app, "POST", &hook, Some(json!({"case_id": "T1"})), None).await;
    assert_eq!(status, StatusCode::ACCEPTED, "{first}");
    assert_eq!(first["status"], "waiting_timer");
    let (status, again) = call(&s.app, "POST", &hook, Some(json!({"case_id": "T1"})), None).await;
    assert_eq!(status, StatusCode::OK, "{again}");
    assert_eq!(again["duplicate"], true);
    assert_eq!(again["id"], first["id"]);
    let (status, other) = call(&s.app, "POST", &hook, Some(json!({"case_id": "T2"})), None).await;
    assert_eq!(status, StatusCode::ACCEPTED, "{other}");

    // The scheduler wakes the run once its time has come.
    let path = s.dir.path().join(format!(
        "workflows/executions/{}.json",
        first["id"].as_str().unwrap()
    ));
    let mut stored: Value = serde_json::from_slice(&std::fs::read(&path).unwrap()).unwrap();
    stored["resume_at_ms"] = json!(1);
    std::fs::write(&path, stored.to_string()).unwrap();
    let engine = factory_engine::Engine::new(
        s.dir.path().join("records"),
        s.dir.path().join("workspace"),
        Arc::new(Idle),
    )
    .unwrap();
    let root = s.dir.path().to_path_buf();
    run_schedules_now(root, engine).await;
    let (_, woken) = call(
        &s.app,
        "GET",
        &format!(
            "/api/workflows/executions/{}",
            first["id"].as_str().unwrap()
        ),
        None,
        None,
    )
    .await;
    assert_eq!(woken["status"], "succeeded", "{woken}");
    assert_eq!(woken["outputs"]["mark"]["case"], "T1");
    let (_, still) = call(
        &s.app,
        "GET",
        &format!(
            "/api/workflows/executions/{}",
            other["id"].as_str().unwrap()
        ),
        None,
        None,
    )
    .await;
    assert_eq!(still["status"], "waiting_timer", "its time has not come");

    // Re-run with the same input.
    let (status, rerun) = call(
        &s.app,
        "POST",
        &format!(
            "/api/workflows/executions/{}/rerun",
            first["id"].as_str().unwrap()
        ),
        None,
        Some(ADA),
    )
    .await;
    assert_eq!(status, StatusCode::OK, "{rerun}");
    assert_eq!(rerun["rerun_of"], first["id"]);
    assert_eq!(rerun["trigger"]["body"]["case_id"], "T1");

    // A paused workflow ignores its webhook and manual runs.
    let (status, paused) = call(
        &s.app,
        "POST",
        "/api/workflows/sla-watch/enabled",
        Some(json!({"enabled": false})),
        Some(ADA),
    )
    .await;
    assert_eq!(status, StatusCode::OK, "{paused}");
    assert_eq!(paused["workflow"]["disabled"], true);
    let (status, _) = call(&s.app, "POST", &hook, Some(json!({"case_id": "T3"})), None).await;
    assert_eq!(status, StatusCode::LOCKED);
    let (status, _) = call(
        &s.app,
        "POST",
        "/api/workflows/sla-watch/run",
        Some(json!({"input": {}})),
        Some(ADA),
    )
    .await;
    assert_eq!(status, StatusCode::LOCKED);
    let (_, listed) = call(&s.app, "GET", "/api/workflows", None, None).await;
    assert_eq!(
        listed
            .as_array()
            .unwrap()
            .iter()
            .find(|w| w["id"] == "sla-watch")
            .unwrap()["disabled"],
        true
    );
    call(
        &s.app,
        "POST",
        "/api/workflows/sla-watch/enabled",
        Some(json!({"enabled": true})),
        Some(ADA),
    )
    .await;
    let (status, _) = call(&s.app, "POST", &hook, Some(json!({"case_id": "T3"})), None).await;
    assert_eq!(status, StatusCode::ACCEPTED);
}

/// A designer that refines what it is given: adds a two-hour wait before the
/// first node and renames the workflow (and tries to change its id).
struct Refiner;

impl factory_engine::workflows::Designer for Refiner {
    fn draft(&self, _: &str, input: Value) -> Result<Value, String> {
        let mut current = input["current_workflow"].clone();
        assert!(
            current.is_object(),
            "the designer gets the workflow to refine: {input}"
        );
        let first = current["start"].clone();
        current["nodes"].as_array_mut().unwrap().insert(
            0,
            json!({"id": "later", "kind": "wait", "minutes": 120, "next": first}),
        );
        current["start"] = json!("later");
        current["name"] = json!("Напоминание через 2 часа");
        current["id"] = json!("hijacked");
        current["anchor"] = Value::Null;
        Ok(current)
    }
}

/// People refine an automation in words: the center keeps its identity and
/// place on the map, checks it, tries it on history and shows what changed.
#[tokio::test(flavor = "multi_thread")]
async fn an_automation_is_refined_in_words() {
    let dir = tempfile::tempdir().unwrap();
    factory_engine::demo::seed(&dir.path().join("workspace")).unwrap();
    let engine = factory_engine::Engine::new(
        dir.path().join("records"),
        dir.path().join("workspace"),
        Arc::new(Idle),
    )
    .unwrap();
    let app = engine
        .clone()
        .router()
        .merge(factory_engine::process::router(dir.path().to_path_buf()).unwrap())
        .merge(
            factory_engine::workflows::router_with_egress(
                dir.path().to_path_buf(),
                engine,
                Arc::new(Refiner),
                factory_engine::egress::Egress::Strict,
            )
            .unwrap(),
        );
    let csv = "case,activity,time,team\nA,Создан,2026-11-02T09:00:00Z,L1\nA,Решён,2026-11-02T09:30:00Z,L1\nA,Решён,2026-11-02T10:00:00Z,L1\n\
               B,Создан,2026-11-02T09:00:00Z,L1\nB,Решён,2026-11-02T12:00:00Z,Квоты\n";
    let request = Request::builder()
        .method("POST")
        .uri("/api/process/logs?name=r&case=case&activity=activity&timestamp=time&resource=team")
        .header("host", "127.0.0.1:8787")
        .header("content-type", "text/csv")
        .body(Body::from(csv))
        .unwrap();
    let response = app.clone().oneshot(request).await.unwrap();
    let log: Value =
        serde_json::from_slice(&response.into_body().collect().await.unwrap().to_bytes()).unwrap();
    let log = log["id"].as_str().unwrap();
    let base = json!({"id": "repeat-watch", "name": "Повтор «Решён»", "trigger": {"kind": "webhook"}, "start": "check",
    "template": "repeat-signal",
    "anchor": {"log": log, "place": {"kind": "activity", "activity": "Решён"}},
    "nodes": [
        {"id": "check", "kind": "condition", "rule": {"left": "{{ trigger.body.repeat_count }}", "op": "gt", "right": 1}, "then": "mark", "else": null},
        {"id": "mark", "kind": "notify", "url": "{{ secrets.NOTIFY_HOOK }}", "text": "Повтор в {{ trigger.body.case_id }}", "next": null}
    ]});
    let (status, refined) = call(
        &app,
        "POST",
        "/api/workflows/design",
        Some(json!({"request": "Напоминать не сразу, а через 2 часа", "base": base})),
        Some(ADA),
    )
    .await;
    assert_eq!(status, StatusCode::OK, "{refined}");
    let workflow = &refined["workflow"];
    assert_eq!(
        workflow["id"], "repeat-watch",
        "the identity is the center's"
    );
    assert_eq!(
        workflow["anchor"], base["anchor"],
        "so is the place on the map"
    );
    assert_eq!(workflow["template"], "repeat-signal");
    assert_eq!(workflow["start"], "later");
    assert_eq!(refined["changes"]["added"], json!(["later"]));
    assert_eq!(refined["changes"]["removed"], json!([]));
    assert_eq!(refined["changes"]["renamed"], true);
    // Tried on the anchor's log with the place's fields: A repeats «Решён».
    assert_eq!(refined["simulation"]["triggered_cases"], json!(["A"]));
}

/// One scheduler tick now, waiting for the runs it started.
async fn run_schedules_now(root: std::path::PathBuf, engine: Arc<factory_engine::Engine>) {
    let now = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .unwrap()
        .as_millis() as u64;
    let started = tokio::task::spawn_blocking(move || {
        factory_engine::workflows::run_schedules(
            &root,
            engine,
            factory_engine::egress::Egress::AllowLoopback,
            now,
        )
    })
    .await
    .unwrap();
    for run in started {
        tokio::task::spawn_blocking(move || run.join().unwrap())
            .await
            .unwrap();
    }
}

/// Only scheduled runs count: a manual test run does not cancel the day's
/// run, and the next tick does not start it twice.
#[tokio::test(flavor = "multi_thread")]
async fn manual_runs_do_not_cancel_daily_schedules() {
    let s = setup().await;
    let daily = json!({"id": "morning", "name": "Утренняя сводка", "trigger": {"kind": "daily", "at": "00:00", "utc_offset_minutes": 0},
        "start": "n", "nodes": [{"id": "n", "kind": "set", "fields": {"ok": true}, "next": null}]});
    let (status, _) = call(
        &s.app,
        "PUT",
        "/api/workflows/morning",
        Some(daily),
        Some(ADA),
    )
    .await;
    assert_eq!(status, StatusCode::OK);
    call(
        &s.app,
        "POST",
        "/api/workflows/morning/run",
        Some(json!({"input": {}})),
        Some(ADA),
    )
    .await;
    let engine = || {
        factory_engine::Engine::new(
            s.dir.path().join("records"),
            s.dir.path().join("workspace"),
            Arc::new(Idle),
        )
        .unwrap()
    };
    run_schedules_now(s.dir.path().to_path_buf(), engine()).await;
    run_schedules_now(s.dir.path().to_path_buf(), engine()).await;
    let (_, runs) = call(
        &s.app,
        "GET",
        "/api/workflows/morning/executions",
        None,
        None,
    )
    .await;
    let runs = runs.as_array().unwrap();
    assert_eq!(
        runs.len(),
        2,
        "the manual run and one scheduled run: {runs:?}"
    );
}
