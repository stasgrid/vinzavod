//! Workflow engine for integration automations, with n8n as a reference:
//! a graph of nodes started by a trigger; templates over the trigger, node
//! outputs and secrets; conditions; HTTP and MCP tool calls; approvals that
//! pause the run until a person decides; requests to the change factory.
//! Every external call goes through the `Connectors` port.

use std::collections::{BTreeMap, BTreeSet};
use std::time::{Duration, SystemTime, UNIX_EPOCH};

use serde::{Deserialize, Serialize};
use serde_json::{Map, Value, json};

/// Steps per execution before it is stopped (protects against cycles).
pub const MAX_STEPS: usize = 200;
/// Bounds of an HTTP node's retries, so one execution cannot hang for hours.
pub const MAX_RETRIES: u32 = 5;
pub const MAX_RETRY_DELAY_MS: u64 = 30_000;

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct Workflow {
    pub id: String,
    pub name: String,
    pub trigger: Trigger,
    pub start: String,
    pub nodes: Vec<Node>,
    /// Where in a process the workflow acts: shown on the live process map.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub anchor: Option<Anchor>,
    /// The catalog template the workflow was made from, if any.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub template: Option<String>,
    /// A paused workflow ignores its webhook and schedule.
    #[serde(default, skip_serializing_if = "std::ops::Not::not")]
    pub disabled: bool,
}

impl Workflow {
    /// Whether the node does something outside the run: HTTP, notification,
    /// MCP tool or change request.
    pub fn acts(&self, node: &str) -> bool {
        self.nodes.iter().find(|n| n.id == node).is_some_and(|n| {
            matches!(
                n.step,
                Step::Http { .. }
                    | Step::Notify { .. }
                    | Step::Mcp { .. }
                    | Step::ChangeRequest { .. }
            )
        })
    }

    /// Whether an execution went past the conditions: it reached an acting
    /// node (successfully or not) or waits for a human decision.
    pub fn triggered(&self, execution: &Execution) -> bool {
        execution.status == ExecutionStatus::WaitingApproval
            || execution.steps.iter().any(|s| self.acts(&s.node))
    }
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct Anchor {
    /// The process-mining event log of the process.
    pub log: String,
    pub place: Place,
    /// The insight the workflow was drafted from, if any.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub insight: Option<String>,
}

/// A spot on a process map.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(tag = "kind", rename_all = "snake_case")]
pub enum Place {
    Activity {
        activity: String,
    },
    Transition {
        from: String,
        to: String,
    },
    /// Work passing from one team to another.
    Handoff {
        from: String,
        to: String,
    },
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(tag = "kind", rename_all = "snake_case")]
pub enum Trigger {
    Manual,
    /// POST /hooks/{workflow}/{token}; the request becomes `trigger`.
    Webhook {
        /// A template over the request (e.g. `{{ trigger.body.case_id }}`):
        /// an event with a key seen within `dedupe_hours` is not run again.
        #[serde(default, skip_serializing_if = "Option::is_none")]
        dedupe_key: Option<String>,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        dedupe_hours: Option<u32>,
    },
    Schedule {
        every_minutes: u32,
    },
    /// Once a day at `at` (HH:MM) local time; Moscow (UTC+3) by default.
    Daily {
        at: String,
        #[serde(default)]
        weekdays_only: bool,
        #[serde(default = "moscow")]
        utc_offset_minutes: i32,
    },
}

fn moscow() -> i32 {
    180
}

/// Hours and minutes of an `HH:MM` time of day.
pub fn time_of_day(at: &str) -> Option<(u32, u32)> {
    let (h, m) = at.split_once(':')?;
    let (h, m): (u32, u32) = (h.parse().ok()?, m.parse().ok()?);
    (h < 24 && m < 60 && at.len() == 5).then_some((h, m))
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct Node {
    pub id: String,
    #[serde(flatten)]
    pub step: Step,
    /// Where to go when the step fails; its error is `{{ nodes.ID.error }}`.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub on_error: Option<String>,
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(tag = "kind", rename_all = "snake_case")]
pub enum Step {
    Http {
        method: String,
        url: String,
        #[serde(default)]
        headers: BTreeMap<String, String>,
        #[serde(default)]
        body: Option<Value>,
        #[serde(default)]
        retries: u32,
        #[serde(default = "default_delay")]
        retry_delay_ms: u64,
        #[serde(default)]
        next: Option<String>,
    },
    Condition {
        rule: Rule,
        #[serde(default)]
        then: Option<String>,
        #[serde(default, rename = "else")]
        otherwise: Option<String>,
    },
    Set {
        #[serde(default)]
        fields: Map<String, Value>,
        #[serde(default)]
        next: Option<String>,
    },
    /// Pauses the run until a person approves or rejects it in the portal.
    Approval {
        message: String,
        #[serde(default)]
        then: Option<String>,
        #[serde(default, rename = "else")]
        otherwise: Option<String>,
    },
    /// POST {"text": …} to an incoming webhook (Mattermost, Slack and compatible).
    Notify {
        url: String,
        text: String,
        #[serde(default)]
        next: Option<String>,
    },
    /// A tool of an MCP server from the center's registry.
    Mcp {
        server: String,
        tool: String,
        #[serde(default)]
        arguments: Value,
        #[serde(default)]
        next: Option<String>,
    },
    ChangeRequest {
        text: String,
        #[serde(default)]
        next: Option<String>,
    },
    /// Pauses the run for a while (kept on disk, survives restarts).
    Wait {
        minutes: u64,
        #[serde(default)]
        next: Option<String>,
    },
}

/// The longest wait: 30 days.
pub const MAX_WAIT_MINUTES: u64 = 30 * 24 * 60;

fn default_delay() -> u64 {
    1000
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct Rule {
    pub left: Value,
    pub op: Op,
    #[serde(default)]
    pub right: Value,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Op {
    Eq,
    Ne,
    Gt,
    Lt,
    Contains,
    Exists,
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct HttpRequest {
    pub method: String,
    pub url: String,
    pub headers: BTreeMap<String, String>,
    pub body: Option<Value>,
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct HttpResponse {
    pub status: u16,
    pub body: Value,
}

/// Everything the engine does outside itself.
pub trait Connectors: Send + Sync {
    fn http(&self, request: &HttpRequest) -> Result<HttpResponse, String>;
    fn call_tool(&self, server: &str, tool: &str, arguments: &Value) -> Result<Value, String>;
    fn submit_change(&self, text: &str) -> Result<String, String>;
}

/// A tool allowed by the center's registry.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct ToolInfo {
    /// Changes something in the system (needs an approval before it).
    pub writes: bool,
    /// JSON Schema of the arguments (`tools/list` inputSchema).
    pub schema: Value,
}

/// Allowed MCP tools by server.
#[derive(Clone, Debug, Default, PartialEq, Serialize, Deserialize)]
pub struct Catalog {
    pub servers: BTreeMap<String, BTreeMap<String, ToolInfo>>,
}

impl Catalog {
    pub fn add(&mut self, server: &str, tool: &str, info: ToolInfo) {
        self.servers
            .entry(server.to_owned())
            .or_default()
            .insert(tool.to_owned(), info);
    }

    pub fn get(&self, server: &str, tool: &str) -> Option<&ToolInfo> {
        self.servers.get(server)?.get(tool)
    }
}

/// Named secrets; their values are masked in every execution record.
#[derive(Clone, Default)]
pub struct Secrets {
    values: BTreeMap<String, String>,
}

impl Secrets {
    pub fn from_pairs<'a>(pairs: impl IntoIterator<Item = (&'a str, &'a str)>) -> Self {
        Secrets {
            values: pairs
                .into_iter()
                .map(|(k, v)| (k.to_owned(), v.to_owned()))
                .collect(),
        }
    }

    /// `NAME=value` lines; the file must not be readable by group or others.
    pub fn from_file(path: &std::path::Path) -> Result<Self, String> {
        use std::os::unix::fs::PermissionsExt;
        let Ok(metadata) = std::fs::metadata(path) else {
            return Ok(Secrets::default());
        };
        // Group read is how Kubernetes hands secret files to a container's fsGroup.
        if metadata.permissions().mode() & 0o007 != 0 {
            return Err(format!(
                "{}: файл секретов не должен быть доступен остальным (права 600 или 640)",
                path.display()
            ));
        }
        let text = std::fs::read_to_string(path).map_err(|e| format!("{}: {e}", path.display()))?;
        let values = text
            .lines()
            .filter(|l| !l.trim().is_empty() && !l.trim_start().starts_with('#'))
            .filter_map(|l| l.split_once('='))
            .map(|(k, v)| (k.trim().to_owned(), v.trim().to_owned()))
            .collect();
        Ok(Secrets { values })
    }

    /// The value of a named secret, for connectors (never for records).
    pub fn value(&self, name: &str) -> Option<String> {
        self.values.get(name).cloned()
    }

    pub fn names(&self) -> Vec<String> {
        self.values.keys().cloned().collect()
    }

    fn as_value(&self) -> Value {
        Value::Object(
            self.values
                .iter()
                .map(|(k, v)| (k.clone(), Value::String(v.clone())))
                .collect(),
        )
    }

    fn mask_text(&self, text: &str) -> String {
        let mut masked = text.to_owned();
        for value in self.values.values().filter(|v| v.len() >= 4) {
            masked = masked.replace(value.as_str(), "***");
        }
        masked
    }

    fn mask(&self, value: &Value) -> Value {
        match value {
            Value::String(s) => Value::String(self.mask_text(s)),
            Value::Array(items) => Value::Array(items.iter().map(|v| self.mask(v)).collect()),
            Value::Object(map) => {
                Value::Object(map.iter().map(|(k, v)| (k.clone(), self.mask(v))).collect())
            }
            other => other.clone(),
        }
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum ExecutionStatus {
    Running,
    Succeeded,
    Failed,
    WaitingApproval,
    /// Paused at a wait node until `resume_at_ms`.
    WaitingTimer,
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct StepRecord {
    pub node: String,
    pub started_ms: u64,
    pub finished_ms: u64,
    pub ok: bool,
    pub output: Value,
    pub error: Option<String>,
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct Execution {
    pub id: String,
    pub workflow: String,
    pub status: ExecutionStatus,
    pub trigger: Value,
    pub steps: Vec<StepRecord>,
    /// Output of each finished node (secrets masked).
    pub outputs: BTreeMap<String, Value>,
    /// The approval node the run is waiting at.
    pub waiting: Option<String>,
    pub approval_message: Option<String>,
    pub error: Option<String>,
    pub started_ms: u64,
    pub finished_ms: Option<u64>,
    /// When a run paused at a wait node continues.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub resume_at_ms: Option<u64>,
    /// The webhook event's deduplication key, if the workflow has one.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub dedupe_key: Option<String>,
    /// The execution this one repeats.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub rerun_of: Option<String>,
}

/// A template rendered as text (e.g. a deduplication key over the trigger).
pub fn render_text(template: &str, context: &Value) -> String {
    text_of(&render(&Value::String(template.to_owned()), context))
}

fn now_ms() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default()
        .as_millis() as u64
}

/// Starts a run of the workflow with the trigger's input.
pub fn run(
    workflow: &Workflow,
    catalog: &Catalog,
    id: &str,
    trigger: Value,
    connectors: &dyn Connectors,
    secrets: &Secrets,
) -> Execution {
    let execution = Execution {
        id: id.to_owned(),
        workflow: workflow.id.clone(),
        status: ExecutionStatus::Running,
        trigger: secrets.mask(&trigger),
        steps: Vec::new(),
        outputs: BTreeMap::new(),
        waiting: None,
        approval_message: None,
        error: None,
        started_ms: now_ms(),
        finished_ms: None,
        resume_at_ms: None,
        dedupe_key: None,
        rerun_of: None,
    };
    // The unmasked trigger is only used for templates in this call.
    advance(
        workflow,
        catalog,
        execution,
        Some(workflow.start.clone()),
        &trigger,
        connectors,
        secrets,
    )
}

/// Continues a run waiting for approval with a person's decision.
pub fn resume(
    workflow: &Workflow,
    catalog: &Catalog,
    mut execution: Execution,
    approved: bool,
    by: &str,
    connectors: &dyn Connectors,
    secrets: &Secrets,
) -> Execution {
    let Some(node_id) = execution
        .waiting
        .take()
        .filter(|_| execution.status == ExecutionStatus::WaitingApproval)
    else {
        return execution;
    };
    let next = match workflow
        .nodes
        .iter()
        .find(|n| n.id == node_id)
        .map(|n| &n.step)
    {
        Some(Step::Approval {
            then, otherwise, ..
        }) => {
            if approved {
                then.clone()
            } else {
                otherwise.clone()
            }
        }
        _ => {
            return fail(
                execution,
                &node_id,
                "узел согласования не найден в workflow".into(),
                secrets,
            );
        }
    };
    let output = json!({"decision": if approved { "approved" } else { "rejected" }, "by": by});
    let at = now_ms();
    execution.steps.push(StepRecord {
        node: node_id.clone(),
        started_ms: at,
        finished_ms: at,
        ok: true,
        output: output.clone(),
        error: None,
    });
    execution.outputs.insert(node_id, output);
    execution.status = ExecutionStatus::Running;
    execution.approval_message = None;
    let trigger = execution.trigger.clone();
    advance(
        workflow, catalog, execution, next, &trigger, connectors, secrets,
    )
}

/// Continues a run paused at a wait node once its time has come (`now`).
pub fn wake(
    workflow: &Workflow,
    catalog: &Catalog,
    mut execution: Execution,
    now: u64,
    connectors: &dyn Connectors,
    secrets: &Secrets,
) -> Execution {
    if execution.status != ExecutionStatus::WaitingTimer
        || execution.resume_at_ms.is_some_and(|at| at > now)
    {
        return execution;
    }
    let Some(node_id) = execution.waiting.take() else {
        return execution;
    };
    let next = match workflow
        .nodes
        .iter()
        .find(|n| n.id == node_id)
        .map(|n| &n.step)
    {
        Some(Step::Wait { next, .. }) => next.clone(),
        _ => {
            return fail(
                execution,
                &node_id,
                "узел ожидания не найден в workflow".into(),
                secrets,
            );
        }
    };
    let at = now_ms();
    let output = json!({"waited_until_ms": execution.resume_at_ms});
    execution.steps.push(StepRecord {
        node: node_id.clone(),
        started_ms: at,
        finished_ms: at,
        ok: true,
        output: output.clone(),
        error: None,
    });
    execution.outputs.insert(node_id, output);
    execution.status = ExecutionStatus::Running;
    execution.resume_at_ms = None;
    let trigger = execution.trigger.clone();
    advance(
        workflow, catalog, execution, next, &trigger, connectors, secrets,
    )
}

fn fail(mut execution: Execution, node: &str, error: String, secrets: &Secrets) -> Execution {
    execution.status = ExecutionStatus::Failed;
    execution.error = Some(secrets.mask_text(&format!("узел «{node}»: {error}")));
    execution.finished_ms = Some(now_ms());
    execution
}

fn advance(
    workflow: &Workflow,
    catalog: &Catalog,
    mut execution: Execution,
    mut current: Option<String>,
    trigger: &Value,
    connectors: &dyn Connectors,
    secrets: &Secrets,
) -> Execution {
    while let Some(id) = current {
        if execution.steps.len() >= MAX_STEPS {
            return fail(
                execution,
                &id,
                format!("превышен лимит шагов ({MAX_STEPS})"),
                secrets,
            );
        }
        let Some(node) = workflow.nodes.iter().find(|n| n.id == id) else {
            return fail(execution, &id, "узел не найден".into(), secrets);
        };
        let context = json!({
            "trigger": trigger,
            "nodes": execution.outputs,
            "secrets": secrets.as_value(),
        });
        if let Step::Wait { minutes, .. } = &node.step {
            execution.status = ExecutionStatus::WaitingTimer;
            execution.waiting = Some(id);
            execution.resume_at_ms = Some(now_ms() + (*minutes).min(MAX_WAIT_MINUTES) * 60_000);
            return execution;
        }
        if let Step::Approval { message, .. } = &node.step {
            execution.status = ExecutionStatus::WaitingApproval;
            execution.waiting = Some(id);
            execution.approval_message = Some(
                secrets.mask_text(&text_of(&render(&Value::String(message.clone()), &context))),
            );
            return execution;
        }
        // The approval rule at run time: the tool may have become "changing"
        // after the workflow was saved.
        if let Step::Mcp { server, tool, .. } = &node.step
            && catalog.get(server, tool).is_some_and(|t| t.writes)
            && !approved_in(&execution)
        {
            return fail(
                execution,
                &id,
                format!(
                    "{server}/{tool} изменяет данные и не вызывается без согласования человеком в этом исполнении"
                ),
                secrets,
            );
        }
        let started = now_ms();
        match execute(&node.step, catalog, &context, connectors) {
            Ok((output, next)) => {
                let output = secrets.mask(&output);
                execution.steps.push(StepRecord {
                    node: id.clone(),
                    started_ms: started,
                    finished_ms: now_ms(),
                    ok: true,
                    output: output.clone(),
                    error: None,
                });
                execution.outputs.insert(id, output);
                current = next;
            }
            Err(error) => {
                let masked = secrets.mask_text(&error);
                execution.steps.push(StepRecord {
                    node: id.clone(),
                    started_ms: started,
                    finished_ms: now_ms(),
                    ok: false,
                    output: Value::Null,
                    error: Some(masked.clone()),
                });
                if let Some(branch) = &node.on_error {
                    execution.outputs.insert(id, json!({"error": masked}));
                    current = Some(branch.clone());
                    continue;
                }
                return fail(execution, &id, masked, secrets);
            }
        }
    }
    execution.status = ExecutionStatus::Succeeded;
    execution.finished_ms = Some(now_ms());
    execution
}

/// Nodes that use a secret anywhere but as the whole address of an HTTP or
/// notification step — where it could be carried to another destination
/// (a URL of one's own, a header, a body, a text, a field).
pub fn secrets_beyond_destination(workflow: &Workflow) -> Vec<String> {
    fn mentions(value: &Value) -> bool {
        match value {
            Value::String(s) => s
                .split("{{")
                .skip(1)
                .any(|part| part.trim_start().starts_with("secrets.")),
            Value::Array(items) => items.iter().any(mentions),
            Value::Object(map) => map.values().any(mentions),
            _ => false,
        }
    }
    let whole = |url: &str| {
        let url = url.trim();
        url.starts_with("{{")
            && url.ends_with("}}")
            && url[2..url.len() - 2].trim().starts_with("secrets.")
            && url.matches("{{").count() == 1
    };
    workflow
        .nodes
        .iter()
        .filter(|node| {
            let mut value = serde_json::to_value(&node.step).unwrap_or(Value::Null);
            if let (Step::Http { url, .. } | Step::Notify { url, .. }, Some(map)) =
                (&node.step, value.as_object_mut())
                && whole(url)
            {
                map.remove("url");
            }
            mentions(&value)
        })
        .map(|node| node.id.clone())
        .collect()
}

/// Whether a person approved something in this run.
fn approved_in(execution: &Execution) -> bool {
    execution
        .outputs
        .values()
        .any(|o| o["decision"] == "approved")
}

fn execute(
    step: &Step,
    catalog: &Catalog,
    context: &Value,
    connectors: &dyn Connectors,
) -> Result<(Value, Option<String>), String> {
    let text = |template: &str| text_of(&render(&Value::String(template.to_owned()), context));
    match step {
        Step::Http {
            method,
            url,
            headers,
            body,
            retries,
            retry_delay_ms,
            next,
        } => {
            let request = HttpRequest {
                method: method.to_uppercase(),
                url: text(url),
                headers: headers.iter().map(|(k, v)| (k.clone(), text(v))).collect(),
                body: body.as_ref().map(|b| render(b, context)),
            };
            let response = call_with_retries(connectors, &request, *retries, *retry_delay_ms)?;
            Ok((
                json!({"status": response.status, "body": response.body, "url": request.url}),
                next.clone(),
            ))
        }
        Step::Notify {
            url,
            text: message,
            next,
        } => {
            let request = HttpRequest {
                method: "POST".into(),
                url: text(url),
                headers: BTreeMap::from([(
                    "content-type".to_owned(),
                    "application/json".to_owned(),
                )]),
                body: Some(json!({"text": text(message)})),
            };
            let response = call_with_retries(connectors, &request, 2, 500)?;
            Ok((
                json!({"status": response.status, "url": request.url}),
                next.clone(),
            ))
        }
        Step::Condition {
            rule,
            then,
            otherwise,
        } => {
            let result = evaluate(rule, context);
            Ok((
                json!({"result": result}),
                if result {
                    then.clone()
                } else {
                    otherwise.clone()
                },
            ))
        }
        Step::Set { fields, next } => Ok((
            render(&Value::Object(fields.clone()), context),
            next.clone(),
        )),
        Step::Mcp {
            server,
            tool,
            arguments,
            next,
        } => {
            let info = catalog.get(server, tool).ok_or_else(|| {
                format!("инструмента {server}/{tool} нет среди разрешённых в реестре")
            })?;
            let arguments = render(arguments, context);
            check_arguments(&info.schema, &arguments)?;
            let result = connectors
                .call_tool(server, tool, &arguments)
                .map_err(|e| format!("{server}/{tool}: {e}"))?;
            Ok((result, next.clone()))
        }
        Step::ChangeRequest {
            text: request,
            next,
        } => {
            let change = connectors.submit_change(&text(request))?;
            Ok((json!({"change_id": change}), next.clone()))
        }
        Step::Approval { .. } | Step::Wait { .. } => {
            unreachable!("approvals and waits pause before execution")
        }
    }
}

fn call_with_retries(
    connectors: &dyn Connectors,
    request: &HttpRequest,
    retries: u32,
    delay_ms: u64,
) -> Result<HttpResponse, String> {
    let mut last = String::new();
    for attempt in 0..=retries {
        if attempt > 0 && delay_ms > 0 {
            std::thread::sleep(Duration::from_millis(delay_ms));
        }
        match connectors.http(request) {
            Ok(response) if (200..300).contains(&response.status) => return Ok(response),
            Ok(response) => last = format!("HTTP {}", response.status),
            Err(error) => last = error,
        }
    }
    Err(format!(
        "{} {} не удался после {} попыток: {last}",
        request.method,
        request.url,
        retries + 1
    ))
}

/// Required fields and basic types from a JSON Schema (`tools/list` inputSchema).
fn check_arguments(schema: &Value, arguments: &Value) -> Result<(), String> {
    let object = arguments
        .as_object()
        .ok_or("аргументы должны быть объектом")?;
    for field in schema["required"]
        .as_array()
        .into_iter()
        .flatten()
        .filter_map(Value::as_str)
    {
        if object.get(field).is_none_or(Value::is_null) {
            return Err(format!("не задан обязательный аргумент «{field}»"));
        }
    }
    for (field, value) in object {
        let Some(expected) = schema["properties"][field]["type"].as_str() else {
            continue;
        };
        let fits = match expected {
            "string" => value.is_string(),
            "integer" => value.is_i64() || value.is_u64(),
            "number" => value.is_number(),
            "boolean" => value.is_boolean(),
            "object" => value.is_object(),
            "array" => value.is_array(),
            _ => true,
        };
        if !fits {
            return Err(format!("аргумент «{field}» должен быть типа {expected}"));
        }
    }
    Ok(())
}

fn evaluate(rule: &Rule, context: &Value) -> bool {
    let (left, right) = (render(&rule.left, context), render(&rule.right, context));
    let number = |v: &Value| {
        v.as_f64()
            .or_else(|| v.as_str().and_then(|s| s.trim().parse().ok()))
    };
    match rule.op {
        Op::Exists => !left.is_null(),
        Op::Eq => match (number(&left), number(&right)) {
            (Some(a), Some(b)) => a == b,
            _ => left == right,
        },
        Op::Ne => match (number(&left), number(&right)) {
            (Some(a), Some(b)) => a != b,
            _ => left != right,
        },
        Op::Gt => matches!((number(&left), number(&right)), (Some(a), Some(b)) if a > b),
        Op::Lt => matches!((number(&left), number(&right)), (Some(a), Some(b)) if a < b),
        Op::Contains => match &left {
            Value::String(s) => s.contains(&text_of(&right)),
            Value::Array(items) => items.contains(&right),
            _ => false,
        },
    }
}

/// `{{ path }}` templates: a string that is exactly one template takes the
/// referenced value with its type; otherwise values are interpolated as text.
pub fn render(value: &Value, context: &Value) -> Value {
    match value {
        Value::String(s) => {
            let trimmed = s.trim();
            if let Some(path) = trimmed
                .strip_prefix("{{")
                .and_then(|t| t.strip_suffix("}}"))
                && !path.contains("{{")
                && !path.contains("}}")
            {
                return lookup(context, path.trim()).cloned().unwrap_or(Value::Null);
            }
            let mut out = String::new();
            let mut rest = s.as_str();
            while let Some(open) = rest.find("{{") {
                let Some(close) = rest[open..].find("}}") else {
                    break;
                };
                out.push_str(&rest[..open]);
                let path = rest[open + 2..open + close].trim();
                out.push_str(&lookup(context, path).map(text_of).unwrap_or_default());
                rest = &rest[open + close + 2..];
            }
            out.push_str(rest);
            Value::String(out)
        }
        Value::Array(items) => Value::Array(items.iter().map(|v| render(v, context)).collect()),
        Value::Object(map) => Value::Object(
            map.iter()
                .map(|(k, v)| (k.clone(), render(v, context)))
                .collect(),
        ),
        other => other.clone(),
    }
}

fn lookup<'a>(context: &'a Value, path: &str) -> Option<&'a Value> {
    path.split('.').try_fold(context, |value, key| match value {
        Value::Object(map) => map.get(key),
        Value::Array(items) => items.get(key.parse::<usize>().ok()?),
        _ => None,
    })
}

fn text_of(value: &Value) -> String {
    match value {
        Value::String(s) => s.clone(),
        Value::Null => String::new(),
        other => other.to_string(),
    }
}

/// Checks a workflow before it is saved: references, the registry, and the
/// center's rule that a tool which changes something runs only after an approval.
pub fn validate(workflow: &Workflow, catalog: &Catalog) -> Result<(), Vec<String>> {
    let mut errors = Vec::new();
    let ids: BTreeSet<&str> = workflow.nodes.iter().map(|n| n.id.as_str()).collect();
    if ids.len() != workflow.nodes.len() {
        errors.push("идентификаторы узлов повторяются".into());
    }
    if !ids.contains(workflow.start.as_str()) {
        errors.push(format!("стартовый узел «{}» не найден", workflow.start));
    }
    for node in &workflow.nodes {
        for target in successors(&node.step) {
            if !ids.contains(target.as_str()) {
                errors.push(format!(
                    "узел «{}» ссылается на несуществующий узел «{target}»",
                    node.id
                ));
            }
        }
        if let Some(branch) = &node.on_error
            && !ids.contains(branch.as_str())
        {
            errors.push(format!(
                "узел «{}»: ветка ошибки ведёт в несуществующий узел «{branch}»",
                node.id
            ));
        }
        if let Step::Wait { minutes, .. } = &node.step
            && !(1..=MAX_WAIT_MINUTES).contains(minutes)
        {
            errors.push(format!(
                "узел «{}»: ожидание от 1 минуты до 30 дней",
                node.id
            ));
        }
        if let Step::Http {
            retries,
            retry_delay_ms,
            ..
        } = &node.step
        {
            if *retries > MAX_RETRIES {
                errors.push(format!(
                    "узел «{}»: не больше {MAX_RETRIES} повторов",
                    node.id
                ));
            }
            if *retry_delay_ms > MAX_RETRY_DELAY_MS {
                errors.push(format!(
                    "узел «{}»: пауза между повторами не больше {} с",
                    node.id,
                    MAX_RETRY_DELAY_MS / 1000
                ));
            }
        }
        if let Step::Mcp { server, tool, .. } = &node.step
            && catalog.get(server, tool).is_none()
        {
            errors.push(format!(
                "узел «{}»: инструмента {server}/{tool} нет в реестре MCP-серверов",
                node.id
            ));
        }
    }
    if let Trigger::Daily { at, .. } = &workflow.trigger
        && time_of_day(at).is_none()
    {
        errors.push(format!("время запуска «{at}»: нужно ЧЧ:ММ"));
    }
    // Walk from the start without passing an approval: no changing tool may be reachable.
    let mut seen = BTreeSet::new();
    let mut stack = vec![workflow.start.clone()];
    while let Some(id) = stack.pop() {
        if !seen.insert(id.clone()) {
            continue;
        }
        let Some(node) = workflow.nodes.iter().find(|n| n.id == id) else {
            continue;
        };
        match &node.step {
            Step::Approval { .. } => continue,
            Step::Mcp { server, tool, .. }
                if catalog.get(server, tool).is_some_and(|t| t.writes) =>
            {
                errors.push(format!("узел «{id}» вызывает изменяющий инструмент {server}/{tool} без предшествующего согласования"));
            }
            _ => {}
        }
        stack.extend(successors(&node.step));
        stack.extend(node.on_error.iter().cloned());
    }
    if errors.is_empty() {
        Ok(())
    } else {
        Err(errors)
    }
}

fn successors(step: &Step) -> Vec<String> {
    match step {
        Step::Condition {
            then, otherwise, ..
        }
        | Step::Approval {
            then, otherwise, ..
        } => then.iter().chain(otherwise.iter()).cloned().collect(),
        Step::Http { next, .. }
        | Step::Set { next, .. }
        | Step::Notify { next, .. }
        | Step::Mcp { next, .. }
        | Step::ChangeRequest { next, .. }
        | Step::Wait { next, .. } => next.iter().cloned().collect(),
    }
}

/// What a workflow would have done on historical inputs.
#[derive(Clone, Debug, Default, PartialEq, Serialize, Deserialize)]
pub struct Simulation {
    pub runs: usize,
    /// Node -> runs that reached it.
    pub reached: BTreeMap<String, usize>,
    /// Node -> external actions it would have taken (HTTP, notification, MCP, change request).
    pub actions: BTreeMap<String, usize>,
    /// Runs that would have stopped for a person's decision.
    pub approvals: usize,
    pub failures: usize,
    /// Inputs (cases) that led to an action or an approval, in input order.
    pub triggered_cases: Vec<String>,
}

/// Connectors that never leave the engine.
struct DryRun;

impl Connectors for DryRun {
    fn http(&self, _: &HttpRequest) -> Result<HttpResponse, String> {
        Ok(HttpResponse {
            status: 200,
            body: Value::Null,
        })
    }
    fn call_tool(&self, _: &str, _: &str, _: &Value) -> Result<Value, String> {
        Ok(Value::Null)
    }
    fn submit_change(&self, _: &str) -> Result<String, String> {
        Ok("dry-run".into())
    }
}

/// Runs the workflow on each (case, trigger input) without any external
/// effect; approvals stop a run, so changing actions behind them never happen.
pub fn simulate(workflow: &Workflow, catalog: &Catalog, inputs: &[(String, Value)]) -> Simulation {
    let mut report = Simulation::default();
    let acts = |id: &str| workflow.acts(id);
    for (case, input) in inputs {
        let mut execution = run(
            workflow,
            catalog,
            "dry-run",
            input.clone(),
            &DryRun,
            &Secrets::default(),
        );
        // On history a wait passes at once.
        while execution.status == ExecutionStatus::WaitingTimer {
            execution = wake(
                workflow,
                catalog,
                execution,
                u64::MAX,
                &DryRun,
                &Secrets::default(),
            );
        }
        report.runs += 1;
        let mut triggered = false;
        for step in &execution.steps {
            *report.reached.entry(step.node.clone()).or_default() += 1;
            if step.ok && acts(&step.node) {
                *report.actions.entry(step.node.clone()).or_default() += 1;
                triggered = true;
            }
        }
        match execution.status {
            ExecutionStatus::WaitingApproval => {
                report.approvals += 1;
                triggered = true;
                if let Some(node) = &execution.waiting {
                    *report.reached.entry(node.clone()).or_default() += 1;
                }
            }
            ExecutionStatus::Failed => report.failures += 1,
            _ => {}
        }
        if triggered {
            report.triggered_cases.push(case.clone());
        }
    }
    report
}
