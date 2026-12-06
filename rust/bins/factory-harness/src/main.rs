//! Fixed release workflow. The parent owns the task store and existing build adapters.

use anyhow::{Context, Result, anyhow, ensure};
use serde_json::{Value, json};
use std::io::{self, Write};
use workflow_engine::{
    Catalog, Connectors, ExecutionStatus, HttpRequest, HttpResponse, Secrets, ToolInfo, Workflow,
};

fn exchange(step: &str, data: Value) -> Result<Value> {
    println!("{}", json!({"step":step,"data":data}));
    io::stdout().flush()?;
    let mut line = String::new();
    ensure!(
        io::stdin().read_line(&mut line)? > 0,
        "task worker disconnected"
    );
    let reply: Value = serde_json::from_str(&line)?;
    if let Some(message) = reply["error"].as_str() {
        return Err(anyhow!("{message}"));
    }
    reply
        .get("result")
        .cloned()
        .context("missing worker result")
}

struct Task;
impl Connectors for Task {
    fn http(&self, _: &HttpRequest) -> Result<HttpResponse, String> {
        Err("HTTP connector unavailable".into())
    }
    fn submit_change(&self, _: &str) -> Result<String, String> {
        Err("change connector unavailable".into())
    }
    fn call_tool(&self, server: &str, tool: &str, _: &Value) -> Result<Value, String> {
        if server != "factory" {
            return Err("unknown connector".into());
        }
        let result = match tool {
            "generate" | "release" => exchange(tool, Value::Null),
            "kata" => exchange(tool, Value::Null).and_then(|evidence| {
                let digest = evidence["sha256"].as_str().unwrap_or_default();
                ensure!(
                    evidence["runtime"] == "kata-clh"
                        && evidence["ok"] == true
                        && evidence["health_status"] == 200
                        && evidence["root_status"] == 200
                        && evidence["sandbox_id"]
                            .as_str()
                            .is_some_and(|s| !s.is_empty())
                        && digest.len() == 64
                        && digest.bytes().all(|c| c.is_ascii_hexdigit()),
                    "Kata evidence missing or incomplete"
                );
                Ok(evidence)
            }),
            _ => Err(anyhow!("unknown release step")),
        };
        result.map_err(|error| error.to_string())
    }
}

fn main() -> Result<()> {
    let task = std::env::args().nth(1).context("task id required")?;
    ensure!(
        task.len() == 12 && task.bytes().all(|c| c.is_ascii_alphanumeric()),
        "invalid task id"
    );
    let flow: Workflow = serde_json::from_value(json!({
        "id":"development-release","name":"Выпуск в development","trigger":{"kind":"manual"},"start":"authorize",
        "nodes":[
            {"id":"authorize","kind":"approval","message":"Выпустить в development","then":"generate"},
            {"id":"generate","kind":"mcp","server":"factory","tool":"generate","arguments":{},"next":"kata"},
            {"id":"kata","kind":"mcp","server":"factory","tool":"kata","arguments":{},"next":"release"},
            {"id":"release","kind":"mcp","server":"factory","tool":"release","arguments":{}}
        ]
    }))?;
    let mut catalog = Catalog::default();
    for tool in ["generate", "kata", "release"] {
        catalog.add(
            "factory",
            tool,
            ToolInfo {
                writes: true,
                schema: json!({"type":"object","properties":{}}),
            },
        );
    }
    let secrets = Secrets::default();
    let pending = workflow_engine::run(&flow, &catalog, &task, Value::Null, &Task, &secrets);
    ensure!(
        pending.status == ExecutionStatus::WaitingApproval,
        "workflow did not reach authorization"
    );
    // This binary is started only by the explicit 'release to development' action.
    let result =
        workflow_engine::resume(&flow, &catalog, pending, true, "operator", &Task, &secrets);
    println!("{}", json!({"execution":result}));
    ensure!(
        result.status == ExecutionStatus::Succeeded,
        "{}",
        result.error.unwrap_or_default()
    );
    Ok(())
}
