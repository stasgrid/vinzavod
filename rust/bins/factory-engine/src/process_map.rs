//! The live process map: the process as it runs (directly-follows graph)
//! with the center's automations on it. A workflow anchored to a spot of the
//! process shows its live executions there; improvement tasks show where work
//! is under way; insights nobody has taken are the open opportunities; and a
//! replay of the history marks the moments the automations would have acted.

use std::collections::{BTreeMap, BTreeSet};
use std::path::PathBuf;
use std::sync::Arc;
use std::time::{SystemTime, UNIX_EPOCH};

use axum::extract::{Path as UrlPath, Query, State};
use axum::http::StatusCode;
use axum::response::{IntoResponse, Response};
use axum::routing::get;
use axum::{Json, Router};
use process_mining::{Case, EventLog, Metric, dfg, handoffs};
use serde::Deserialize;
use serde_json::{Value, json};
use workflow_engine::{ExecutionStatus, Place, Workflow};

/// The replay covers the most recent cases only.
const REPLAY_CASES: usize = 200;
const DAY_MS: u64 = 24 * 3_600_000;

struct Map {
    root: PathBuf,
}

pub fn router(root: PathBuf) -> Router {
    Router::new()
        .route("/api/process/logs/{id}/live", get(live))
        .with_state(Arc::new(Map { root }))
}

/// The spot of the map an insight's metric is about.
pub fn place_of(metric: &Metric) -> Option<Place> {
    match metric {
        Metric::ActivityShare { activity } | Metric::RepeatShare { activity } => {
            Some(Place::Activity {
                activity: activity.clone(),
            })
        }
        Metric::TransitionMedian { from, to } => Some(Place::Transition {
            from: from.clone(),
            to: to.clone(),
        }),
        Metric::PingPongShare { a, b } => Some(Place::Handoff {
            from: a.clone(),
            to: b.clone(),
        }),
        Metric::PerformerShare { activity, .. }
        | Metric::EndShare { activity }
        | Metric::OffLaneShare { activity, .. } => Some(Place::Activity {
            activity: activity.clone(),
        }),
        Metric::HandoffShare { from, to } => Some(Place::Handoff {
            from: from.clone(),
            to: to.clone(),
        }),
        Metric::CycleMedian => None,
    }
}

/// Whether the log has the place: the activity, a direct transition, or a
/// direct handoff between the teams.
pub fn has_place(log: &EventLog, place: &Place) -> bool {
    log.cases.iter().any(|case| match place {
        Place::Activity { activity } => case.events.iter().any(|e| &e.activity == activity),
        Place::Transition { from, to } => case
            .events
            .windows(2)
            .any(|w| &w[0].activity == from && &w[1].activity == to),
        Place::Handoff { from, to } => case
            .events
            .windows(2)
            .any(|w| w[0].resource.as_ref() == Some(from) && w[1].resource.as_ref() == Some(to)),
    })
}

/// Where in a case the transition ends: the first `to` after `from`, or the
/// last event when the case never gets there. Indices of (begin, end).
fn transition_in(case: &Case, from: &str, to: &str) -> Option<(usize, usize)> {
    let begin = case.events.iter().position(|e| e.activity == from)?;
    let end = case.events[begin + 1..]
        .iter()
        .position(|e| e.activity == to)
        .map(|i| begin + 1 + i)
        .unwrap_or(case.events.len() - 1);
    Some((begin, end))
}

/// The trigger input a source system would send for each case at the place:
/// the general case fields plus the place's own (`wait_minutes`,
/// `repeat_count` or `handoff`). A transition only concerns the cases that
/// reach its start.
pub fn place_inputs(log: &EventLog, place: &Place) -> Vec<(String, Value)> {
    let cases: BTreeMap<&str, &Case> = log.cases.iter().map(|c| (c.id.as_str(), c)).collect();
    crate::workflows::case_inputs(log)
        .into_iter()
        .filter_map(|(id, mut input)| {
            let case = cases.get(id.as_str())?;
            let body = &mut input["body"];
            match place {
                Place::Transition { from, to } => {
                    let (begin, end) = transition_in(case, from, to)?;
                    let (begin, end) = (&case.events[begin], &case.events[end]);
                    body["wait_minutes"] = json!((end.timestamp - begin.timestamp).max(0) / 60_000);
                    body["team"] = json!(begin.resource);
                }
                Place::Activity { activity } => {
                    let hits: Vec<_> = case
                        .events
                        .iter()
                        .filter(|e| &e.activity == activity)
                        .collect();
                    body["repeat_count"] = json!(hits.len());
                    if let Some(last) = hits.last() {
                        body["team"] = json!(last.resource);
                    }
                }
                Place::Handoff { from, to } => {
                    // Work returned: from → to → from (or back the other way).
                    let teams: Vec<&str> = case
                        .events
                        .iter()
                        .filter_map(|e| e.resource.as_deref())
                        .fold(Vec::new(), |mut runs, t| {
                            if runs.last() != Some(&t) {
                                runs.push(t);
                            }
                            runs
                        });
                    body["ping_pong"] = json!(teams.windows(3).any(|w| w[0] == w[2]
                        && ((w[0] == from.as_str() && w[1] == to.as_str())
                            || (w[0] == to.as_str() && w[1] == from.as_str()))));
                    body["handoff"] = json!(case.events.windows(2).any(|w| {
                        w[0].resource.as_ref() == Some(from) && w[1].resource.as_ref() == Some(to)
                    }));
                }
            }
            Some((id, input))
        })
        .collect()
}

/// The moment of a case an automation at the place would act: the end of
/// the transition, the repeat of the activity, the handoff.
fn moment(case: &Case, place: &Place) -> Option<i64> {
    let last = case.events.last()?.timestamp;
    Some(match place {
        Place::Transition { from, to } => {
            transition_in(case, from, to).map(|(_, end)| case.events[end].timestamp)?
        }
        Place::Activity { activity } => {
            let hits: Vec<i64> = case
                .events
                .iter()
                .filter(|e| &e.activity == activity)
                .map(|e| e.timestamp)
                .collect();
            hits.get(1).or(hits.first()).copied().unwrap_or(last)
        }
        Place::Handoff { from, to } => case
            .events
            .windows(2)
            .find(|w| w[0].resource.as_ref() == Some(from) && w[1].resource.as_ref() == Some(to))
            .map(|w| w[1].timestamp)
            .unwrap_or(last),
    })
}

fn now_ms() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default()
        .as_millis() as u64
}

#[derive(Deserialize)]
struct MapQuery {
    model: Option<String>,
    /// `false` leaves the replay out (agents need the map, not the animation).
    replay: Option<bool>,
}

async fn live(
    State(map): State<Arc<Map>>,
    UrlPath(id): UrlPath<String>,
    Query(query): Query<MapQuery>,
) -> Response {
    tokio::task::spawn_blocking(move || {
        build(
            &map.root,
            &id,
            query.model.as_deref(),
            query.replay.unwrap_or(true),
        )
    })
    .await
    .unwrap_or_else(|_| {
        (
            StatusCode::INTERNAL_SERVER_ERROR,
            Json(json!({"detail": "Расчёт прерван"})),
        )
            .into_response()
    })
}

fn build(root: &std::path::Path, log_id: &str, model: Option<&str>, with_replay: bool) -> Response {
    let (found, total) = match crate::improvements::insights_for(root, log_id, model) {
        Ok(found) => found,
        Err(response) => return response,
    };
    let Some(log) = crate::process::read_log(root, log_id) else {
        return (
            StatusCode::NOT_FOUND,
            Json(json!({"detail": "Журнал не найден"})),
        )
            .into_response();
    };
    let graph = dfg(&log);
    let teams = handoffs(&log);
    let on_map = |place: &Place| has_place(&log, place);

    let base = root.join("workflows");
    let anchored: Vec<Workflow> = crate::workflows::workflows_in(&base.join("repo"))
        .into_iter()
        .filter(|w| w.anchor.as_ref().is_some_and(|a| a.log == log_id))
        .collect();
    let executions = crate::workflows::executions_in(&base.join("executions"));
    let (now, catalog) = (now_ms(), crate::workflows::catalog_in(&base));
    let automations: Vec<Value> = anchored
        .iter()
        .map(|w| {
            let anchor = w.anchor.as_ref().expect("filtered above");
            let runs: Vec<_> = executions.iter().filter(|e| e.workflow == w.id).collect();
            let count = |status: ExecutionStatus| runs.iter().filter(|e| e.status == status).count();
            json!({
                "id": w.id, "name": w.name, "trigger": w.trigger, "place": anchor.place, "insight": anchor.insight,
                "on_map": on_map(&anchor.place), "disabled": w.disabled,
                "executions": {
                    "total": runs.len(),
                    "triggered": runs.iter().filter(|e| w.triggered(e)).count(),
                    "failed": count(ExecutionStatus::Failed),
                    "waiting": count(ExecutionStatus::WaitingApproval),
                    "timers": count(ExecutionStatus::WaitingTimer),
                    "last_day": runs.iter().filter(|e| now.saturating_sub(e.started_ms) < DAY_MS).count(),
                    "last_ms": runs.first().map(|e| e.started_ms),
                },
            })
        })
        .collect();

    let tasks: Vec<_> = crate::improvements::tasks_in(root)
        .into_iter()
        .filter(|t| t.log == log_id)
        .collect();
    let improvements: Vec<Value> = tasks
        .iter()
        .map(|t| {
            json!({"id": t.id, "title": t.recommendation.title, "factory": t.recommendation.factory, "status": t.status,
                   "place": place_of(&t.metric), "insight": t.insight["id"], "baseline": t.baseline,
                   "target": t.recommendation.target, "effect": t.effect})
        })
        .collect();

    let mut hours = (0.0, 0.0);
    let opportunities: Vec<Value> = found
        .iter()
        .map(|(insight, recommendation)| {
            let place = place_of(&insight.metric);
            let workflow = anchored.iter().find(|w| {
                let anchor = w.anchor.as_ref().expect("filtered above");
                anchor.insight.as_deref() == Some(insight.id.as_str()) || Some(&anchor.place) == place.as_ref()
            });
            let task = tasks.iter().find(|t| t.insight["id"].as_str() == Some(insight.id.as_str()));
            let covered_by = match (workflow, task) {
                (Some(w), _) => json!({"workflow": w.id}),
                (None, Some(t)) => json!({"improvement": t.id}),
                (None, None) => Value::Null,
            };
            if covered_by.is_null() {
                hours.0 += insight.weekly_hours_lost;
            } else {
                hours.1 += insight.weekly_hours_lost;
            }
            json!({"id": insight.id, "kind": insight.kind, "title": insight.title, "owner": insight.owner,
                   "affected_cases": insight.affected_cases, "weekly_hours_lost": insight.weekly_hours_lost,
                   "place": place, "covered_by": covered_by,
                   "recommendation": {"title": recommendation.title, "factory": recommendation.factory,
                                      "mechanism": recommendation.mechanism}})
        })
        .collect();
    let covered = opportunities
        .iter()
        .filter(|o| !o["covered_by"].is_null())
        .count();

    // Replay: the most recent cases in time order, and the dry-run moments
    // each anchored workflow would have acted at.
    let mut recent: Vec<&Case> = log.cases.iter().filter(|c| !c.events.is_empty()).collect();
    recent.sort_by_key(|c| (c.events[0].timestamp, c.id.clone()));
    let keep = if with_replay { REPLAY_CASES } else { 0 };
    let recent = &recent[recent.len().saturating_sub(keep)..];
    let wanted: BTreeSet<&str> = recent.iter().map(|c| c.id.as_str()).collect();
    let by_id: BTreeMap<&str, &Case> = recent.iter().map(|c| (c.id.as_str(), *c)).collect();
    let mut fires: Vec<Value> = Vec::new();
    for w in &anchored {
        let place = &w.anchor.as_ref().expect("filtered above").place;
        let inputs: Vec<(String, Value)> = place_inputs(&log, place)
            .into_iter()
            .filter(|(id, _)| wanted.contains(id.as_str()))
            .collect();
        for case in workflow_engine::simulate(w, &catalog, &inputs).triggered_cases {
            if let Some(at) = by_id.get(case.as_str()).and_then(|c| moment(c, place)) {
                fires.push(json!({"case": case, "workflow": w.id, "at_ms": at, "place": place}));
            }
        }
    }
    fires.sort_by_key(|f| f["at_ms"].as_i64());
    let cases: Vec<Value> = recent
        .iter()
        .map(|c| {
            json!({"id": c.id, "events": c.events.iter()
                .map(|e| json!({"activity": e.activity, "at_ms": e.timestamp, "team": e.resource}))
                .collect::<Vec<_>>()})
        })
        .collect();

    let teams: Vec<Value> = teams
        .iter()
        .take(30)
        .map(|h| json!({"from": h.from, "to": h.to, "count": h.count, "cases": h.cases.len()}))
        .collect();
    Json(json!({
        "log": log_id, "cases": total, "dfg": graph, "handoffs": teams,
        "automations": automations, "improvements": improvements, "opportunities": opportunities,
        "coverage": {"insights": opportunities.len(), "covered": covered,
                     "hours_open": hours.0, "hours_covered": hours.1},
        "replay": {"cases": cases, "fires": fires},
        "generated_ms": now,
    }))
    .into_response()
}
