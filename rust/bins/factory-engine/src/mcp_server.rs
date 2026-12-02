//! The factory as an MCP server (Streamable HTTP, JSON responses, no
//! sessions): external agents — Claude, GigaChat, the Stormbpmn assistant —
//! reach the center's tools with an access key. Each tool is a thin route
//! into the engine's own API, so its logic and checks are the same ones the
//! portal uses. Changing tools need a key with the `write` scope.

use std::collections::BTreeMap;
use std::path::PathBuf;
use std::sync::{Arc, Mutex};
use std::time::{SystemTime, UNIX_EPOCH};

use axum::body::Body;
use axum::extract::{Path, State};
use axum::http::{HeaderMap, Method, Request, StatusCode};
use axum::response::{IntoResponse, Response};
use axum::routing::{get, post};
use axum::{Json, Router};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use tower::ServiceExt;

const PROTOCOL_VERSIONS: &[&str] = &["2025-11-25", "2025-06-18", "2025-03-26"];

#[derive(Clone, Debug, Serialize, Deserialize)]
struct Key {
    name: String,
    sha256: String,
    scopes: Vec<String>,
    created_by: Option<String>,
    created_at: u64,
}

struct Server {
    keys_file: PathBuf,
    api: Router,
    lock: Mutex<()>,
}

pub fn router(root: PathBuf, api: Router) -> Result<Router, String> {
    let dir = root.join("mcp");
    std::fs::create_dir_all(&dir).map_err(|e| format!("{}: {e}", dir.display()))?;
    let server = Arc::new(Server {
        keys_file: dir.join("keys.json"),
        api,
        lock: Mutex::new(()),
    });
    Ok(Router::new()
        .route(
            "/mcp",
            post(rpc).get(|| async { StatusCode::METHOD_NOT_ALLOWED }),
        )
        .route("/api/mcp/keys", get(list_keys).post(create_key))
        .route("/api/mcp/keys/{name}", axum::routing::delete(revoke_key))
        .layer(axum::middleware::from_fn(crate::same_origin_mutations))
        .with_state(server))
}

fn sha256(text: &str) -> String {
    Sha256::digest(text.as_bytes())
        .iter()
        .map(|b| format!("{b:02x}"))
        .collect()
}

impl Server {
    fn keys(&self) -> Vec<Key> {
        std::fs::read(&self.keys_file)
            .ok()
            .and_then(|b| serde_json::from_slice(&b).ok())
            .unwrap_or_default()
    }

    fn save_keys(&self, keys: &[Key]) -> Result<(), String> {
        use std::os::unix::fs::PermissionsExt;
        let tmp = self.keys_file.with_extension("tmp");
        std::fs::write(
            &tmp,
            serde_json::to_vec_pretty(keys).map_err(|e| e.to_string())?,
        )
        .and_then(|_| std::fs::set_permissions(&tmp, std::fs::Permissions::from_mode(0o600)))
        .and_then(|_| std::fs::rename(&tmp, &self.keys_file))
        .map_err(|e| format!("{}: {e}", self.keys_file.display()))
    }

    fn caller(&self, headers: &HeaderMap) -> Option<Key> {
        let token = headers
            .get("authorization")?
            .to_str()
            .ok()?
            .strip_prefix("Bearer ")?
            .trim();
        let hash = sha256(token);
        self.keys().into_iter().find(|k| k.sha256 == hash)
    }
}

/// Webhook paths carry their token: whoever has one can run the workflow,
/// so they are not handed to assistants.
fn strip_webhooks(value: &mut Value) {
    match value {
        Value::Object(map) => {
            map.remove("webhook");
            map.values_mut().for_each(strip_webhooks);
        }
        Value::Array(items) => items.iter_mut().for_each(strip_webhooks),
        _ => {}
    }
}

// ---------- metrics ----------

/// Tool calls since start, by tool and result (ok, error, refused).
static CALLS: Mutex<BTreeMap<(String, &'static str), u64>> = Mutex::new(BTreeMap::new());

fn count_call(tool: &str, result: &'static str) {
    let mut calls = CALLS
        .lock()
        .unwrap_or_else(std::sync::PoisonError::into_inner);
    // Unknown tool names are not echoed into metrics.
    let tool = if TOOLS.iter().any(|t| t.name == tool) {
        tool
    } else {
        "unknown"
    };
    *calls.entry((tool.to_owned(), result)).or_default() += 1;
}

pub fn metrics() -> String {
    let calls = CALLS
        .lock()
        .unwrap_or_else(std::sync::PoisonError::into_inner);
    let mut out = String::from(
        "# HELP factory_mcp_tool_calls_total MCP tool calls since start.\n# TYPE factory_mcp_tool_calls_total counter\n",
    );
    for ((tool, result), count) in calls.iter() {
        out += &format!(
            "factory_mcp_tool_calls_total{{tool=\"{tool}\",result=\"{result}\"}} {count}\n"
        );
    }
    out
}

/// Keys whose widest scope is read, and those with write.
pub fn key_counts(root: &std::path::Path) -> (usize, usize) {
    let keys: Vec<Key> = std::fs::read(root.join("mcp/keys.json"))
        .ok()
        .and_then(|b| serde_json::from_slice(&b).ok())
        .unwrap_or_default();
    let write = keys
        .iter()
        .filter(|k| k.scopes.iter().any(|s| s == "write"))
        .count();
    (keys.len() - write, write)
}

// ---------- keys (managed from the portal) ----------

async fn list_keys(State(server): State<Arc<Server>>) -> Response {
    let keys: Vec<Value> = server
        .keys()
        .into_iter()
        .map(|k| json!({"name": k.name, "scopes": k.scopes, "created_by": k.created_by, "created_at": k.created_at}))
        .collect();
    Json(keys).into_response()
}

#[derive(Deserialize)]
struct NewKey {
    name: String,
    #[serde(default)]
    scopes: Vec<String>,
}

/// Issues a key; the token is shown once and only its hash is stored.
async fn create_key(
    State(server): State<Arc<Server>>,
    headers: HeaderMap,
    Json(body): Json<NewKey>,
) -> Response {
    let name = body.name.trim().to_owned();
    // A plain name: it becomes the author "MCP: <name>" and must not look like
    // an e-mail in brackets or carry markup.
    if name
        .chars()
        .any(|c| c.is_control() || matches!(c, '<' | '>' | '"' | '\'' | '`'))
    {
        return (
            StatusCode::UNPROCESSABLE_ENTITY,
            Json(json!({"detail": "Имя клиента: буквы, цифры, пробел, точка, дефис"})),
        )
            .into_response();
    }
    if name.is_empty() || name.chars().count() > 80 {
        return (
            StatusCode::UNPROCESSABLE_ENTITY,
            Json(json!({"detail": "Укажите имя клиента (до 80 символов)"})),
        )
            .into_response();
    }
    let mut scopes: Vec<String> = body
        .scopes
        .into_iter()
        .filter(|s| s == "read" || s == "write")
        .collect();
    if scopes.iter().any(|s| s == "write") && !crate::is_admin(&headers) {
        return crate::forbidden();
    }
    if !scopes.contains(&"read".to_owned()) {
        scopes.insert(0, "read".into());
    }
    let mut random = [0u8; 24];
    if std::fs::File::open("/dev/urandom")
        .and_then(|mut f| std::io::Read::read_exact(&mut f, &mut random))
        .is_err()
    {
        return (
            StatusCode::INTERNAL_SERVER_ERROR,
            Json(json!({"detail": "/dev/urandom недоступен"})),
        )
            .into_response();
    }
    let token = format!(
        "sf_mcp_{}",
        random
            .iter()
            .map(|b| format!("{b:02x}"))
            .collect::<String>()
    );
    let key = Key {
        name: name.clone(),
        sha256: sha256(&token),
        scopes: scopes.clone(),
        created_by: crate::portal_user(&headers),
        created_at: SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap_or_default()
            .as_secs(),
    };
    let _guard = server
        .lock
        .lock()
        .unwrap_or_else(std::sync::PoisonError::into_inner);
    let mut keys = server.keys();
    if keys.iter().any(|k| k.name == name) {
        return (
            StatusCode::CONFLICT,
            Json(json!({"detail": format!("Ключ «{name}» уже есть: отзовите его или выберите другое имя")})),
        )
            .into_response();
    }
    keys.push(key);
    match server.save_keys(&keys) {
        Ok(()) => (
            StatusCode::CREATED,
            Json(json!({"name": name, "scopes": scopes, "token": token})),
        )
            .into_response(),
        Err(e) => (
            StatusCode::INTERNAL_SERVER_ERROR,
            Json(json!({"detail": e})),
        )
            .into_response(),
    }
}

/// Revokes a key: the next request with its token gets 401.
async fn revoke_key(
    State(server): State<Arc<Server>>,
    Path(name): Path<String>,
    headers: HeaderMap,
) -> Response {
    let _guard = server
        .lock
        .lock()
        .unwrap_or_else(std::sync::PoisonError::into_inner);
    let mut keys = server.keys();
    // Everyone revokes their own keys; administrators revoke any.
    let own = keys.iter().any(|k| {
        k.name == name && k.created_by.is_some() && k.created_by == crate::portal_user(&headers)
    });
    if keys.iter().any(|k| k.name == name) && !own && !crate::is_admin(&headers) {
        return crate::forbidden();
    }
    let before = keys.len();
    keys.retain(|k| k.name != name);
    if keys.len() == before {
        return (
            StatusCode::NOT_FOUND,
            Json(json!({"detail": "Нет такого ключа"})),
        )
            .into_response();
    }
    match server.save_keys(&keys) {
        Ok(()) => StatusCode::NO_CONTENT.into_response(),
        Err(e) => (
            StatusCode::INTERNAL_SERVER_ERROR,
            Json(json!({"detail": e})),
        )
            .into_response(),
    }
}

// ---------- tools ----------

/// The engine API request a tool call becomes: method, path, JSON body.
type ApiCall = (Method, String, Option<Value>);

struct Tool {
    name: &'static str,
    title: &'static str,
    description: &'static str,
    writes: bool,
    schema: fn() -> Value,
    route: fn(&Value) -> Result<ApiCall, String>,
}

fn segment(text: &str) -> String {
    percent_encoding::utf8_percent_encode(text, percent_encoding::NON_ALPHANUMERIC).to_string()
}

fn text_arg(args: &Value, name: &str) -> Result<String, String> {
    args[name]
        .as_str()
        .map(str::to_owned)
        .filter(|s| !s.is_empty())
        .ok_or_else(|| format!("нужен аргумент «{name}»"))
}

fn model_query(args: &Value) -> String {
    args["model"]
        .as_str()
        .filter(|m| !m.is_empty())
        .map(|m| format!("?model={}", segment(m)))
        .unwrap_or_default()
}

fn object(properties: Value, required: &[&str]) -> Value {
    json!({"type": "object", "properties": properties, "required": required})
}

const TOOLS: &[Tool] = &[
    Tool {
        name: "list_process_logs",
        title: "Журналы событий",
        description: "Журналы событий процессов, загруженные в центр: id, название, число кейсов и событий.",
        writes: false,
        schema: || object(json!({}), &[]),
        route: |_| Ok((Method::GET, "/api/process/logs".into(), None)),
    },
    Tool {
        name: "get_process_overview",
        title: "Обзор процесса",
        description: "Агрегаты по журналу: варианты, карта переходов с длительностями, время цикла, повторы, передачи между командами. Сырые события не возвращаются.",
        writes: false,
        schema: || {
            object(
                json!({"log": {"type": "string", "description": "id журнала"}}),
                &["log"],
            )
        },
        route: |a| {
            Ok((
                Method::GET,
                format!(
                    "/api/process/logs/{}/overview",
                    segment(&text_arg(a, "log")?)
                ),
                None,
            ))
        },
    },
    Tool {
        name: "get_insights",
        title: "Находки и рекомендации",
        description: "Детерминированные находки process mining (узкие места, повторы, отклонения от регламента, передачи вне регламента, пробелы в данных) с владельцем, оценкой потерь и рекомендацией, что автоматизировать.",
        writes: false,
        schema: || {
            object(
                json!({"log": {"type": "string"}, "model": {"type": "string", "description": "id регламентной модели BPMN (необязательно)"}}),
                &["log"],
            )
        },
        route: |a| {
            Ok((
                Method::GET,
                format!(
                    "/api/process/logs/{}/insights{}",
                    segment(&text_arg(a, "log")?),
                    model_query(a)
                ),
                None,
            ))
        },
    },
    Tool {
        name: "get_process_map",
        title: "Карта процесса с автоматизациями",
        description: "Карта процесса (шаги и переходы с частотой и медианой) и что на ней уже работает: workflow с живыми исполнениями, задачи на улучшение, а также находки, которые ещё никто не взял, с потерями в часах в неделю.",
        writes: false,
        schema: || {
            object(
                json!({"log": {"type": "string"}, "model": {"type": "string"}}),
                &["log"],
            )
        },
        route: |a| {
            let model = model_query(a);
            let sep = if model.is_empty() { "?" } else { "&" };
            Ok((
                Method::GET,
                format!(
                    "/api/process/logs/{}/live{model}{sep}replay=false",
                    segment(&text_arg(a, "log")?)
                ),
                None,
            ))
        },
    },
    Tool {
        name: "list_automation_templates",
        title: "Каталог автоматизаций",
        description: "Готовые автоматизации центра и опубликованные командами: к каким местам процесса применяются, на какие находки отвечают, параметры и сколько раз уже используются.",
        writes: false,
        schema: || object(json!({}), &[]),
        route: |_| Ok((Method::GET, "/api/templates".into(), None)),
    },
    Tool {
        name: "recommend_automations",
        title: "Рекомендовать автоматизации",
        description: "Подходящие автоматизации из каталога для находки, каждая уже прогнана вхолостую на истории этого процесса: на скольких кейсах сработала бы.",
        writes: false,
        schema: || {
            object(
                json!({"log": {"type": "string"}, "insight": {"type": "string"}, "model": {"type": "string"}}),
                &["log", "insight"],
            )
        },
        route: |a| {
            let path = format!(
                "/api/process/logs/{}/insights/{}/templates{}",
                segment(&text_arg(a, "log")?),
                segment(&text_arg(a, "insight")?),
                model_query(a)
            );
            Ok((Method::GET, path, None))
        },
    },
    Tool {
        name: "apply_automation_template",
        title: "Применить шаблон к месту процесса",
        description: "Черновик workflow из шаблона каталога для места процесса (шаг, переход или передача) с прогоном на истории. Не сохраняет и не включает.",
        writes: false,
        schema: || {
            object(
                json!({"template": {"type": "string"}, "log": {"type": "string"},
            "place": {"type": "object", "description": "{kind: activity, activity} | {kind: transition, from, to} | {kind: handoff, from, to}"},
            "params": {"type": "object"}}),
                &["template", "log", "place"],
            )
        },
        route: |a| {
            let body = json!({"log": text_arg(a, "log")?, "place": a["place"], "params": if a["params"].is_object() { a["params"].clone() } else { json!({}) }});
            Ok((
                Method::POST,
                format!(
                    "/api/templates/{}/apply",
                    segment(&text_arg(a, "template")?)
                ),
                Some(body),
            ))
        },
    },
    Tool {
        name: "draft_workflow_from_insight",
        title: "Workflow по находке",
        description: "Черновик автоматизации по находке и его прогон вхолостую на истории журнала: на скольких кейсах сработал бы, сколько действий и согласований.",
        writes: false,
        schema: || {
            object(
                json!({"log": {"type": "string"}, "insight": {"type": "string", "description": "id находки из get_insights"}, "model": {"type": "string"}}),
                &["log", "insight"],
            )
        },
        route: |a| {
            let path = format!(
                "/api/process/logs/{}/insights/{}/workflow{}",
                segment(&text_arg(a, "log")?),
                segment(&text_arg(a, "insight")?),
                model_query(a)
            );
            Ok((Method::POST, path, None))
        },
    },
    Tool {
        name: "design_workflow",
        title: "Автоматизация словами",
        description: "Собирает workflow по описанию на русском из подключённых систем; правила центра проверяют черновик; с журналом — прогон на истории. Не сохраняет и не включает.",
        writes: false,
        schema: || {
            object(
                json!({"request": {"type": "string"}, "log": {"type": "string"}}),
                &["request"],
            )
        },
        route: |a| {
            Ok((
                Method::POST,
                "/api/workflows/design".into(),
                Some(json!({"request": text_arg(a, "request")?, "log": a["log"]})),
            ))
        },
    },
    Tool {
        name: "list_workflows",
        title: "Workflow центра",
        description: "Сохранённые workflow: id, название, триггер, последнее исполнение.",
        writes: false,
        schema: || object(json!({}), &[]),
        route: |_| Ok((Method::GET, "/api/workflows".into(), None)),
    },
    Tool {
        name: "run_workflow",
        title: "Запустить workflow",
        description: "Запускает сохранённый workflow с входными данными. Изменяющие шаги внутри всё равно ждут согласования человеком.",
        writes: true,
        schema: || {
            object(
                json!({"id": {"type": "string"}, "input": {"type": "object"}}),
                &["id"],
            )
        },
        route: |a| {
            Ok((
                Method::POST,
                format!("/api/workflows/{}/run", segment(&text_arg(a, "id")?)),
                Some(json!({"input": a["input"]})),
            ))
        },
    },
    Tool {
        name: "save_workflow",
        title: "Сохранить workflow",
        description: "Сохраняет workflow (новый или изменённый) в репозиторий центра от имени ключа. Правила центра проверяют его: изменяющие инструменты только после согласования, секреты вне адреса назначения подключает администратор.",
        writes: true,
        schema: || {
            object(
                json!({"workflow": {"type": "object", "description": "описание workflow, как в design_workflow"}}),
                &["workflow"],
            )
        },
        route: |a| {
            let id = a["workflow"]["id"]
                .as_str()
                .filter(|id| !id.is_empty())
                .ok_or("нужен workflow с полем id")?;
            Ok((
                Method::PUT,
                format!("/api/workflows/{}", segment(id)),
                Some(a["workflow"].clone()),
            ))
        },
    },
    Tool {
        name: "create_improvement",
        title: "Поставить задачу на улучшение",
        description: "Ставит задачу на улучшение по находке с базой «до» и целью; утверждает её человек в портале.",
        writes: true,
        schema: || {
            object(
                json!({"log": {"type": "string"}, "insight": {"type": "string"}, "model": {"type": "string"},
                                 "draft": {"type": "string", "description": "уточнённый текст рекомендации (необязательно)"}}),
                &["log", "insight"],
            )
        },
        route: |a| {
            let body = json!({"log": text_arg(a, "log")?, "insight": text_arg(a, "insight")?, "model": a["model"], "draft": a["draft"]});
            Ok((Method::POST, "/api/improvements".into(), Some(body)))
        },
    },
    Tool {
        name: "submit_change_request",
        title: "Запрос в фабрику изменений",
        description: "Отправляет запрос на изменение автоматизации: фабрика строит план, проверяет регламенты и конфликты, прогоняет на истории и готовит PR или отказ с владельцем.",
        writes: true,
        schema: || object(json!({"text": {"type": "string"}}), &["text"]),
        route: |a| {
            Ok((
                Method::POST,
                "/api/changes".into(),
                Some(json!({"text": text_arg(a, "text")?})),
            ))
        },
    },
    Tool {
        name: "get_change_request",
        title: "Состояние запроса",
        description: "Статус и итог запроса в фабрику изменений: саммари, находки с владельцами, прогон на истории.",
        writes: false,
        schema: || object(json!({"id": {"type": "string"}}), &["id"]),
        route: |a| {
            Ok((
                Method::GET,
                format!("/api/changes/{}", segment(&text_arg(a, "id")?)),
                None,
            ))
        },
    },
    Tool {
        name: "list_improvements",
        title: "Задачи на улучшение",
        description: "Задачи, поставленные по находкам: метрика, база «до», цель, статус в фабрике, измеренный эффект.",
        writes: false,
        schema: || object(json!({}), &[]),
        route: |_| Ok((Method::GET, "/api/improvements".into(), None)),
    },
];

fn tool_list() -> Value {
    Value::Array(
        TOOLS
            .iter()
            .map(|t| {
                json!({"name": t.name, "title": t.title, "description": t.description, "inputSchema": (t.schema)(),
                       "annotations": {"title": t.title, "readOnlyHint": !t.writes, "destructiveHint": false, "openWorldHint": false}})
            })
            .collect(),
    )
}

/// Runs a tool through the engine's own API as the key's owner.
async fn call(server: &Server, key: &Key, name: &str, args: &Value) -> Value {
    let result = call_tool(server, key, name, args).await;
    let refused = TOOLS
        .iter()
        .any(|t| t.name == name && t.writes && !key.scopes.iter().any(|s| s == "write"));
    let outcome = match (refused, result["isError"].as_bool()) {
        (true, _) => "refused",
        (false, Some(true)) => "error",
        _ => "ok",
    };
    count_call(name, outcome);
    result
}

async fn call_tool(server: &Server, key: &Key, name: &str, args: &Value) -> Value {
    let error =
        |text: String| json!({"content": [{"type": "text", "text": text}], "isError": true});
    let Some(tool) = TOOLS.iter().find(|t| t.name == name) else {
        return error(format!("нет инструмента {name}"));
    };
    if tool.writes && !key.scopes.iter().any(|s| s == "write") {
        return error(format!(
            "{name} изменяет данные: ключу «{}» нужно право write",
            key.name
        ));
    }
    let (method, path, body) = match (tool.route)(args) {
        Ok(route) => route,
        Err(e) => return error(e),
    };
    let user = percent_encoding::utf8_percent_encode(
        &format!("MCP: {}", key.name),
        percent_encoding::NON_ALPHANUMERIC,
    )
    .to_string();
    let request = Request::builder()
        .method(method)
        .uri(path)
        .header("host", "127.0.0.1")
        .header("x-factory-user", user)
        .header("content-type", "application/json")
        .body(body.map(|b| Body::from(b.to_string())).unwrap_or_default());
    let Ok(request) = request else {
        return error("некорректный запрос".into());
    };
    let response = match server.api.clone().oneshot(request).await {
        Ok(response) => response,
        Err(e) => return error(format!("{e}")),
    };
    let status = response.status();
    let bytes = axum::body::to_bytes(response.into_body(), 16 * 1024 * 1024)
        .await
        .unwrap_or_default();
    let value: Value = serde_json::from_slice(&bytes)
        .unwrap_or_else(|_| Value::String(String::from_utf8_lossy(&bytes).into_owned()));
    if !status.is_success() {
        let detail = value["detail"]
            .as_str()
            .map(str::to_owned)
            .unwrap_or_else(|| value.to_string());
        return error(format!("HTTP {}: {detail}", status.as_u16()));
    }
    let mut value = value;
    strip_webhooks(&mut value);
    let structured = if value.is_object() {
        value.clone()
    } else {
        json!({"items": value})
    };
    let mut text = structured.to_string();
    if text.len() > 20_000 {
        text.truncate(
            text.char_indices()
                .take_while(|(i, _)| *i < 20_000)
                .last()
                .map_or(0, |(i, c)| i + c.len_utf8()),
        );
        text.push_str(" …");
    }
    json!({"content": [{"type": "text", "text": text}], "structuredContent": structured, "isError": false})
}

async fn rpc(State(server): State<Arc<Server>>, headers: HeaderMap, body: String) -> Response {
    let Some(key) = server.caller(&headers) else {
        return (
            StatusCode::UNAUTHORIZED,
            [("www-authenticate", "Bearer")],
            "Нужен ключ доступа MCP",
        )
            .into_response();
    };
    let Ok(message) = serde_json::from_str::<Value>(&body) else {
        return reply(Value::Null, Err((-32700, "Parse error".into())));
    };
    let id = message.get("id").cloned();
    let method = message["method"].as_str().unwrap_or("");
    let Some(id) = id else {
        return StatusCode::ACCEPTED.into_response(); // a notification
    };
    let result = match method {
        "initialize" => {
            let asked = message["params"]["protocolVersion"].as_str().unwrap_or("");
            let version = PROTOCOL_VERSIONS
                .iter()
                .find(|v| **v == asked)
                .copied()
                .unwrap_or(PROTOCOL_VERSIONS[1]);
            Ok(json!({
                "protocolVersion": version,
                "capabilities": {"tools": {"listChanged": false}},
                "serverInfo": {"name": "software-factory", "title": "Фабрика: центр автоматизации", "version": env!("CARGO_PKG_VERSION")},
                "instructions": "Инструменты центра коллективного пользования по автоматизации: process mining, рекомендации, workflow и фабрика изменений. Изменяющие действия требуют ключа с правом write и согласования человеком внутри workflow."
            }))
        }
        "ping" => Ok(json!({})),
        "tools/list" => Ok(json!({"tools": tool_list()})),
        "tools/call" => {
            let name = message["params"]["name"].as_str().unwrap_or("");
            let args = message["params"]["arguments"].clone();
            Ok(call(
                &server,
                &key,
                name,
                &if args.is_null() { json!({}) } else { args },
            )
            .await)
        }
        _ => Err((-32601, "Method not found".into())),
    };
    reply(id, result)
}

fn reply(id: Value, result: Result<Value, (i64, String)>) -> Response {
    let body = match result {
        Ok(result) => json!({"jsonrpc": "2.0", "id": id, "result": result}),
        Err((code, message)) => {
            json!({"jsonrpc": "2.0", "id": id, "error": {"code": code, "message": message}})
        }
    };
    ([("content-type", "application/json")], body.to_string()).into_response()
}
