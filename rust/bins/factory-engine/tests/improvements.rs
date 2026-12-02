//! P9: the improvement loop over HTTP: insights with recommendations,
//! improvement tasks with a baseline, approval with audit, dispatch to the
//! change factory or the software factory, and the measured effect.

use std::sync::{Arc, Mutex};

use axum::Router;
use axum::body::Body;
use axum::http::{Request, StatusCode};
use change_factory::{
    ChangePlan, EvalMismatch, Intent, Model, Regulation, RegulationIssue, Rules, Ticket,
};
use http_body_util::BodyExt;
use serde_json::{Value, json};
use tower::ServiceExt;

/// 10 tickets: T1, T2 reassigned to Capacity; T3 reopened; 120 min waits.
fn tickets(reassigned: bool) -> String {
    let mut csv = String::from("case,activity,time,team\n");
    for i in 1..=10 {
        let day = if i <= 5 { 2 } else { 10 };
        let at = |m: i64| format!("2026-11-{day:02}T{:02}:{:02}:00Z", 9 + m / 60, m % 60);
        csv += &format!(
            "T{i},Создан,{},L1\nT{i},Направлен,{},Квоты\n",
            at(0),
            at(10)
        );
        if reassigned && i <= 2 {
            csv += &format!(
                "T{i},Переназначен,{},Capacity\nT{i},Решён,{},Capacity\n",
                at(40),
                at(130)
            );
        } else {
            csv += &format!("T{i},Решён,{},Квоты\n", at(130));
        }
        if i == 3 {
            csv += &format!(
                "T{i},Переоткрыт,{},L1\nT{i},Решён,{},Квоты\n",
                at(200),
                at(260)
            );
        }
    }
    csv
}

const REGULATION: &str = r#"<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL" id="d" targetNamespace="x">
  <bpmn:process id="p" name="Регламент">
    <bpmn:laneSet id="ls">
      <bpmn:lane id="l1" name="L1"><bpmn:flowNodeRef>a</bpmn:flowNodeRef></bpmn:lane>
      <bpmn:lane id="l2" name="Квоты"><bpmn:flowNodeRef>b</bpmn:flowNodeRef><bpmn:flowNodeRef>c</bpmn:flowNodeRef></bpmn:lane>
    </bpmn:laneSet>
    <bpmn:startEvent id="s" /><bpmn:task id="a" name="Создан" /><bpmn:task id="b" name="Направлен" />
    <bpmn:task id="c" name="Решён" /><bpmn:endEvent id="e" />
    <bpmn:sequenceFlow id="1" sourceRef="s" targetRef="a" /><bpmn:sequenceFlow id="2" sourceRef="a" targetRef="b" />
    <bpmn:sequenceFlow id="3" sourceRef="b" targetRef="c" /><bpmn:sequenceFlow id="4" sourceRef="c" targetRef="e" />
  </bpmn:process>
</bpmn:definitions>"#;

struct Scripted;

impl Model for Scripted {
    fn plan(&self, _: &str, _: &Rules) -> Result<ChangePlan, String> {
        Ok(ChangePlan {
            understanding: "запросы на квоту для capacity".into(),
            mechanism: "новый интент".into(),
            source_intent: "quota".into(),
            intent: Intent {
                name: "capacity_route".into(),
                owner: "Смирнова Е., команда квот".into(),
                any: vec!["gpu".into()],
                all: vec!["квот".into()],
                none: vec![],
                max_quantity: None,
                min_quantity: None,
                action: "queue:capacity".into(),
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

/// A stand-in for the Python software factory: records POST /api/tasks.
async fn software_factory() -> (String, Arc<Mutex<Vec<Value>>>) {
    let seen = Arc::new(Mutex::new(Vec::new()));
    let log = seen.clone();
    let app = Router::new().route(
        "/api/tasks",
        axum::routing::post(move |axum::Json(body): axum::Json<Value>| {
            let log = log.clone();
            async move {
                log.lock().unwrap().push(body);
                (
                    StatusCode::CREATED,
                    axum::Json(json!({"id": "f00dfeed0001", "status": "draft"})),
                )
            }
        }),
    );
    let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
    let address = format!("http://{}", listener.local_addr().unwrap());
    tokio::spawn(async move { axum::serve(listener, app).await.unwrap() });
    (address, seen)
}

async fn call(
    app: &Router,
    method: &str,
    uri: &str,
    body: Option<(&str, String)>,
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
        Some((content_type, text)) => request
            .header("content-type", content_type)
            .body(Body::from(text)),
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

struct NoDesigner;

impl factory_engine::workflows::Designer for NoDesigner {
    fn draft(&self, _: &str, _: Value) -> Result<Value, String> {
        Err("не используется".into())
    }
}

struct Setup {
    app: Router,
    log: String,
    model: String,
    python: Arc<Mutex<Vec<Value>>>,
    _dir: tempfile::TempDir,
}

async fn setup() -> Setup {
    let dir = tempfile::tempdir().unwrap();
    factory_engine::demo::seed(&dir.path().join("workspace")).unwrap();
    let engine = factory_engine::Engine::new(
        dir.path().join("records"),
        dir.path().join("workspace"),
        Arc::new(Scripted),
    )
    .unwrap();
    let (python_url, python) = software_factory().await;
    let app = engine
        .clone()
        .router()
        .merge(factory_engine::process::router(dir.path().to_path_buf()).unwrap())
        .merge(
            factory_engine::improvements::router(
                dir.path().to_path_buf(),
                engine.clone(),
                Some(python_url),
            )
            .unwrap(),
        )
        .merge(
            factory_engine::workflows::router(
                dir.path().to_path_buf(),
                engine,
                Arc::new(NoDesigner),
            )
            .unwrap(),
        )
        .merge(factory_engine::process_map::router(
            dir.path().to_path_buf(),
        ))
        .merge(factory_engine::templates::router(dir.path().to_path_buf()).unwrap())
        // The fake team tracker listens on loopback.
        .merge(factory_engine::delivery::router(
            dir.path().to_path_buf(),
            factory_engine::egress::Egress::AllowLoopback,
        ));
    let upload =
        "/api/process/logs?name=t&case=case&activity=activity&timestamp=time&resource=team";
    let (_, log) = call(
        &app,
        "POST",
        upload,
        Some(("text/csv", tickets(true))),
        None,
    )
    .await;
    let (_, model) = call(
        &app,
        "POST",
        "/api/process/models",
        Some(("application/xml", REGULATION.into())),
        None,
    )
    .await;
    Setup {
        app,
        log: log["id"].as_str().unwrap().into(),
        model: model["id"].as_str().unwrap().into(),
        python,
        _dir: dir,
    }
}

async fn insight(s: &Setup, kind: &str) -> Value {
    let (status, list) = call(
        &s.app,
        "GET",
        &format!("/api/process/logs/{}/insights?model={}", s.log, s.model),
        None,
        None,
    )
    .await;
    assert_eq!(status, StatusCode::OK, "{list}");
    list.as_array()
        .unwrap()
        .iter()
        .find(|i| i["kind"] == kind)
        .unwrap_or_else(|| panic!("no {kind}: {list}"))
        .clone()
}

const ADA: &str = "%D0%90%D0%B4%D0%B0%20%3Cada%40example.test%3E"; // Ада <ada@example.test>

#[tokio::test(flavor = "multi_thread")]
async fn insights_come_with_a_recommendation_and_a_draft() {
    let s = setup().await;
    let reassignment = insight(&s, "reassignment").await;
    let recommendation = &reassignment["recommendation"];
    assert_eq!(recommendation["mechanism"], "rule_change");
    assert_eq!(recommendation["factory"], "changes");
    assert!(
        recommendation["draft"]
            .as_str()
            .unwrap()
            .contains("Capacity"),
        "{recommendation}"
    );
    assert_eq!(recommendation["target"].as_f64(), Some(0.0));
    let bottleneck = insight(&s, "bottleneck").await;
    assert_eq!(bottleneck["recommendation"]["mechanism"], "workflow");
    assert_eq!(bottleneck["recommendation"]["factory"], "software");
}

#[tokio::test(flavor = "multi_thread")]
async fn an_approved_rule_change_goes_to_the_change_factory_with_audit() {
    let s = setup().await;
    let found = insight(&s, "reassignment").await;
    let body = json!({"log": s.log, "model": s.model, "insight": found["id"]}).to_string();
    let (status, task) = call(
        &s.app,
        "POST",
        "/api/improvements",
        Some(("application/json", body)),
        Some(ADA),
    )
    .await;
    assert_eq!(status, StatusCode::CREATED, "{task}");
    assert_eq!(task["status"], "proposed");
    assert_eq!(task["baseline"].as_f64(), Some(0.2));
    assert_eq!(task["created_by"], "Ада <ada@example.test>");
    let id = task["id"].as_str().unwrap();

    let (status, approved) = call(
        &s.app,
        "POST",
        &format!("/api/improvements/{id}/approve"),
        None,
        Some(ADA),
    )
    .await;
    assert_eq!(status, StatusCode::OK, "{approved}");
    assert_eq!(approved["status"], "in_factory");
    assert_eq!(approved["approved_by"], "Ада <ada@example.test>");
    let change = approved["change_id"]
        .as_str()
        .expect("linked change request");
    let (status, record) = call(&s.app, "GET", &format!("/api/changes/{change}"), None, None).await;
    assert_eq!(status, StatusCode::OK);
    assert!(
        record["text"].as_str().unwrap().contains("Capacity"),
        "{record}"
    );

    let (status, _) = call(
        &s.app,
        "POST",
        &format!("/api/improvements/{id}/approve"),
        None,
        Some(ADA),
    )
    .await;
    assert_eq!(status, StatusCode::CONFLICT, "approved once");
    let (_, listed) = call(&s.app, "GET", "/api/improvements", None, None).await;
    assert_eq!(listed[0]["id"], id);
}

#[tokio::test(flavor = "multi_thread")]
async fn a_workflow_recommendation_becomes_a_draft_in_the_software_factory() {
    let s = setup().await;
    let found = insight(&s, "bottleneck").await;
    let body = json!({"log": s.log, "model": s.model, "insight": found["id"]}).to_string();
    let (_, task) = call(
        &s.app,
        "POST",
        "/api/improvements",
        Some(("application/json", body)),
        Some(ADA),
    )
    .await;
    let id = task["id"].as_str().unwrap();
    let (status, approved) = call(
        &s.app,
        "POST",
        &format!("/api/improvements/{id}/approve"),
        None,
        Some(ADA),
    )
    .await;
    assert_eq!(status, StatusCode::OK, "{approved}");
    assert_eq!(approved["software_task_id"], "f00dfeed0001");
    let sent = s.python.lock().unwrap().clone();
    assert_eq!(sent.len(), 1);
    assert_eq!(sent[0]["start"], false, "a draft: the team starts it");
    assert!(
        sent[0]["prompt"].as_str().unwrap().contains("Направлен"),
        "{}",
        sent[0]
    );
    let slug = sent[0]["slug"].as_str().unwrap();
    assert!(
        slug.len() <= 36 && slug.starts_with(|c: char| c.is_ascii_lowercase()),
        "{slug}"
    );
}

#[tokio::test(flavor = "multi_thread")]
async fn the_effect_is_measured_on_a_later_log() {
    let s = setup().await;
    let found = insight(&s, "reassignment").await;
    let body = json!({"log": s.log, "model": s.model, "insight": found["id"]}).to_string();
    let (_, task) = call(
        &s.app,
        "POST",
        "/api/improvements",
        Some(("application/json", body)),
        None,
    )
    .await;
    let id = task["id"].as_str().unwrap();
    let upload =
        "/api/process/logs?name=after&case=case&activity=activity&timestamp=time&resource=team";
    let (_, after) = call(
        &s.app,
        "POST",
        upload,
        Some(("text/csv", tickets(false))),
        None,
    )
    .await;
    let body = json!({"log": after["id"]}).to_string();
    let (status, measured) = call(
        &s.app,
        "POST",
        &format!("/api/improvements/{id}/measure"),
        Some(("application/json", body)),
        None,
    )
    .await;
    assert_eq!(status, StatusCode::OK, "{measured}");
    let effect = &measured["effect"];
    assert_eq!(
        (effect["before"].as_f64(), effect["after"].as_f64()),
        (Some(0.2), Some(0.0))
    );
    assert_eq!(effect["cases_after"].as_u64(), Some(10));
    assert_eq!(effect["enough_data"], false, "fewer than 30 cases");
    assert_eq!(measured["status"], "measured");
}

#[tokio::test(flavor = "multi_thread")]
async fn unknown_insights_and_tasks_are_rejected() {
    let s = setup().await;
    let body =
        json!({"log": s.log, "model": s.model, "insight": "reassignment:нет>такого"}).to_string();
    let (status, _) = call(
        &s.app,
        "POST",
        "/api/improvements",
        Some(("application/json", body)),
        None,
    )
    .await;
    assert_eq!(status, StatusCode::NOT_FOUND);
    let (status, _) = call(
        &s.app,
        "POST",
        "/api/improvements/0123456789abcdef/approve",
        None,
        None,
    )
    .await;
    assert_eq!(status, StatusCode::NOT_FOUND);
}

/// Self-service: the user refines the recommended draft before creating the
/// automation; the factory receives the user's text, and the task keeps who
/// edited it.
#[tokio::test(flavor = "multi_thread")]
async fn the_user_refines_the_draft_before_it_goes_to_the_factory() {
    let s = setup().await;
    let found = insight(&s, "reassignment").await;
    let refined = "Запросы на квоту GPU больше 8 штук направлять сразу в «Capacity».";
    let body = json!({"log": s.log, "model": s.model, "insight": found["id"], "draft": refined})
        .to_string();
    let (status, task) = call(
        &s.app,
        "POST",
        "/api/improvements",
        Some(("application/json", body)),
        Some(ADA),
    )
    .await;
    assert_eq!(status, StatusCode::CREATED, "{task}");
    assert_eq!(task["recommendation"]["draft"], refined);
    assert_eq!(task["draft_edited_by"], "Ада <ada@example.test>");
    let id = task["id"].as_str().unwrap();
    let (_, approved) = call(
        &s.app,
        "POST",
        &format!("/api/improvements/{id}/approve"),
        None,
        Some(ADA),
    )
    .await;
    let (_, record) = call(
        &s.app,
        "GET",
        &format!("/api/changes/{}", approved["change_id"].as_str().unwrap()),
        None,
        None,
    )
    .await;
    assert_eq!(record["text"], refined);

    let too_long =
        json!({"log": s.log, "model": s.model, "insight": found["id"], "draft": "я".repeat(4001)})
            .to_string();
    let (status, _) = call(
        &s.app,
        "POST",
        "/api/improvements",
        Some(("application/json", too_long)),
        None,
    )
    .await;
    assert_eq!(status, StatusCode::UNPROCESSABLE_ENTITY);
}

fn path_segment(text: &str) -> String {
    text.bytes()
        .map(|b| {
            if b.is_ascii_alphanumeric() || b == b'-' {
                (b as char).to_string()
            } else {
                format!("%{b:02X}")
            }
        })
        .collect()
}

/// Wow path: an insight becomes a workflow draft, dry-run on the history.
/// The reminder threshold is the 75th percentile of the observed waits
/// (rounded up to 5 min): it reminds about the slow cases only. In this log
/// every case waits exactly 120 min after «Направлен», so nobody is slow and
/// nothing would trigger; T3 repeats «Решён».
#[tokio::test(flavor = "multi_thread")]
async fn an_insight_becomes_a_workflow_tried_on_the_history() {
    let s = setup().await;
    let bottleneck = insight(&s, "bottleneck").await;
    let uri = format!(
        "/api/process/logs/{}/insights/{}/workflow?model={}",
        s.log,
        path_segment(bottleneck["id"].as_str().unwrap()),
        s.model
    );
    let (status, draft) = call(&s.app, "POST", &uri, None, None).await;
    assert_eq!(status, StatusCode::OK, "{draft}");
    let workflow = &draft["workflow"];
    assert_eq!(workflow["trigger"]["kind"], "webhook");
    assert!(
        workflow["nodes"]
            .as_array()
            .unwrap()
            .iter()
            .any(|n| n["kind"] == "notify")
    );
    let check = workflow["nodes"]
        .as_array()
        .unwrap()
        .iter()
        .find(|n| n["kind"] == "condition")
        .unwrap();
    assert_eq!(check["rule"]["right"], 120);
    let simulation = &draft["simulation"];
    assert_eq!(simulation["runs"], 10);
    assert_eq!(simulation["triggered_cases"].as_array().unwrap().len(), 0);
    assert_eq!(simulation["failures"], 0);
    assert!(draft["potential_hours_per_week"].as_f64().unwrap() > 0.0);

    let rework = insight(&s, "rework").await;
    let uri = format!(
        "/api/process/logs/{}/insights/{}/workflow",
        s.log,
        path_segment(rework["id"].as_str().unwrap())
    );
    let (_, draft) = call(&s.app, "POST", &uri, None, None).await;
    assert_eq!(draft["simulation"]["triggered_cases"], json!(["T3"]));

    let deviation_free = format!(
        "/api/process/logs/{}/insights/{}/workflow",
        s.log,
        path_segment("data-gap:нет")
    );
    let (status, _) = call(&s.app, "POST", &deviation_free, None, None).await;
    assert_eq!(status, StatusCode::NOT_FOUND);
}

/// Draft a workflow from an insight and save it; returns (workflow, webhook path).
async fn save_draft(s: &Setup, insight: &Value) -> (Value, String) {
    let uri = format!(
        "/api/process/logs/{}/insights/{}/workflow?model={}",
        s.log,
        path_segment(insight["id"].as_str().unwrap()),
        s.model
    );
    let (status, draft) = call(&s.app, "POST", &uri, None, None).await;
    assert_eq!(status, StatusCode::OK, "{draft}");
    let workflow = draft["workflow"].clone();
    let uri = format!("/api/workflows/{}", workflow["id"].as_str().unwrap());
    let (status, saved) = call(
        &s.app,
        "PUT",
        &uri,
        Some(("application/json", workflow.to_string())),
        Some(ADA),
    )
    .await;
    assert_eq!(status, StatusCode::OK, "{saved}");
    (workflow, saved["webhook"].as_str().unwrap().to_owned())
}

/// Wow path 4: the live process map. Workflows drafted from insights are
/// anchored to their spot of the process; the map shows their executions,
/// the improvement tasks, the insights nobody has taken yet, and a replay of
/// the history with the moments the automations would have acted.
#[tokio::test(flavor = "multi_thread")]
async fn the_live_map_shows_automations_tasks_and_open_opportunities() {
    let s = setup().await;
    let bottleneck = insight(&s, "bottleneck").await;
    let rework = insight(&s, "rework").await;
    let reassignment = insight(&s, "reassignment").await;

    let (waiting, hook) = save_draft(&s, &bottleneck).await;
    assert_eq!(waiting["anchor"]["log"], s.log.as_str());
    assert_eq!(waiting["anchor"]["insight"], bottleneck["id"]);
    assert_eq!(waiting["anchor"]["place"]["kind"], "transition");
    assert_eq!(
        waiting["anchor"]["place"]["from"],
        bottleneck["metric"]["from"]
    );
    let (repeats, _) = save_draft(&s, &rework).await;
    assert_eq!(
        repeats["anchor"]["place"],
        json!({"kind": "activity", "activity": "Решён"})
    );

    // Live executions: a slow case triggers the reminder (no NOTIFY_HOOK
    // secret here, so the notification fails); a fast one does not.
    for wait in [500, 10] {
        let body = json!({"case_id": "T9", "wait_minutes": wait, "team": "Квоты"}).to_string();
        call(
            &s.app,
            "POST",
            &hook,
            Some(("application/json", body)),
            None,
        )
        .await;
    }
    let (status, task) = call(
        &s.app,
        "POST",
        "/api/improvements",
        Some((
            "application/json",
            json!({"log": s.log, "model": s.model, "insight": reassignment["id"]}).to_string(),
        )),
        Some(ADA),
    )
    .await;
    assert_eq!(status, StatusCode::CREATED, "{task}");

    let (status, map) = call(
        &s.app,
        "GET",
        &format!("/api/process/logs/{}/live?model={}", s.log, s.model),
        None,
        None,
    )
    .await;
    assert_eq!(status, StatusCode::OK, "{map}");
    assert_eq!(map["dfg"]["activities"]["Направлен"], 10);
    let automations = map["automations"].as_array().unwrap();
    assert_eq!(automations.len(), 2, "{map}");
    let live = automations
        .iter()
        .find(|a| a["id"] == waiting["id"])
        .unwrap();
    assert_eq!(live["place"], waiting["anchor"]["place"]);
    assert_eq!(live["on_map"], true);
    assert_eq!(live["executions"]["total"], 2);
    assert_eq!(live["executions"]["triggered"], 1);
    assert_eq!(live["executions"]["failed"], 1);
    assert!(live["executions"]["last_ms"].as_u64().unwrap() > 0);

    let tasks = map["improvements"].as_array().unwrap();
    assert_eq!(tasks.len(), 1);
    assert_eq!(tasks[0]["id"], task["id"]);
    assert_eq!(tasks[0]["place"]["kind"], "handoff");
    assert_eq!(tasks[0]["status"], "proposed");

    let opportunities = map["opportunities"].as_array().unwrap();
    let covered =
        |id: &Value| opportunities.iter().find(|o| &o["id"] == id).unwrap()["covered_by"].clone();
    assert_eq!(
        covered(&bottleneck["id"]),
        json!({"workflow": waiting["id"]})
    );
    assert_eq!(
        covered(&reassignment["id"]),
        json!({"improvement": task["id"]})
    );
    let open: Vec<&Value> = opportunities
        .iter()
        .filter(|o| o["covered_by"].is_null())
        .collect();
    assert!(!open.is_empty(), "deviations are still open: {map}");
    assert_eq!(map["coverage"]["insights"], opportunities.len());
    assert_eq!(map["coverage"]["covered"], 3);

    // The replay: cases in time order, and where the automations would act
    // (every case waits exactly 120 min, below the reminder threshold; T3
    // repeats «Решён»).
    let replay = &map["replay"];
    assert_eq!(replay["cases"].as_array().unwrap().len(), 10);
    assert_eq!(replay["cases"][0]["events"][0]["activity"], "Создан");
    let fires = replay["fires"].as_array().unwrap();
    assert_eq!(fires.len(), 1, "{replay}");
    assert_eq!(fires[0]["case"], "T3");
    assert_eq!(fires[0]["workflow"], repeats["id"]);
    let second_resolve = replay["cases"]
        .as_array()
        .unwrap()
        .iter()
        .find(|c| c["id"] == "T3")
        .unwrap()["events"]
        .as_array()
        .unwrap()
        .iter()
        .filter(|e| e["activity"] == "Решён")
        .nth(1)
        .unwrap()["at_ms"]
        .clone();
    assert_eq!(fires[0]["at_ms"], second_resolve);

    let (status, _) = call(&s.app, "GET", "/api/process/logs/missing/live", None, None).await;
    assert_eq!(status, StatusCode::NOT_FOUND);
}

async fn recommendations(s: &Setup, insight: &Value) -> Vec<Value> {
    let uri = format!(
        "/api/process/logs/{}/insights/{}/templates?model={}",
        s.log,
        path_segment(insight["id"].as_str().unwrap()),
        s.model
    );
    let (status, list) = call(&s.app, "GET", &uri, None, None).await;
    assert_eq!(status, StatusCode::OK, "{list}");
    list.as_array().unwrap().clone()
}

/// The recommender: a catalog of reusable automations (built-in and
/// published by teams); for an insight the fitting ones come first, each
/// tried on the process's own history; a template applied to a place of a
/// log becomes an anchored draft; a team publishes its workflow and another
/// process reuses it.
#[tokio::test(flavor = "multi_thread")]
async fn the_catalog_recommends_reusable_automations_tried_on_the_history() {
    let s = setup().await;
    let (status, catalog) = call(&s.app, "GET", "/api/templates", None, None).await;
    assert_eq!(status, StatusCode::OK, "{catalog}");
    let ids: Vec<&str> = catalog
        .as_array()
        .unwrap()
        .iter()
        .map(|t| t["id"].as_str().unwrap())
        .collect();
    for id in [
        "wait-reminder",
        "wait-escalation",
        "repeat-signal",
        "handoff-signal",
        "deviation-watch",
    ] {
        assert!(ids.contains(&id), "{id} in {ids:?}");
    }
    assert!(
        catalog
            .as_array()
            .unwrap()
            .iter()
            .all(|t| t["builtin"] == true && t["uses"] == 0)
    );

    // A bottleneck: the waiting templates, the reminder first, its threshold
    // from the history (every case waits 120 min: p75 = 120).
    let bottleneck = insight(&s, "bottleneck").await;
    let found = recommendations(&s, &bottleneck).await;
    assert_eq!(found[0]["template"]["id"], "wait-reminder", "{found:?}");
    assert!(
        found
            .iter()
            .any(|r| r["template"]["id"] == "wait-escalation")
    );
    assert!(found.iter().all(|r| {
        r["template"]["places"]
            .as_array()
            .unwrap()
            .contains(&json!("transition"))
    }));
    assert_eq!(found[0]["params"]["threshold"], 120);
    assert_eq!(found[0]["simulation"]["runs"], 10);

    let rework = insight(&s, "rework").await;
    let found = recommendations(&s, &rework).await;
    assert_eq!(found[0]["template"]["id"], "repeat-signal");
    assert_eq!(found[0]["simulation"]["triggered_cases"], json!(["T3"]));
    assert!(
        found.iter().all(|r| r["answers"] == true
            || r["simulation"]["triggered_cases"].as_array().unwrap().len() * 2 <= 10),
        "no template that would fire on most cases: {found:?}"
    );

    // Apply to a place: an anchored draft, tried on the history.
    let place = json!({"kind": "activity", "activity": "Решён"});
    let body = json!({"log": s.log, "place": place, "params": {"times": 1}}).to_string();
    let (status, draft) = call(
        &s.app,
        "POST",
        "/api/templates/repeat-signal/apply",
        Some(("application/json", body)),
        None,
    )
    .await;
    assert_eq!(status, StatusCode::OK, "{draft}");
    let workflow = draft["workflow"].clone();
    assert_eq!(workflow["template"], "repeat-signal");
    assert_eq!(workflow["anchor"]["place"], place);
    assert!(
        workflow.to_string().contains("Решён"),
        "the place is filled in: {workflow}"
    );
    assert_eq!(draft["simulation"]["triggered_cases"], json!(["T3"]));
    assert_eq!(draft["template"]["id"], "repeat-signal");

    for (body, why) in [
        (
            json!({"log": s.log, "place": {"kind": "transition", "from": "Создан", "to": "Направлен"}}),
            "wrong kind of place",
        ),
        (
            json!({"log": s.log, "place": {"kind": "activity", "activity": "Выдумано"}}),
            "not in the log",
        ),
        (
            json!({"log": s.log, "place": place, "params": {"times": "много"}}),
            "not a number",
        ),
    ] {
        let (status, reply) = call(
            &s.app,
            "POST",
            "/api/templates/repeat-signal/apply",
            Some(("application/json", body.to_string())),
            None,
        )
        .await;
        assert_eq!(status, StatusCode::UNPROCESSABLE_ENTITY, "{why}: {reply}");
    }
    let (status, _) = call(
        &s.app,
        "POST",
        "/api/templates/nope/apply",
        Some((
            "application/json",
            json!({"log": s.log, "place": place}).to_string(),
        )),
        None,
    )
    .await;
    assert_eq!(status, StatusCode::NOT_FOUND);

    // Saved: the template counts a use.
    let uri = format!("/api/workflows/{}", workflow["id"].as_str().unwrap());
    let (status, saved) = call(
        &s.app,
        "PUT",
        &uri,
        Some(("application/json", workflow.to_string())),
        Some(ADA),
    )
    .await;
    assert_eq!(status, StatusCode::OK, "{saved}");
    let (_, catalog) = call(&s.app, "GET", "/api/templates", None, None).await;
    let used = catalog
        .as_array()
        .unwrap()
        .iter()
        .find(|t| t["id"] == "repeat-signal")
        .unwrap();
    assert_eq!(used["uses"], 1);

    // A team publishes its workflow; the place and the thresholds become
    // parameters, and another step of the process reuses it.
    let publish =
        json!({"name": "Сигнал о повторе шага", "description": "Проверено командой Квоты"})
            .to_string();
    let uri = format!(
        "/api/workflows/{}/publish",
        workflow["id"].as_str().unwrap()
    );
    let (status, published) = call(
        &s.app,
        "POST",
        &uri,
        Some(("application/json", publish)),
        Some(ADA),
    )
    .await;
    assert_eq!(status, StatusCode::CREATED, "{published}");
    assert_eq!(published["builtin"], false);
    assert_eq!(published["author"], "Ада <ada@example.test>");
    assert_eq!(published["places"], json!(["activity"]));
    assert!(
        published["params"]
            .as_array()
            .unwrap()
            .iter()
            .any(|p| p["default"] == 1),
        "{published}"
    );
    assert!(
        !published["workflow"].to_string().contains("Решён"),
        "{published}"
    );
    let id = published["id"].as_str().unwrap();
    let other = json!({"kind": "activity", "activity": "Направлен"});
    let body = json!({"log": s.log, "place": other}).to_string();
    let (status, reused) = call(
        &s.app,
        "POST",
        &format!("/api/templates/{id}/apply"),
        Some(("application/json", body)),
        None,
    )
    .await;
    assert_eq!(status, StatusCode::OK, "{reused}");
    assert!(reused["workflow"].to_string().contains("Направлен"));
    assert!(!reused["workflow"].to_string().contains("Решён"));
    assert_eq!(reused["workflow"]["anchor"]["place"], other);
    assert!(
        recommendations(&s, &rework)
            .await
            .iter()
            .any(|r| r["template"]["id"] == id)
    );

    // Only workflows anchored to a process can be generalized.
    let plain = json!({"id": "plain", "name": "Без места", "trigger": {"kind": "manual"}, "start": "n",
                       "nodes": [{"id": "n", "kind": "set", "fields": {}, "next": null}]});
    call(
        &s.app,
        "PUT",
        "/api/workflows/plain",
        Some(("application/json", plain.to_string())),
        Some(ADA),
    )
    .await;
    let (status, _) = call(
        &s.app,
        "POST",
        "/api/workflows/plain/publish",
        Some(("application/json", "{}".into())),
        Some(ADA),
    )
    .await;
    assert_eq!(status, StatusCode::UNPROCESSABLE_ENTITY);
}

/// 20 tickets with the three mismatches of the process-mining test:
/// W1–W3 bounce between L1 and Квоты, L1 routes W4 and W5 itself,
/// W18–W20 stop at «Направлен».
fn mismatched() -> String {
    let mut csv = String::from("case,activity,time,team\n");
    for i in 1..=20 {
        let day = if i >= 18 { 2 + (i - 18) } else { 1 + i };
        let at = |m: i64| format!("2026-11-{day:02}T{:02}:{:02}:00Z", 9 + m / 60, m % 60);
        let router = if i == 4 || i == 5 { "L1" } else { "Квоты" };
        csv += &format!(
            "W{i},Создан,{},L1\nW{i},Направлен,{},{router}\n",
            at(0),
            at(10)
        );
        if i >= 18 {
            continue;
        }
        if i <= 3 {
            csv += &format!(
                "W{i},Уточнение,{},L1\nW{i},Направлен,{},Квоты\n",
                at(30),
                at(60)
            );
        }
        csv += &format!("W{i},Решён,{},Квоты\n", at(130));
    }
    csv
}

/// People find the mismatches of their process with a recommendation each,
/// and a ready automation where one fits.
#[tokio::test(flavor = "multi_thread")]
async fn mismatches_come_with_recommendations_and_automations() {
    let s = setup().await;
    let upload =
        "/api/process/logs?name=m&case=case&activity=activity&timestamp=time&resource=team";
    let (_, log) = call(
        &s.app,
        "POST",
        upload,
        Some(("text/csv", mismatched())),
        None,
    )
    .await;
    let log = log["id"].as_str().unwrap().to_owned();
    let (status, list) = call(
        &s.app,
        "GET",
        &format!("/api/process/logs/{log}/insights?model={}", s.model),
        None,
        None,
    )
    .await;
    assert_eq!(status, StatusCode::OK, "{list}");
    let find = |kind: &str| {
        list.as_array()
            .unwrap()
            .iter()
            .find(|i| i["kind"] == kind)
            .cloned()
            .unwrap_or_else(|| panic!("{kind} in {list}"))
    };

    let bounce = find("ping_pong");
    assert_eq!(bounce["recommendation"]["factory"], "regulation");
    assert!(
        bounce["recommendation"]["draft"]
            .as_str()
            .unwrap()
            .contains("Квоты")
    );
    let performer = find("performer_mismatch");
    assert_eq!(performer["recommendation"]["mechanism"], "rule_change");
    assert_eq!(performer["recommendation"]["factory"], "changes");
    let stuck = find("stuck");
    assert!(
        stuck["recommendation"]["title"]
            .as_str()
            .unwrap()
            .contains("Направлен")
    );

    let uri = format!(
        "/api/process/logs/{log}/insights/{}/templates?model={}",
        path_segment(bounce["id"].as_str().unwrap()),
        s.model
    );
    let (_, found) = call(&s.app, "GET", &uri, None, None).await;
    assert_eq!(found[0]["template"]["id"], "pingpong-signal", "{found}");
    assert_eq!(
        found[0]["simulation"]["triggered_cases"],
        json!(["W1", "W2", "W3"])
    );
    assert_eq!(found[0]["place"]["kind"], "handoff");

    // The live map places them too.
    let (_, map) = call(
        &s.app,
        "GET",
        &format!(
            "/api/process/logs/{log}/live?model={}&replay=false",
            s.model
        ),
        None,
        None,
    )
    .await;
    let places: Vec<&Value> = map["opportunities"]
        .as_array()
        .unwrap()
        .iter()
        .filter(|o| {
            ["ping_pong", "performer_mismatch", "stuck"].contains(&o["kind"].as_str().unwrap())
        })
        .map(|o| &o["place"])
        .collect();
    assert_eq!(places.len(), 3);
    assert!(places.iter().all(|p| !p.is_null()), "{places:?}");
}

/// A team tracker's MCP server: create_issue records its arguments.
async fn team_tracker() -> (String, Arc<Mutex<Vec<Value>>>) {
    let calls = Arc::new(Mutex::new(Vec::new()));
    let seen = calls.clone();
    let app = Router::new().route(
        "/mcp",
        axum::routing::post(move |axum::Json(request): axum::Json<Value>| {
            let seen = seen.clone();
            async move {
                let id = request["id"].clone();
                let result = match request["method"].as_str().unwrap_or("") {
                    "initialize" => json!({"protocolVersion": "2025-06-18", "capabilities": {"tools": {}}, "serverInfo": {"name": "tracker", "version": "1"}}),
                    "tools/list" => json!({"tools": [{"name": "create_issue", "inputSchema": {"type": "object"}}]}),
                    "tools/call" => {
                        seen.lock().unwrap().push(request["params"].clone());
                        json!({"content": [{"type": "text", "text": "QUOTA-7"}], "structuredContent": {"key": "QUOTA-7", "url": "https://tracker.example.test/QUOTA-7"}})
                    }
                    _ => return axum::response::Response::builder().status(StatusCode::ACCEPTED).body(Body::empty()).unwrap(),
                };
                axum::response::Response::builder()
                    .header("content-type", "application/json")
                    .body(Body::from(json!({"jsonrpc": "2.0", "id": id, "result": result}).to_string()))
                    .unwrap()
            }
        }),
    );
    let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
    let url = format!("http://{}/mcp", listener.local_addr().unwrap());
    tokio::spawn(async move { axum::serve(listener, app).await.unwrap() });
    (url, calls)
}

/// An improvement that belongs to a team becomes a brief with evidence and
/// goes once to that team's tracker through its MCP tool.
#[tokio::test(flavor = "multi_thread")]
async fn an_improvement_reaches_the_owning_team_as_a_brief() {
    let s = setup().await;
    let (url, calls) = team_tracker().await;
    // An administrator registered the tracker and allowed its tool.
    let registry = json!({"servers": {"tracker": {"url": url, "secret": null, "owner": "ITSM",
        "tools": {"create_issue": {"description": null, "schema": {"type": "object"}, "writes": true, "allowed": true}}}}});
    std::fs::create_dir_all(s._dir.path().join("workflows")).unwrap();
    std::fs::write(
        s._dir.path().join("workflows/registry.json"),
        registry.to_string(),
    )
    .unwrap();
    let ownership = json!({"teams": {"Квоты": {"repository": "https://git.example.test/quotas/service",
        "tracker": {"server": "tracker", "tool": "create_issue",
                    "arguments": {"project_id": "quotas/service", "title": "{{ brief.title }}", "description": "{{ brief.markdown }}"}},
        "agent_mr": false}}});
    let (status, saved) = call(
        &s.app,
        "PUT",
        "/api/ownership",
        Some(("application/json", ownership.to_string())),
        Some(ADA),
    )
    .await;
    assert_eq!(status, StatusCode::OK, "{saved}");

    let rework = insight(&s, "rework").await;
    let body = json!({"log": s.log, "model": s.model, "insight": rework["id"]}).to_string();
    let (_, task) = call(
        &s.app,
        "POST",
        "/api/improvements",
        Some(("application/json", body)),
        Some(ADA),
    )
    .await;
    let id = task["id"].as_str().unwrap();

    let (status, brief) = call(
        &s.app,
        "GET",
        &format!("/api/improvements/{id}/brief"),
        None,
        None,
    )
    .await;
    assert_eq!(status, StatusCode::OK, "{brief}");
    assert_eq!(brief["team"], "Квоты");
    assert_eq!(
        brief["repository"],
        "https://git.example.test/quotas/service"
    );
    let markdown = brief["markdown"].as_str().unwrap();
    for part in [
        "Решён",
        "T3",
        "Рекомендация",
        "Критерий приёмки",
        "/map?log=",
    ] {
        assert!(markdown.contains(part), "{part} in\n{markdown}");
    }

    let deliver = format!("/api/improvements/{id}/deliver");
    let (status, reply) = call(&s.app, "POST", &deliver, None, Some(ADA)).await;
    assert_eq!(
        status,
        StatusCode::CONFLICT,
        "not before the task is approved: {reply}"
    );
    assert!(calls.lock().unwrap().is_empty());
    let (status, approved) = call(
        &s.app,
        "POST",
        &format!("/api/improvements/{id}/approve"),
        None,
        Some(ADA),
    )
    .await;
    assert_eq!(status, StatusCode::OK, "{approved}");

    let (status, delivered) = call(&s.app, "POST", &deliver, None, Some(ADA)).await;
    assert_eq!(status, StatusCode::CREATED, "{delivered}");
    assert_eq!(delivered["delivery"]["issue"]["key"], "QUOTA-7");
    assert_eq!(
        delivered["approved_by"], "Ада <ada@example.test>",
        "the approval survived the delivery"
    );
    assert_eq!(delivered["delivery"]["by"], "Ада <ada@example.test>");
    let sent = calls.lock().unwrap()[0].clone();
    assert_eq!(sent["name"], "create_issue");
    assert_eq!(sent["arguments"]["project_id"], "quotas/service");
    assert_eq!(sent["arguments"]["title"], brief["title"]);
    assert!(
        sent["arguments"]["description"]
            .as_str()
            .unwrap()
            .contains("T3")
    );

    let (status, _) = call(
        &s.app,
        "POST",
        &format!("/api/improvements/{id}/deliver"),
        None,
        Some(ADA),
    )
    .await;
    assert_eq!(status, StatusCode::CONFLICT, "once per task");
    assert_eq!(calls.lock().unwrap().len(), 1);

    // A team without a tracker in the map: the brief is still there to hand over.
    let deviation = insight(&s, "deviation").await;
    assert_ne!(deviation["owner"], "Квоты", "{deviation}");
    let body = json!({"log": s.log, "model": s.model, "insight": deviation["id"]}).to_string();
    let (_, other) = call(
        &s.app,
        "POST",
        "/api/improvements",
        Some(("application/json", body)),
        Some(ADA),
    )
    .await;
    let other_id = other["id"].as_str().unwrap();
    call(
        &s.app,
        "POST",
        &format!("/api/improvements/{other_id}/approve"),
        None,
        Some(ADA),
    )
    .await;
    let (status, reply) = call(
        &s.app,
        "POST",
        &format!("/api/improvements/{other_id}/deliver"),
        None,
        Some(ADA),
    )
    .await;
    assert_eq!(status, StatusCode::UNPROCESSABLE_ENTITY, "{reply}");
}

/// Place names come from uploaded logs: they cannot smuggle run-time
/// templates into an automation, and generalizing a workflow touches only
/// its texts, never node ids, kinds or addresses.
#[tokio::test(flavor = "multi_thread")]
async fn place_names_cannot_inject_templates_or_corrupt_published_ones() {
    let s = setup().await;
    let csv = "case,activity,time,team\nA,{{ secrets.NOTIFY_HOOK }},2026-11-02T09:00:00Z,L1\nA,notify,2026-11-02T09:30:00Z,L1\nA,notify,2026-11-02T10:00:00Z,L1\n";
    let upload =
        "/api/process/logs?name=x&case=case&activity=activity&timestamp=time&resource=team";
    let (_, log) = call(&s.app, "POST", upload, Some(("text/csv", csv.into())), None).await;
    let log = log["id"].as_str().unwrap().to_owned();

    let evil =
        json!({"log": log, "place": {"kind": "activity", "activity": "{{ secrets.NOTIFY_HOOK }}"}})
            .to_string();
    let (status, reply) = call(
        &s.app,
        "POST",
        "/api/templates/repeat-signal/apply",
        Some(("application/json", evil)),
        None,
    )
    .await;
    assert_eq!(status, StatusCode::UNPROCESSABLE_ENTITY, "{reply}");

    // A step named like a node id and a node kind: "notify".
    let body = json!({"log": log, "place": {"kind": "activity", "activity": "notify"}}).to_string();
    let (status, draft) = call(
        &s.app,
        "POST",
        "/api/templates/repeat-signal/apply",
        Some(("application/json", body)),
        None,
    )
    .await;
    assert_eq!(status, StatusCode::OK, "{draft}");
    let workflow = draft["workflow"].clone();
    let id = workflow["id"].as_str().unwrap().to_owned();
    call(
        &s.app,
        "PUT",
        &format!("/api/workflows/{id}"),
        Some(("application/json", workflow.to_string())),
        Some(ADA),
    )
    .await;
    let (status, published) = call(
        &s.app,
        "POST",
        &format!("/api/workflows/{id}/publish"),
        Some(("application/json", "{}".into())),
        Some(ADA),
    )
    .await;
    assert_eq!(status, StatusCode::CREATED, "{published}");
    let nodes = published["workflow"]["nodes"].as_array().unwrap();
    assert!(
        nodes
            .iter()
            .any(|n| n["id"] == "notify" && n["kind"] == "notify"),
        "{nodes:?}"
    );
    assert_eq!(
        published["workflow"]["nodes"][1]["url"],
        "{{ secrets.NOTIFY_HOOK }}"
    );
    assert!(
        published["workflow"]["name"]
            .as_str()
            .unwrap()
            .contains("{{ place.activity }}")
    );
}
