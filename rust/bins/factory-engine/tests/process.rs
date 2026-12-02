//! P6: the process mining API behind the portal (/api/process/*). Numbers in
//! responses are checked against hand counts on a small log.

use axum::Router;
use axum::body::Body;
use axum::http::{Request, StatusCode};
use http_body_util::BodyExt;
use serde_json::Value;
use tower::ServiceExt;

const CSV: &str = "case,activity,time,team\n\
    T1,Создан,2026-11-02T10:00:00Z,L1\n\
    T1,Направлен,2026-11-02T10:10:00Z,Квоты\n\
    T1,Решён,2026-11-02T10:40:00Z,Квоты\n\
    T2,Создан,2026-11-02T11:00:00Z,L1\n\
    T2,Направлен,2026-11-02T11:05:00Z,Биллинг\n\
    T2,Переназначен,2026-11-02T11:20:00Z,Квоты\n\
    T2,Решён,2026-11-02T12:00:00Z,Квоты\n";

const REGULATION: &str = r#"<?xml version="1.0" encoding="UTF-8"?>
<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL" id="D" targetNamespace="x">
  <bpmn:process id="P" name="Регламент обращений">
    <bpmn:startEvent id="s" />
    <bpmn:task id="a" name="Создан" />
    <bpmn:task id="b" name="Направлен" />
    <bpmn:task id="c" name="Решён" />
    <bpmn:endEvent id="e" />
    <bpmn:sequenceFlow id="f1" sourceRef="s" targetRef="a" />
    <bpmn:sequenceFlow id="f2" sourceRef="a" targetRef="b" />
    <bpmn:sequenceFlow id="f3" sourceRef="b" targetRef="c" />
    <bpmn:sequenceFlow id="f4" sourceRef="c" targetRef="e" />
  </bpmn:process>
</bpmn:definitions>"#;

async fn send(
    app: &Router,
    method: &str,
    uri: &str,
    content_type: &str,
    body: &str,
) -> (StatusCode, String) {
    let request = Request::builder()
        .method(method)
        .uri(uri)
        .header("content-type", content_type)
        .header("host", "127.0.0.1:8787")
        .body(Body::from(body.to_owned()))
        .unwrap();
    let response = app.clone().oneshot(request).await.unwrap();
    let status = response.status();
    (
        status,
        String::from_utf8(
            response
                .into_body()
                .collect()
                .await
                .unwrap()
                .to_bytes()
                .to_vec(),
        )
        .unwrap(),
    )
}

async fn json(
    app: &Router,
    method: &str,
    uri: &str,
    content_type: &str,
    body: &str,
) -> (StatusCode, Value) {
    let (status, text) = send(app, method, uri, content_type, body).await;
    (
        status,
        serde_json::from_str(&text).unwrap_or(Value::String(text)),
    )
}

fn app(dir: &std::path::Path) -> Router {
    factory_engine::process::router(dir.to_path_buf()).unwrap()
}

const UPLOAD: &str =
    "/api/process/logs?name=Тикеты&case=case&activity=activity&timestamp=time&resource=team";

#[tokio::test]
async fn an_uploaded_log_gets_an_overview() {
    let dir = tempfile::tempdir().unwrap();
    let app = app(dir.path());
    let (status, created) = json(&app, "POST", UPLOAD, "text/csv", CSV).await;
    assert_eq!(status, StatusCode::CREATED, "{created}");
    assert_eq!(
        (created["cases"].as_u64(), created["events"].as_u64()),
        (Some(2), Some(7))
    );
    let id = created["id"].as_str().unwrap();

    let (status, overview) = json(
        &app,
        "GET",
        &format!("/api/process/logs/{id}/overview"),
        "",
        "",
    )
    .await;
    assert_eq!(status, StatusCode::OK);
    assert_eq!(overview["variants"].as_array().unwrap().len(), 2);
    let edge = overview["dfg"]["edges"]
        .as_array()
        .unwrap()
        .iter()
        .find(|e| e["from"] == "Создан")
        .unwrap()
        .clone();
    assert_eq!(
        (
            edge["to"].as_str(),
            edge["frequency"].as_u64(),
            edge["median_ms"].as_u64()
        ),
        (Some("Направлен"), Some(2), Some(450_000))
    );
    assert_eq!(
        overview["performance"]["cycle"]["median_ms"].as_u64(),
        Some(3_000_000)
    ); // 40 and 60 min
    let handoffs: Vec<(String, String)> = overview["handoffs"]
        .as_array()
        .unwrap()
        .iter()
        .map(|h| {
            (
                h["from"].as_str().unwrap().to_owned(),
                h["to"].as_str().unwrap().to_owned(),
            )
        })
        .collect();
    assert!(
        handoffs.contains(&("Биллинг".into(), "Квоты".into())),
        "{handoffs:?}"
    );

    let (_, list) = json(&app, "GET", "/api/process/logs", "", "").await;
    assert_eq!(
        list.as_array()
            .unwrap()
            .iter()
            .filter(|l| l["name"] == "Тикеты")
            .count(),
        1
    );
}

#[tokio::test]
async fn discovery_returns_a_model_and_a_bpmn_file_for_modelers() {
    let dir = tempfile::tempdir().unwrap();
    let app = app(dir.path());
    let (_, created) = json(&app, "POST", UPLOAD, "text/csv", CSV).await;
    let id = created["id"].as_str().unwrap();
    let (status, found) = json(
        &app,
        "GET",
        &format!("/api/process/logs/{id}/discovery?noise=0"),
        "",
        "",
    )
    .await;
    assert_eq!(status, StatusCode::OK);
    assert_eq!(
        found["tree"],
        "->(Создан, Направлен, X(tau, Переназначен), Решён)"
    );
    assert_eq!(found["fitness"].as_f64(), Some(1.0));

    let (status, xml) = send(
        &app,
        "GET",
        &format!("/api/process/logs/{id}/model.bpmn?noise=0"),
        "",
        "",
    )
    .await;
    assert_eq!(status, StatusCode::OK);
    let model = process_mining::BpmnModel::from_xml(&xml).expect("the export imports back");
    assert!(
        model
            .net
            .transitions
            .iter()
            .any(|t| t.label.as_deref() == Some("Переназначен"))
    );
}

#[tokio::test]
async fn reality_is_compared_with_an_uploaded_regulation() {
    let dir = tempfile::tempdir().unwrap();
    let app = app(dir.path());
    let (_, created) = json(&app, "POST", UPLOAD, "text/csv", CSV).await;
    let log = created["id"].as_str().unwrap().to_owned();
    let (status, model) = json(
        &app,
        "POST",
        "/api/process/models",
        "application/xml",
        REGULATION,
    )
    .await;
    assert_eq!(status, StatusCode::CREATED, "{model}");
    assert_eq!(model["name"], "Регламент обращений");
    let model = model["id"].as_str().unwrap().to_owned();

    let (status, report) = json(
        &app,
        "GET",
        &format!("/api/process/logs/{log}/conformance?model={model}"),
        "",
        "",
    )
    .await;
    assert_eq!(status, StatusCode::OK, "{report}");
    assert_eq!(
        report["fitting_cases"].as_u64(),
        Some(1),
        "T2 has an extra reassignment"
    );
    assert_eq!(report["deviations"][0]["log_only"][0], "Переназначен");
    assert_eq!(report["deviations"][0]["cases"].as_u64(), Some(1));
    assert!(report["alignment_fitness"].as_f64().unwrap() < 1.0);
}

#[tokio::test]
async fn bad_uploads_are_explained() {
    let dir = tempfile::tempdir().unwrap();
    let app = app(dir.path());
    let (status, body) = json(
        &app,
        "POST",
        UPLOAD,
        "text/csv",
        "case,activity,time,team\nT1,a,вчера,L1\n",
    )
    .await;
    assert_eq!(status, StatusCode::UNPROCESSABLE_ENTITY);
    assert!(
        body["detail"].as_str().unwrap().contains("строка 2"),
        "{body}"
    );
    let (status, body) = json(
        &app,
        "POST",
        "/api/process/models",
        "application/xml",
        "<bpmn:inclusiveGateway/>",
    )
    .await;
    assert_eq!(status, StatusCode::UNPROCESSABLE_ENTITY, "{body}");
    let (status, _) = json(&app, "GET", "/api/process/logs/../../etc/overview", "", "").await;
    assert_eq!(status, StatusCode::NOT_FOUND);
}

#[tokio::test]
async fn the_demo_log_and_regulation_are_seeded() {
    let dir = tempfile::tempdir().unwrap();
    factory_engine::process::seed_demo(dir.path()).unwrap();
    let app = app(dir.path());
    let (_, logs) = json(&app, "GET", "/api/process/logs", "", "").await;
    let demo = logs
        .as_array()
        .unwrap()
        .iter()
        .find(|l| l["id"] == "demo-tickets")
        .expect("demo log")
        .clone();
    assert_eq!(demo["cases"].as_u64(), Some(104));
    let (_, models) = json(&app, "GET", "/api/process/models", "", "").await;
    assert!(
        models
            .as_array()
            .unwrap()
            .iter()
            .any(|m| m["id"] == "demo-regulation")
    );
    let (status, report) = json(
        &app,
        "GET",
        "/api/process/logs/demo-tickets/conformance?model=demo-regulation",
        "",
        "",
    )
    .await;
    assert_eq!(status, StatusCode::OK);
    let fit = report["fitting_cases"].as_u64().unwrap();
    assert!(
        fit > 50 && fit < 104,
        "most tickets follow the regulation, some deviate: {fit}"
    );
    assert_eq!(
        report["teams_outside_lanes"],
        serde_json::json!(["Capacity"]),
        "reassignments go to a team the regulation lacks"
    );
    let (_, models) = json(&app, "GET", "/api/process/models", "", "").await;
    let lanes = &models
        .as_array()
        .unwrap()
        .iter()
        .find(|m| m["id"] == "demo-regulation")
        .unwrap()["lanes"];
    assert_eq!(
        lanes,
        &serde_json::json!(["L1", "Квоты", "Биллинг", "SRE", "IAM"])
    );
}
