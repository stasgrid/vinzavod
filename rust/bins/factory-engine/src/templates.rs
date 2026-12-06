//! The catalog of reusable automations and the recommender on top of it.
//!
//! A template is a workflow with holes: `{{ place.from }}`, `{{ place.to }}`,
//! `{{ place.activity }}` for the spot of the process it is applied to and
//! `{{ params.NAME }}` for its parameters. Built-in templates answer the
//! insight kinds of process mining; teams publish their own anchored
//! workflows, generalized. For an insight the fitting templates are tried on
//! the process's own history before anyone saves anything.

use std::collections::BTreeMap;
use std::path::{Path, PathBuf};
use std::sync::Arc;
use std::time::{SystemTime, UNIX_EPOCH};

use axum::extract::{Path as UrlPath, Query, State};
use axum::http::{HeaderMap, StatusCode};
use axum::response::{IntoResponse, Response};
use axum::routing::{get, post};
use axum::{Json, Router};
use process_mining::{EventLog, Insight, InsightKind};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use workflow_engine::{Anchor, Place, Workflow};

#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct Param {
    pub name: String,
    pub title: String,
    /// minutes, number or text.
    pub kind: String,
    pub default: Value,
    /// `p75_wait`: the 75th percentile of the waits at the place.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub auto: Option<String>,
}

#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct Template {
    pub id: String,
    pub name: String,
    pub description: String,
    /// Kinds of places it can be applied to: activity, transition, handoff.
    pub places: Vec<String>,
    /// Insight kinds it answers.
    pub answers: Vec<InsightKind>,
    pub params: Vec<Param>,
    /// The workflow with holes (its id, anchor and template are set on apply).
    pub workflow: Value,
    #[serde(default)]
    pub builtin: bool,
    #[serde(default)]
    pub author: Option<String>,
    #[serde(default)]
    pub created_at: u64,
}

fn kind_of(place: &Place) -> &'static str {
    match place {
        Place::Activity { .. } => "activity",
        Place::Transition { .. } => "transition",
        Place::Handoff { .. } => "handoff",
    }
}

fn param(name: &str, title: &str, kind: &str, default: Value, auto: Option<&str>) -> Param {
    Param {
        name: name.into(),
        title: title.into(),
        kind: kind.into(),
        default,
        auto: auto.map(str::to_owned),
    }
}

fn notify(id: &str, text: &str) -> Value {
    json!({"id": id, "kind": "notify", "url": "{{ secrets.NOTIFY_HOOK }}", "text": text, "next": null})
}

/// The center's own templates, one or more per insight kind.
pub fn builtin() -> Vec<Template> {
    let template = |id: &str,
                    name: &str,
                    description: &str,
                    places: &[&str],
                    answers: &[InsightKind],
                    params,
                    workflow| {
        Template {
            id: id.into(),
            name: name.into(),
            description: description.into(),
            places: places.iter().map(|p| p.to_string()).collect(),
            answers: answers.to_vec(),
            params,
            workflow,
            builtin: true,
            author: None,
            created_at: 0,
        }
    };
    let threshold = || {
        param(
            "threshold",
            "Порог ожидания, мин",
            "minutes",
            json!(60),
            Some("p75_wait"),
        )
    };
    vec![
        template(
            "wait-reminder",
            "Напоминание о долгом ожидании",
            "Когда кейс ждёт перехода дольше порога, команда получает напоминание в мессенджер. Порог по умолчанию — \
             75-й перцентиль ожиданий на этом переходе: напоминания только о медленных кейсах.",
            &["transition"],
            &[InsightKind::Bottleneck],
            vec![threshold()],
            json!({"name": "Ожидание «{{ place.from }}» → «{{ place.to }}»: напоминание команде", "trigger": {"kind": "webhook"},
                   "start": "check", "nodes": [
                {"id": "check", "kind": "condition", "rule": {"left": "{{ trigger.body.wait_minutes }}", "op": "gt", "right": "{{ params.threshold }}"},
                 "then": "notify", "else": null},
                notify("notify", "Кейс {{ trigger.body.case_id }} ждёт «{{ place.to }}» уже {{ trigger.body.wait_minutes }} мин (порог {{ params.threshold }} мин). Команда: {{ trigger.body.team }}.")
            ]}),
        ),
        template(
            "wait-escalation",
            "Эскалация долгого ожидания с согласованием",
            "Когда кейс ждёт перехода дольше порога, дежурный решает, эскалировать ли его; эскалация уходит в мессенджер \
             только после решения человека.",
            &["transition"],
            &[InsightKind::Bottleneck],
            vec![threshold()],
            json!({"name": "Эскалация ожидания «{{ place.from }}» → «{{ place.to }}»", "trigger": {"kind": "webhook"},
                   "start": "check", "nodes": [
                {"id": "check", "kind": "condition", "rule": {"left": "{{ trigger.body.wait_minutes }}", "op": "gt", "right": "{{ params.threshold }}"},
                 "then": "ask", "else": null},
                {"id": "ask", "kind": "approval", "message": "Кейс {{ trigger.body.case_id }} ждёт «{{ place.to }}» {{ trigger.body.wait_minutes }} мин. Эскалировать?",
                 "then": "escalate", "else": null},
                notify("escalate", "Эскалация: кейс {{ trigger.body.case_id }} ждёт «{{ place.to }}» {{ trigger.body.wait_minutes }} мин, команда {{ trigger.body.team }}.")
            ]}),
        ),
        template(
            "repeat-signal",
            "Сигнал о повторе шага",
            "Когда шаг выполняется повторно, владелец получает сигнал разобрать причину, пока кейс ещё в работе.",
            &["activity"],
            &[InsightKind::Rework],
            vec![param(
                "times",
                "Сколько выполнений считать нормой",
                "number",
                json!(1),
                None,
            )],
            json!({"name": "Повтор «{{ place.activity }}»: сигнал владельцу", "trigger": {"kind": "webhook"}, "start": "check", "nodes": [
                {"id": "check", "kind": "condition", "rule": {"left": "{{ trigger.body.repeat_count }}", "op": "gt", "right": "{{ params.times }}"},
                 "then": "notify", "else": null},
                notify("notify", "Кейс {{ trigger.body.case_id }}: «{{ place.activity }}» выполняется уже {{ trigger.body.repeat_count }} раза. Разобрать причину с командой {{ trigger.body.team }}.")
            ]}),
        ),
        template(
            "handoff-signal",
            "Сигнал о передаче вне регламента",
            "Когда кейс уходит из одной команды в другую в обход регламента, владелец маршрутизации получает сигнал.",
            &["handoff"],
            &[InsightKind::Reassignment],
            vec![],
            json!({"name": "Передача «{{ place.from }}» → «{{ place.to }}»: сигнал владельцу маршрутизации", "trigger": {"kind": "webhook"},
                   "start": "check", "nodes": [
                {"id": "check", "kind": "condition", "rule": {"left": "{{ trigger.body.handoff }}", "op": "eq", "right": true},
                 "then": "notify", "else": null},
                notify("notify", "Кейс {{ trigger.body.case_id }} передан из «{{ place.from }}» в «{{ place.to }}» в обход регламента. Проверьте правило маршрутизации.")
            ]}),
        ),
        template(
            "pingpong-signal",
            "Сигнал о пинг-понге между командами",
            "Когда кейс возвращается в команду, которая его уже передала, владелец процесса получает сигнал: пора \
             договориться о критериях передачи.",
            &["handoff"],
            &[InsightKind::PingPong],
            vec![],
            json!({"name": "Пинг-понг «{{ place.from }}» ↔ «{{ place.to }}»: сигнал владельцу", "trigger": {"kind": "webhook"},
                   "start": "check", "nodes": [
                {"id": "check", "kind": "condition", "rule": {"left": "{{ trigger.body.ping_pong }}", "op": "eq", "right": true},
                 "then": "notify", "else": null},
                notify("notify", "Кейс {{ trigger.body.case_id }} вернулся между «{{ place.from }}» и «{{ place.to }}». Проверьте, чего не хватило при передаче.")
            ]}),
        ),
        template(
            "deviation-watch",
            "Контроль шага вне регламента",
            "Когда кейс проходит шаг, которого нет в регламенте, владелец регламента получает сигнал: закрепить шаг или \
             убрать его из практики.",
            &["activity"],
            &[InsightKind::Deviation],
            vec![],
            json!({"name": "Шаг «{{ place.activity }}» вне регламента: сигнал владельцу", "trigger": {"kind": "webhook"}, "start": "check", "nodes": [
                {"id": "check", "kind": "condition", "rule": {"left": "{{ trigger.body.repeat_count }}", "op": "gt", "right": 0},
                 "then": "notify", "else": null},
                notify("notify", "Кейс {{ trigger.body.case_id }} прошёл шаг «{{ place.activity }}», которого нет в регламенте (команда {{ trigger.body.team }}).")
            ]}),
        ),
    ]
}

// ---------- holes ----------

/// Fills `{{ place.* }}` and `{{ params.* }}`; other `{{ … }}` (trigger,
/// nodes, secrets) are left for the run. A string that is a single hole
/// takes the value's type.
fn fill(value: &Value, vars: &BTreeMap<String, Value>) -> Value {
    match value {
        Value::String(text) => {
            let trimmed = text.trim();
            if let Some(inner) = trimmed
                .strip_prefix("{{")
                .and_then(|t| t.strip_suffix("}}"))
                && !inner.contains("{{")
                && let Some(found) = vars.get(inner.trim())
            {
                return found.clone();
            }
            let mut out = String::new();
            let mut rest = text.as_str();
            while let Some(start) = rest.find("{{") {
                let Some(end) = rest[start..].find("}}") else {
                    break;
                };
                let inner = rest[start + 2..start + end].trim();
                out.push_str(&rest[..start]);
                match vars.get(inner) {
                    Some(Value::String(s)) => out.push_str(s),
                    Some(other) => out.push_str(&other.to_string()),
                    None => out.push_str(&rest[start..start + end + 2]),
                }
                rest = &rest[start + end + 2..];
            }
            out.push_str(rest);
            Value::String(out)
        }
        Value::Array(items) => Value::Array(items.iter().map(|v| fill(v, vars)).collect()),
        Value::Object(map) => Value::Object(
            map.iter()
                .map(|(k, v)| (k.clone(), fill(v, vars)))
                .collect(),
        ),
        other => other.clone(),
    }
}

fn place_vars(place: &Place) -> BTreeMap<String, Value> {
    let mut vars = BTreeMap::new();
    match place {
        Place::Activity { activity } => {
            vars.insert("place.activity".into(), json!(activity));
        }
        Place::Transition { from, to } | Place::Handoff { from, to } => {
            vars.insert("place.from".into(), json!(from));
            vars.insert("place.to".into(), json!(to));
        }
    }
    vars
}

/// The 75th percentile of the waits, rounded up to 5 minutes, at least 15.
pub fn p75_wait(inputs: &[(String, Value)]) -> Option<u64> {
    let mut waits: Vec<u64> = inputs
        .iter()
        .filter_map(|(_, v)| v["body"]["wait_minutes"].as_u64())
        .collect();
    if waits.is_empty() {
        return None;
    }
    waits.sort_unstable();
    let p75 = waits[(waits.len() * 3).div_ceil(4).max(1) - 1];
    Some((p75.div_ceil(5) * 5).max(15))
}

/// A short stable suffix for ids.
fn hash8(text: &str) -> String {
    let hash = text.bytes().fold(0xcbf29ce484222325u64, |h, b| {
        (h ^ u64::from(b)).wrapping_mul(0x100000001b3)
    });
    format!("{:08x}", hash as u32)
}

/// The workflow a template becomes at a place of a log, with the trigger
/// inputs of the log's cases at that place.
pub struct Applied {
    pub workflow: Workflow,
    pub params: BTreeMap<String, Value>,
    pub inputs: Vec<(String, Value)>,
}

pub fn apply(
    template: &Template,
    log_id: &str,
    log: &EventLog,
    place: &Place,
    given: &serde_json::Map<String, Value>,
    id: Option<String>,
    insight: Option<String>,
) -> Result<Applied, String> {
    if !template.places.iter().any(|p| p == kind_of(place)) {
        return Err(format!(
            "«{}» применяется к местам вида: {}",
            template.name,
            template.places.join(", ")
        ));
    }
    if !crate::process_map::has_place(log, place) {
        return Err("Такого места нет в журнале".into());
    }
    // Names from uploaded logs and parameters are data: they may not bring
    // run-time templates ({{ secrets.* }} …) into the workflow.
    let braces = |text: &str| text.contains("{{") || text.contains("}}");
    if place_vars(place)
        .values()
        .any(|v| v.as_str().is_some_and(braces))
    {
        return Err("Имя места содержит недопустимые символы «{{» или «}}»".into());
    }
    let inputs = crate::process_map::place_inputs(log, place);
    let mut vars = place_vars(place);
    let mut params = BTreeMap::new();
    for p in &template.params {
        let value = match given.get(&p.name).filter(|v| !v.is_null()) {
            Some(value) => value.clone(),
            None => match p.auto.as_deref() {
                Some("p75_wait") => p75_wait(&inputs)
                    .map(|w| json!(w))
                    .unwrap_or_else(|| p.default.clone()),
                _ => p.default.clone(),
            },
        };
        let fits = match p.kind.as_str() {
            "minutes" | "number" => value.as_f64().is_some_and(|n| n.is_finite() && n >= 0.0),
            _ => value.as_str().is_some_and(|text| !braces(text)),
        };
        if !fits {
            return Err(format!(
                "Параметр «{}»: нужно {}",
                p.title,
                if p.kind == "text" {
                    "строка"
                } else {
                    "неотрицательное число"
                }
            ));
        }
        vars.insert(format!("params.{}", p.name), value.clone());
        params.insert(p.name.clone(), value);
    }
    let mut definition = fill(&template.workflow, &vars);
    let stem: String = template
        .id
        .chars()
        .take(38)
        .collect::<String>()
        .trim_end_matches('-')
        .to_owned();
    let id = id.unwrap_or_else(|| {
        format!(
            "{stem}-{}",
            hash8(&format!(
                "{log_id}\u{1f}{}",
                serde_json::to_string(place).unwrap_or_default()
            ))
        )
    });
    definition["id"] = json!(id);
    let mut workflow: Workflow = serde_json::from_value(definition)
        .map_err(|e| format!("шаблон «{}» повреждён: {e}", template.id))?;
    workflow.anchor = Some(Anchor {
        log: log_id.into(),
        place: place.clone(),
        insight,
    });
    workflow.template = Some(template.id.clone());
    Ok(Applied {
        workflow,
        params,
        inputs,
    })
}

/// The built-in template for an insight, applied at the insight's place.
pub fn for_insight(insight: &Insight, log_id: &str, log: &EventLog, id: String) -> Option<Applied> {
    let template_id = match insight.kind {
        InsightKind::Bottleneck => "wait-reminder",
        InsightKind::Rework => "repeat-signal",
        InsightKind::Reassignment => "handoff-signal",
        InsightKind::PingPong => "pingpong-signal",
        _ => return None,
    };
    let template = builtin().into_iter().find(|t| t.id == template_id)?;
    let place = crate::process_map::place_of(&insight.metric)?;
    apply(
        &template,
        log_id,
        log,
        &place,
        &Default::default(),
        Some(id),
        Some(insight.id.clone()),
    )
    .ok()
}

// ---------- publishing ----------

/// A team's anchored workflow, generalized: the names of its place become
/// holes, and each numeric condition threshold a parameter.
fn generalize(workflow: &Workflow) -> Result<(Vec<String>, Vec<Param>, Value), String> {
    let anchor = workflow
        .anchor
        .as_ref()
        .ok_or("Опубликовать можно workflow, закреплённый на карте процесса")?;
    let mut names: Vec<(String, &str)> = match &anchor.place {
        Place::Activity { activity } => vec![(activity.clone(), "{{ place.activity }}")],
        Place::Transition { from, to } | Place::Handoff { from, to } => {
            vec![
                (from.clone(), "{{ place.from }}"),
                (to.clone(), "{{ place.to }}"),
            ]
        }
    };
    names.sort_by_key(|(name, _)| std::cmp::Reverse(name.chars().count()));
    let mut definition = serde_json::to_value(workflow).map_err(|e| e.to_string())?;
    let object = definition.as_object_mut().ok_or("workflow")?;
    for key in ["id", "anchor", "template"] {
        object.remove(key);
    }
    fn replace(value: &mut Value, names: &[(String, &str)]) {
        match value {
            Value::String(text) => {
                // Holes of the run ({{ trigger.* }} …) are kept as they are.
                let mut out = String::new();
                for (i, part) in text.split("{{").enumerate() {
                    let (hole, plain) = match (i, part.find("}}")) {
                        (0, _) | (_, None) => ("", part),
                        (_, Some(end)) => (&part[..end + 2], &part[end + 2..]),
                    };
                    if i > 0 {
                        out.push_str("{{");
                    }
                    out.push_str(hole);
                    let mut plain = plain.to_owned();
                    for (name, hole) in names {
                        if !name.is_empty() {
                            plain = plain.replace(name.as_str(), hole);
                        }
                    }
                    out.push_str(&plain);
                }
                *text = out;
            }
            Value::Array(items) => items.iter_mut().for_each(|v| replace(v, names)),
            Value::Object(map) => map.values_mut().for_each(|v| replace(v, names)),
            _ => {}
        }
    }
    // Only texts mention the place: never ids, kinds, operators, addresses.
    if let Some(name) = definition.get_mut("name") {
        replace(name, &names);
    }
    for node in definition["nodes"].as_array_mut().into_iter().flatten() {
        for key in ["text", "message", "fields", "arguments", "body"] {
            if let Some(value) = node.get_mut(key) {
                replace(value, &names);
            }
        }
        if let Some(rule) = node.get_mut("rule") {
            for side in ["left", "right"] {
                if let Some(value) = rule.get_mut(side) {
                    replace(value, &names);
                }
            }
        }
    }
    let mut params = Vec::new();
    for node in definition["nodes"].as_array_mut().into_iter().flatten() {
        if node["kind"] == "condition" && node["rule"]["right"].is_number() {
            let name = node["id"].as_str().unwrap_or("threshold").to_owned();
            params.push(param(
                &name,
                &format!("Порог в узле «{name}»"),
                "number",
                node["rule"]["right"].clone(),
                None,
            ));
            node["rule"]["right"] = json!(format!("{{{{ params.{name} }}}}"));
        }
    }
    Ok((vec![kind_of(&anchor.place).to_owned()], params, definition))
}

/// Built-in and published templates.
pub fn counts(root: &Path) -> (usize, usize) {
    let published = std::fs::read_dir(root.join("workflows/catalog"))
        .into_iter()
        .flatten()
        .filter_map(|e| e.ok())
        .filter(|e| e.file_name().to_string_lossy().ends_with(".json"))
        .count();
    (builtin().len(), published)
}

// ---------- storage and HTTP ----------

struct Catalog {
    root: PathBuf,
    dir: PathBuf,
}

pub fn router(root: PathBuf) -> Result<Router, String> {
    let dir = root.join("workflows/catalog");
    std::fs::create_dir_all(&dir).map_err(|e| format!("{}: {e}", dir.display()))?;
    Ok(Router::new()
        .route("/api/templates", get(list))
        .route("/api/templates/{id}/apply", post(apply_template))
        .route("/api/workflows/{id}/publish", post(publish))
        .route(
            "/api/process/logs/{log}/insights/{insight}/templates",
            get(recommend),
        )
        .with_state(Arc::new(Catalog { root, dir })))
}

fn detail(status: StatusCode, message: &str) -> Response {
    (status, Json(json!({"detail": message}))).into_response()
}

async fn blocking(work: impl FnOnce() -> Response + Send + 'static) -> Response {
    tokio::task::spawn_blocking(work)
        .await
        .unwrap_or_else(|_| detail(StatusCode::INTERNAL_SERVER_ERROR, "Расчёт прерван"))
}

impl Catalog {
    fn base(&self) -> PathBuf {
        self.root.join("workflows")
    }

    fn templates(&self) -> Vec<Template> {
        let mut list = builtin();
        let mut published: Vec<Template> = std::fs::read_dir(&self.dir)
            .into_iter()
            .flatten()
            .filter_map(|e| e.ok())
            .filter(|e| e.file_name().to_string_lossy().ends_with(".json"))
            .filter_map(|e| serde_json::from_slice::<Template>(&std::fs::read(e.path()).ok()?).ok())
            .filter(|t| !t.builtin)
            .collect();
        published.sort_by(|a, b| a.id.cmp(&b.id));
        list.extend(published);
        list
    }

    fn template(&self, id: &str) -> Option<Template> {
        self.templates().into_iter().find(|t| t.id == id)
    }

    /// Saved workflows made from each template.
    fn uses(&self) -> BTreeMap<String, usize> {
        let mut uses = BTreeMap::new();
        for w in crate::workflows::workflows_in(&self.base().join("repo")) {
            if let Some(t) = w.template {
                *uses.entry(t).or_default() += 1;
            }
        }
        uses
    }
}

fn view(template: &Template, uses: &BTreeMap<String, usize>) -> Value {
    let mut value = serde_json::to_value(template).unwrap_or(Value::Null);
    value["uses"] = json!(uses.get(&template.id).copied().unwrap_or(0));
    value
}

async fn list(State(catalog): State<Arc<Catalog>>) -> Response {
    blocking(move || {
        let uses = catalog.uses();
        Json(
            catalog
                .templates()
                .iter()
                .map(|t| view(t, &uses))
                .collect::<Vec<_>>(),
        )
        .into_response()
    })
    .await
}

#[derive(Deserialize)]
struct ApplyBody {
    log: String,
    place: Place,
    #[serde(default)]
    params: serde_json::Map<String, Value>,
    insight: Option<String>,
}

async fn apply_template(
    State(catalog): State<Arc<Catalog>>,
    UrlPath(id): UrlPath<String>,
    Json(body): Json<ApplyBody>,
) -> Response {
    blocking(move || {
        let Some(template) = catalog.template(&id) else {
            return detail(StatusCode::NOT_FOUND, "Нет такого шаблона");
        };
        let Some(log) = crate::process::read_log(&catalog.root, &body.log) else {
            return detail(StatusCode::NOT_FOUND, "Журнал не найден");
        };
        let applied = match apply(
            &template,
            &body.log,
            &log,
            &body.place,
            &body.params,
            None,
            body.insight.clone(),
        ) {
            Ok(applied) => applied,
            Err(e) => return detail(StatusCode::UNPROCESSABLE_ENTITY, &e),
        };
        let tools = crate::workflows::catalog_in(&catalog.base());
        if let Err(errors) = workflow_engine::validate(&applied.workflow, &tools) {
            return detail(StatusCode::UNPROCESSABLE_ENTITY, &errors.join("; "));
        }
        let simulation = workflow_engine::simulate(&applied.workflow, &tools, &applied.inputs);
        Json(
            json!({"workflow": applied.workflow, "params": applied.params, "simulation": simulation,
                    "cases": applied.inputs.len(), "template": view(&template, &catalog.uses())}),
        )
        .into_response()
    })
    .await
}

#[derive(Deserialize)]
struct Publish {
    name: Option<String>,
    description: Option<String>,
}

async fn publish(
    State(catalog): State<Arc<Catalog>>,
    UrlPath(id): UrlPath<String>,
    headers: HeaderMap,
    Json(body): Json<Publish>,
) -> Response {
    let author = crate::portal_user(&headers);
    blocking(move || {
        let Some(workflow) = crate::workflows::workflows_in(&catalog.base().join("repo"))
            .into_iter()
            .find(|w| w.id == id)
        else {
            return detail(StatusCode::NOT_FOUND, "Workflow не найден");
        };
        let (places, params, definition) = match generalize(&workflow) {
            Ok(found) => found,
            Err(e) => return detail(StatusCode::UNPROCESSABLE_ENTITY, &e),
        };
        let answers = match places[0].as_str() {
            "transition" => vec![InsightKind::Bottleneck],
            "handoff" => vec![InsightKind::Reassignment],
            _ => vec![InsightKind::Rework, InsightKind::Deviation],
        };
        let clip = |text: Option<String>, limit: usize| {
            text.map(|t| t.trim().chars().take(limit).collect::<String>())
                .filter(|t| !t.is_empty())
        };
        let template = Template {
            id: format!("team-{}", workflow.id)
                .chars()
                .take(48)
                .collect::<String>()
                .trim_end_matches('-')
                .to_owned(),
            name: clip(body.name, 120).unwrap_or_else(|| {
                definition["name"]
                    .as_str()
                    .unwrap_or(&workflow.name)
                    .to_owned()
            }),
            description: clip(body.description, 1000)
                .unwrap_or_else(|| "Опубликовано командой".into()),
            places,
            answers,
            params,
            workflow: definition,
            builtin: false,
            author,
            created_at: SystemTime::now()
                .duration_since(UNIX_EPOCH)
                .unwrap_or_default()
                .as_secs(),
        };
        let path = catalog.dir.join(format!("{}.json", template.id));
        let saved = serde_json::to_vec_pretty(&template)
            .map_err(|e| e.to_string())
            .and_then(|bytes| write_atomic(&path, &bytes));
        match saved {
            Ok(()) => (StatusCode::CREATED, Json(view(&template, &catalog.uses()))).into_response(),
            Err(e) => detail(StatusCode::INTERNAL_SERVER_ERROR, &e),
        }
    })
    .await
}

fn write_atomic(path: &Path, bytes: &[u8]) -> Result<(), String> {
    let tmp = path.with_extension("tmp");
    std::fs::write(&tmp, bytes)
        .and_then(|_| std::fs::rename(&tmp, path))
        .map_err(|e| format!("{}: {e}", path.display()))
}

#[derive(Deserialize)]
struct RecommendQuery {
    model: Option<String>,
}

/// Templates for an insight: those answering its kind first, then the most
/// used, each applied at the insight's place and tried on the history.
/// Templates of other kinds are offered only when they are selective.
async fn recommend(
    State(catalog): State<Arc<Catalog>>,
    UrlPath((log_id, insight_id)): UrlPath<(String, String)>,
    Query(query): Query<RecommendQuery>,
) -> Response {
    blocking(move || {
        let (found, _) =
            match crate::improvements::insights_for(&catalog.root, &log_id, query.model.as_deref())
            {
                Ok(found) => found,
                Err(response) => return response,
            };
        let Some((insight, _)) = found.into_iter().find(|(i, _)| i.id == insight_id) else {
            return detail(StatusCode::NOT_FOUND, "Находка не найдена в этих данных");
        };
        let Some(place) = crate::process_map::place_of(&insight.metric) else {
            return Json(json!([])).into_response();
        };
        let log = crate::process::read_log(&catalog.root, &log_id).expect("checked above");
        let (tools, uses) = (
            crate::workflows::catalog_in(&catalog.base()),
            catalog.uses(),
        );
        let mut ranked: Vec<(bool, usize, usize, Value)> = catalog
            .templates()
            .iter()
            .filter_map(|template| {
                let applied = apply(
                    template,
                    &log_id,
                    &log,
                    &place,
                    &Default::default(),
                    None,
                    Some(insight.id.clone()),
                )
                .ok()?;
                workflow_engine::validate(&applied.workflow, &tools).ok()?;
                let simulation =
                    workflow_engine::simulate(&applied.workflow, &tools, &applied.inputs);
                let answers = template.answers.contains(&insight.kind);
                let used = uses.get(&template.id).copied().unwrap_or(0);
                let triggered = simulation.triggered_cases.len();
                // Another kind's template is advice only when it is selective:
                // it acts on some cases but not on most of them.
                if !answers && (triggered == 0 || triggered * 2 > simulation.runs) {
                    return None;
                }
                Some((
                    answers,
                    used,
                    triggered,
                    json!({"template": view(template, &uses), "params": applied.params,
                    "place": place, "answers": answers, "simulation": simulation}),
                ))
            })
            .collect();
        ranked.sort_by_key(|r| std::cmp::Reverse((r.0, r.1, r.2)));
        Json(
            ranked
                .into_iter()
                .take(6)
                .map(|(_, _, _, v)| v)
                .collect::<Vec<_>>(),
        )
        .into_response()
    })
    .await
}
