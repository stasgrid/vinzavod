//! The factory as an MCP server: external agents reach the center's tools
//! over Streamable HTTP with an access key; checked with the official Rust
//! SDK client (rmcp) through factory_engine::mcp.

use std::sync::Arc;

use axum::Router;
use change_factory::{ChangePlan, EvalMismatch, Model, Regulation, RegulationIssue, Rules, Ticket};
use serde_json::{Value, json};

/// The engine's own MCP server listens on loopback in the test.
const LOCAL: factory_engine::mcp::McpClient =
    factory_engine::mcp::McpClient::new(factory_engine::egress::Egress::AllowLoopback);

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

struct NoDesigner;
impl factory_engine::workflows::Designer for NoDesigner {
    fn draft(&self, _: &str, _: Value) -> Result<Value, String> {
        Err("not used".into())
    }
}

async fn serve(app: Router) -> String {
    let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
    let base = format!("http://{}", listener.local_addr().unwrap());
    tokio::spawn(async move { axum::serve(listener, app).await.unwrap() });
    base
}

async fn issue_key(base: &str, name: &str, scopes: &[&str]) -> String {
    let reply: Value = reqwest::Client::new()
        .post(format!("{base}/api/mcp/keys"))
        .header("x-factory-user", "%D0%90%D0%B4%D0%B0")
        .json(&json!({"name": name, "scopes": scopes}))
        .send()
        .await
        .unwrap()
        .json()
        .await
        .unwrap();
    reply["token"]
        .as_str()
        .expect("token shown once")
        .to_owned()
}

#[tokio::test(flavor = "multi_thread")]
async fn agents_use_the_center_through_mcp_with_scoped_keys() {
    let dir = tempfile::tempdir().unwrap();
    let root = dir.path().to_path_buf();
    factory_engine::demo::seed(&root.join("workspace")).unwrap();
    factory_engine::process::seed_demo(&root).unwrap();
    let engine =
        factory_engine::Engine::new(root.join("records"), root.join("workspace"), Arc::new(Idle))
            .unwrap();
    let api = engine
        .clone()
        .router()
        .merge(factory_engine::process::router(root.clone()).unwrap())
        .merge(factory_engine::improvements::router(root.clone(), engine.clone(), None).unwrap())
        .merge(
            factory_engine::workflows::router(root.clone(), engine, Arc::new(NoDesigner)).unwrap(),
        )
        .merge(factory_engine::process_map::router(root.clone()))
        .merge(factory_engine::templates::router(root.clone()).unwrap());
    let app = api
        .clone()
        .merge(factory_engine::mcp_server::router(root.clone(), api).unwrap());
    let base = serve(app).await;
    let url = format!("{base}/mcp");

    let reader = issue_key(&base, "assistant", &["read"]).await;
    let tools = LOCAL.list_tools(&url, Some(reader.clone())).await.unwrap();
    let names: Vec<(&str, bool)> = tools.iter().map(|t| (t.name.as_str(), t.writes)).collect();
    assert!(names.contains(&("get_insights", false)), "{names:?}");
    assert!(
        names.contains(&("submit_change_request", true)),
        "{names:?}"
    );

    let insights = LOCAL
        .call_tool(
            &url,
            Some(reader.clone()),
            "get_insights",
            json!({"log": "demo-tickets", "model": "demo-regulation"}),
        )
        .await
        .unwrap();
    let items = insights["items"].as_array().expect("aggregated insights");
    assert!(
        items
            .iter()
            .any(|i| i["kind"] == "reassignment" && i["recommendation"]["factory"] == "changes")
    );

    let refused = LOCAL
        .call_tool(
            &url,
            Some(reader.clone()),
            "submit_change_request",
            json!({"text": "x"}),
        )
        .await;
    assert!(
        refused.unwrap_err().contains("write"),
        "a read key cannot change anything"
    );

    let map = LOCAL
        .call_tool(
            &url,
            Some(reader.clone()),
            "get_process_map",
            json!({"log": "demo-tickets", "model": "demo-regulation"}),
        )
        .await
        .unwrap();
    assert!(map["coverage"]["insights"].as_u64().unwrap() > 0, "{map}");
    assert!(
        map["replay"]["cases"].as_array().unwrap().is_empty(),
        "agents get the map without the replay"
    );

    let reassignment = items.iter().find(|i| i["kind"] == "reassignment").unwrap();
    let advice = LOCAL.call_tool(
        &url,
        Some(reader.clone()),
        "recommend_automations",
        json!({"log": "demo-tickets", "insight": reassignment["id"], "model": "demo-regulation"}),
    )
    .await
    .unwrap();
    assert_eq!(
        advice["items"][0]["template"]["id"], "handoff-signal",
        "{advice}"
    );
    let draft = LOCAL.call_tool(
        &url,
        Some(reader.clone()),
        "apply_automation_template",
        json!({"template": "handoff-signal", "log": "demo-tickets", "place": advice["items"][0]["place"]}),
    )
    .await
    .unwrap();
    assert_eq!(draft["workflow"]["template"], "handoff-signal");

    let writer = issue_key(&base, "assistant-writer", &["read", "write"]).await;
    let created = LOCAL
        .call_tool(
            &url,
            Some(writer.clone()),
            "submit_change_request",
            json!({"text": "Квоты GPU больше 8 направлять в Capacity"}),
        )
        .await
        .unwrap();
    assert_eq!(created["status"], "running");

    // Assistants create automations too (with the write scope), under the
    // same rules: the key's name is the author, secrets stay with administrators.
    let hook = json!({"id": "from-assistant", "name": "От ассистента", "trigger": {"kind": "webhook"}, "start": "n",
        "nodes": [{"id": "n", "kind": "notify", "url": "{{ secrets.NOTIFY_HOOK }}", "text": "Кейс {{ trigger.body.case_id }}", "next": null}]});
    let saved = LOCAL
        .call_tool(
            &url,
            Some(writer.clone()),
            "save_workflow",
            json!({"workflow": hook}),
        )
        .await
        .unwrap();
    assert_eq!(saved["workflow"]["id"], "from-assistant");
    let refused = LOCAL
        .call_tool(
            &url,
            Some(reader.clone()),
            "save_workflow",
            json!({"workflow": hook}),
        )
        .await;
    assert!(refused.unwrap_err().contains("write"));
    // Webhook tokens are not handed to assistants.
    let listed = LOCAL
        .call_tool(&url, Some(reader.clone()), "list_workflows", json!({}))
        .await
        .unwrap();
    assert!(!listed.to_string().contains("/hooks/"), "{listed}");
    assert!(listed.to_string().contains("from-assistant"));
    let rework = items.iter().find(|i| i["kind"] == "rework").unwrap();
    let task = LOCAL
        .call_tool(
            &url,
            Some(writer.clone()),
            "create_improvement",
            json!({"log": "demo-tickets", "model": "demo-regulation", "insight": rework["id"]}),
        )
        .await
        .unwrap();
    assert_eq!(task["created_by"], "MCP: assistant-writer");

    // Key names are plain names: nothing that could pose as an e-mail.
    let posing = reqwest::Client::new()
        .post(format!("{base}/api/mcp/keys"))
        .json(&json!({"name": "<boss@example.test>", "scopes": ["read"]}))
        .send()
        .await
        .unwrap();
    assert_eq!(posing.status(), 422);

    assert!(
        LOCAL
            .list_tools(&url, Some("sf_mcp_wrong".into()))
            .await
            .is_err(),
        "unknown keys are refused"
    );
    let keys: Value = reqwest::get(format!("{base}/api/mcp/keys"))
        .await
        .unwrap()
        .json()
        .await
        .unwrap();
    assert_eq!(keys.as_array().unwrap().len(), 2);
    assert!(
        !keys.to_string().contains("sf_mcp_"),
        "tokens are never listed"
    );
    assert_eq!(keys[0]["created_by"], "Ада");

    // Browsers on other origins are refused even with a key (DNS rebinding).
    let client = reqwest::Client::new();
    let ping = json!({"jsonrpc": "2.0", "id": 1, "method": "ping"});
    let foreign = client
        .post(&url)
        .bearer_auth(&writer)
        .header("origin", "http://evil.example")
        .json(&ping)
        .send()
        .await
        .unwrap();
    assert_eq!(foreign.status(), 403);
    let anonymous = client.post(&url).json(&ping).send().await.unwrap();
    assert_eq!(anonymous.status(), 401);

    // The center's own numbers for Prometheus.
    let metrics = reqwest::get(format!("{base}/metrics"))
        .await
        .unwrap()
        .text()
        .await
        .unwrap();
    for line in [
        "factory_mcp_tool_calls_total{tool=\"get_insights\",result=\"ok\"} 1",
        "factory_mcp_tool_calls_total{tool=\"submit_change_request\",result=\"refused\"} 1",
        "factory_mcp_keys{scope=\"write\"} 1",
        "factory_templates{source=\"builtin\"} 6",
        "factory_workflows 1",
    ] {
        assert!(metrics.contains(line), "{line} in\n{metrics}");
    }

    // Names are unique; a revoked key stops working at once.
    let duplicate = client
        .post(format!("{base}/api/mcp/keys"))
        .json(&json!({"name": "assistant", "scopes": ["read"]}))
        .send()
        .await
        .unwrap();
    assert_eq!(duplicate.status(), 409);
    let name = keys[1]["name"].as_str().unwrap();
    let revoked = client
        .delete(format!("{base}/api/mcp/keys/{name}"))
        .send()
        .await
        .unwrap();
    assert_eq!(revoked.status(), 204);
    assert!(
        LOCAL.list_tools(&url, Some(writer)).await.is_err(),
        "the revoked key is refused"
    );
}
