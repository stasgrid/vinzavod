//! Deterministic insights for the improvement loop: what is wrong, how many
//! cases it touches, who owns it, what it costs and which metric shows it.
//! Metrics are measured by one implementation for the baseline, the target
//! and the effect after a change. No model is involved.

use std::collections::{BTreeMap, BTreeSet};

use serde::{Deserialize, Serialize};

use crate::bpmn::BpmnModel;
use crate::conformance::align;
use crate::log::EventLog;
use crate::map::{Stats, dfg, variants};

#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(tag = "kind", rename_all = "snake_case")]
pub enum Metric {
    /// Share of cases containing the activity.
    ActivityShare { activity: String },
    /// Share of cases where the activity happens more than once.
    RepeatShare { activity: String },
    /// Median time of the direct transition, in milliseconds.
    TransitionMedian { from: String, to: String },
    /// Share of cases where work passes directly from one team to the other.
    HandoffShare { from: String, to: String },
    /// Median time from the first to the last event, in milliseconds.
    CycleMedian,
    /// Share of cases where work bounces between two teams (a → b → a).
    PingPongShare { a: String, b: String },
    /// Share of cases where the activity is performed by the team.
    PerformerShare { activity: String, team: String },
    /// Share of cases whose last event is the activity.
    EndShare { activity: String },
    /// Share of cases where the activity is done by a team other than its lane.
    OffLaneShare { activity: String, lane: String },
}

impl Metric {
    /// What the metric measures, in words.
    pub fn describe(&self) -> String {
        match self {
            Metric::ActivityShare { activity } => format!("доля кейсов с шагом «{activity}»"),
            Metric::RepeatShare { activity } => format!("доля кейсов с повтором «{activity}»"),
            Metric::TransitionMedian { from, to } => format!("медиана перехода «{from}» → «{to}»"),
            Metric::HandoffShare { from, to } => {
                format!("доля кейсов с передачей «{from}» → «{to}»")
            }
            Metric::CycleMedian => "медиана длительности кейса".into(),
            Metric::PingPongShare { a, b } => format!("доля кейсов с пинг-понгом «{a}» ↔ «{b}»"),
            Metric::PerformerShare { activity, team } => {
                format!("доля кейсов, где «{activity}» выполняет «{team}»")
            }
            Metric::EndShare { activity } => format!("доля кейсов, остановившихся на «{activity}»"),
            Metric::OffLaneShare { activity, lane } => {
                format!("доля кейсов, где «{activity}» выполняет не «{lane}»")
            }
        }
    }

    /// A value of the metric for people: "15 %" for shares, "2,2 ч" for durations.
    pub fn show(&self, value: f64) -> String {
        match self {
            Metric::TransitionMedian { .. } | Metric::CycleMedian => {
                duration(value.max(0.0) as u64)
            }
            _ => format!("{:.0} %", value * 100.0),
        }
    }
}

/// Teams of a case in order, consecutive repeats and unknowns dropped.
fn team_runs(case: &crate::log::Case) -> Vec<&str> {
    let mut runs: Vec<&str> = Vec::new();
    for team in case.events.iter().filter_map(|e| e.resource.as_deref()) {
        if runs.last() != Some(&team) {
            runs.push(team);
        }
    }
    runs
}

/// The unordered team pairs work bounces between in a case (a → b → a).
fn bounces(case: &crate::log::Case) -> BTreeSet<(String, String)> {
    team_runs(case)
        .windows(3)
        .filter(|w| w[0] == w[2])
        .map(|w| {
            if w[0] < w[1] {
                (w[0].to_owned(), w[1].to_owned())
            } else {
                (w[1].to_owned(), w[0].to_owned())
            }
        })
        .collect()
}

#[derive(Clone, Debug, PartialEq, Serialize)]
pub struct Measurement {
    pub value: f64,
    /// Cases the value is based on.
    pub cases: usize,
}

pub fn measure(log: &EventLog, metric: &Metric) -> Measurement {
    let total = log.cases.len();
    let share = |hits: usize| Measurement {
        value: if total == 0 {
            0.0
        } else {
            hits as f64 / total as f64
        },
        cases: total,
    };
    match metric {
        Metric::ActivityShare { activity } => share(
            log.cases
                .iter()
                .filter(|c| c.events.iter().any(|e| &e.activity == activity))
                .count(),
        ),
        Metric::RepeatShare { activity } => share(
            log.cases
                .iter()
                .filter(|c| c.events.iter().filter(|e| &e.activity == activity).count() > 1)
                .count(),
        ),
        Metric::HandoffShare { from, to } => share(
            log.cases
                .iter()
                .filter(|c| {
                    c.events.windows(2).any(|w| {
                        w[0].resource.as_ref() == Some(from) && w[1].resource.as_ref() == Some(to)
                    })
                })
                .count(),
        ),
        Metric::TransitionMedian { from, to } => {
            let mut gaps = Vec::new();
            let mut cases = 0;
            for case in &log.cases {
                let before = gaps.len();
                for w in case.events.windows(2) {
                    if &w[0].activity == from && &w[1].activity == to {
                        gaps.push((w[1].timestamp - w[0].timestamp).max(0) as u64);
                    }
                }
                cases += usize::from(gaps.len() > before);
            }
            gaps.sort_unstable();
            Measurement {
                value: Stats::of(&gaps).median as f64,
                cases,
            }
        }
        Metric::PingPongShare { a, b } => {
            let pair = if a < b {
                (a.clone(), b.clone())
            } else {
                (b.clone(), a.clone())
            };
            share(
                log.cases
                    .iter()
                    .filter(|c| bounces(c).contains(&pair))
                    .count(),
            )
        }
        Metric::PerformerShare { activity, team } => share(
            log.cases
                .iter()
                .filter(|c| {
                    c.events
                        .iter()
                        .any(|e| &e.activity == activity && e.resource.as_ref() == Some(team))
                })
                .count(),
        ),
        Metric::OffLaneShare { activity, lane } => share(
            log.cases
                .iter()
                .filter(|c| {
                    c.events.iter().any(|e| {
                        &e.activity == activity && e.resource.as_ref().is_some_and(|r| r != lane)
                    })
                })
                .count(),
        ),
        Metric::EndShare { activity } => share(
            log.cases
                .iter()
                .filter(|c| c.events.last().is_some_and(|e| &e.activity == activity))
                .count(),
        ),
        Metric::CycleMedian => {
            let mut cycles = cycle_times(log, |_| true);
            cycles.sort_unstable();
            Measurement {
                value: Stats::of(&cycles).median as f64,
                cases: cycles.len(),
            }
        }
    }
}

fn cycle_times(log: &EventLog, keep: impl Fn(&str) -> bool) -> Vec<u64> {
    log.cases
        .iter()
        .filter(|c| keep(&c.id))
        .filter_map(|c| {
            Some((c.events.last()?.timestamp - c.events.first()?.timestamp).max(0) as u64)
        })
        .collect()
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum InsightKind {
    Bottleneck,
    Rework,
    Deviation,
    Reassignment,
    DataGap,
    /// Work bounces between two teams.
    PingPong,
    /// A step is done by a team whose lane it is not.
    PerformerMismatch,
    /// Cases stopped at an intermediate step long ago.
    Stuck,
}

/// The lowest step of the automation ladder expected to fix it.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Action {
    /// Change a regulation in the process model (Stormbpmn).
    ProcessChange,
    /// Change a rule or configuration (change factory).
    AutomationChange,
    /// Build a tool, workflow or service (software factory).
    NewTool,
    /// Start recording the missing events.
    DataCollection,
}

#[derive(Clone, Debug, PartialEq, Serialize)]
pub struct Insight {
    /// Stable across runs on the same data; tasks refer to it.
    pub id: String,
    pub kind: InsightKind,
    pub title: String,
    pub owner: Option<String>,
    pub affected_cases: usize,
    /// Up to five cases, in log order.
    pub example_cases: Vec<String>,
    /// Estimated hours lost per week (0 when no time cost is visible).
    pub weekly_hours_lost: f64,
    pub action: Action,
    pub metric: Metric,
    pub baseline: f64,
}

/// A behaviour counts when it touches at least this share of cases.
const MIN_SHARE: f64 = 0.05;
/// Transitions shorter than this are not bottlenecks.
const MIN_WAIT_MS: u64 = 30 * 60_000;
const HOUR_MS: f64 = 3_600_000.0;

/// Insights from the log and, when given, the regulation it should follow;
/// most costly first.
pub fn insights(log: &EventLog, regulation: Option<&BpmnModel>) -> Vec<Insight> {
    let total = log.cases.len().max(1);
    let weeks = weeks_spanned(log);
    let enough = |cases: usize| cases > 0 && cases as f64 / total as f64 >= MIN_SHARE;
    let mut found = Vec::new();

    // Most frequent resource performing an activity: its owner in the log.
    let mut performers: BTreeMap<&str, BTreeMap<&str, usize>> = BTreeMap::new();
    for event in log.cases.iter().flat_map(|c| &c.events) {
        if let Some(team) = &event.resource {
            *performers
                .entry(&event.activity)
                .or_default()
                .entry(team)
                .or_default() += 1;
        }
    }
    let owner_of = |activity: &str| -> Option<String> {
        let lane = regulation.and_then(|r| r.lanes.get(activity)).cloned();
        lane.or_else(|| {
            performers
                .get(activity)?
                .iter()
                .max_by_key(|(team, n)| (**n, std::cmp::Reverse(**team)))
                .map(|(t, _)| t.to_string())
        })
    };
    let cases_where = |test: &dyn Fn(&crate::log::Case) -> bool| -> Vec<String> {
        log.cases
            .iter()
            .filter(|c| test(c))
            .map(|c| c.id.clone())
            .collect()
    };
    let extra_hours = |cases: &[String]| -> f64 {
        let set: BTreeSet<&str> = cases.iter().map(String::as_str).collect();
        let median = |mut v: Vec<u64>| {
            v.sort_unstable();
            Stats::of(&v).median as f64
        };
        let (with, without) = (
            median(cycle_times(log, |id| set.contains(id))),
            median(cycle_times(log, |id| !set.contains(id))),
        );
        (with - without).max(0.0) / HOUR_MS
    };

    // Bottleneck: the frequent transition with the largest total waiting time.
    // Leaving an activity that ends most of the cases it occurs in is a
    // return (a reopening), not a wait: it shows up as rework instead.
    let graph = dfg(log);
    let usually_ends = |activity: &str| {
        let ends = graph.end.get(activity).copied().unwrap_or(0);
        let occurrences = graph.activities.get(activity).copied().unwrap_or(0);
        occurrences > 0 && ends * 2 > occurrences
    };
    if let Some(edge) = graph
        .edges
        .iter()
        .filter(|e| {
            e.frequency >= 3
                && enough(e.frequency)
                && e.median_ms >= MIN_WAIT_MS
                && !usually_ends(&e.from)
        })
        .max_by_key(|e| {
            (
                e.frequency as u128 * u128::from(e.median_ms),
                std::cmp::Reverse((e.from.clone(), e.to.clone())),
            )
        })
    {
        let cases = cases_where(&|c| {
            c.events
                .windows(2)
                .any(|w| w[0].activity == edge.from && w[1].activity == edge.to)
        });
        found.push(Insight {
            id: format!("bottleneck:{}>{}", edge.from, edge.to),
            kind: InsightKind::Bottleneck,
            title: format!(
                "Узкое место: {} → {}, медиана {}",
                edge.from,
                edge.to,
                duration(edge.median_ms)
            ),
            owner: owner_of(&edge.to),
            affected_cases: cases.len(),
            example_cases: cases.iter().take(5).cloned().collect(),
            weekly_hours_lost: edge.frequency as f64 / weeks * edge.median_ms as f64 / HOUR_MS,
            action: Action::NewTool,
            metric: Metric::TransitionMedian {
                from: edge.from.clone(),
                to: edge.to.clone(),
            },
            baseline: edge.median_ms as f64,
        });
    }

    // Rework: an activity repeated within cases.
    for activity in graph.activities.keys() {
        let cases =
            cases_where(&|c| c.events.iter().filter(|e| &e.activity == activity).count() > 1);
        if enough(cases.len()) {
            found.push(Insight {
                id: format!("rework:{activity}"),
                kind: InsightKind::Rework,
                title: format!(
                    "Повторы: «{activity}» выполняется больше одного раза в {} кейсах",
                    cases.len()
                ),
                owner: owner_of(activity),
                affected_cases: cases.len(),
                example_cases: cases.iter().take(5).cloned().collect(),
                weekly_hours_lost: cases.len() as f64 / weeks * extra_hours(&cases),
                action: Action::ProcessChange,
                metric: Metric::RepeatShare {
                    activity: activity.clone(),
                },
                baseline: cases.len() as f64 / total as f64,
            });
        }
    }

    // Ping-pong: work bounces between two teams in at least three cases.
    let mut bounced: BTreeMap<(String, String), Vec<String>> = BTreeMap::new();
    for case in &log.cases {
        for pair in bounces(case) {
            bounced.entry(pair).or_default().push(case.id.clone());
        }
    }
    for ((a, b), cases) in bounced
        .into_iter()
        .filter(|(_, c)| c.len() >= 3 && enough(c.len()))
    {
        found.push(Insight {
            id: format!("ping-pong:{a}<>{b}"),
            kind: InsightKind::PingPong,
            title: format!(
                "Пинг-понг между «{a}» и «{b}»: работа возвращается обратно в {} кейсах",
                cases.len()
            ),
            owner: Some(a.clone()),
            affected_cases: cases.len(),
            example_cases: cases.iter().take(5).cloned().collect(),
            weekly_hours_lost: cases.len() as f64 / weeks * extra_hours(&cases),
            action: Action::ProcessChange,
            baseline: cases.len() as f64 / total as f64,
            metric: Metric::PingPongShare { a, b },
        });
    }

    // Stuck: cases that stopped at a step which usually does not end a case,
    // idle for longer than nine of ten finished cases take in total (and at
    // least a day) by the end of the log.
    let log_end = log
        .cases
        .iter()
        .flat_map(|c| &c.events)
        .map(|e| e.timestamp)
        .max()
        .unwrap_or(0);
    let mut finished: Vec<u64> = log
        .cases
        .iter()
        .filter(|c| c.events.last().is_some_and(|e| usually_ends(&e.activity)))
        .filter_map(|c| {
            Some((c.events.last()?.timestamp - c.events.first()?.timestamp).max(0) as u64)
        })
        .collect();
    finished.sort_unstable();
    if !finished.is_empty() {
        let p90 = finished[(finished.len() * 9).div_ceil(10).max(1) - 1];
        let limit = p90.max(24 * 3_600_000) as i64;
        let mut stuck: BTreeMap<String, (Vec<String>, i64)> = BTreeMap::new();
        for case in &log.cases {
            let Some(last) = case.events.last() else {
                continue;
            };
            let idle = log_end - last.timestamp;
            if !usually_ends(&last.activity) && idle > limit {
                let entry = stuck.entry(last.activity.clone()).or_default();
                entry.0.push(case.id.clone());
                entry.1 += idle;
            }
        }
        for (activity, (cases, idle)) in stuck.into_iter().filter(|(_, (c, _))| enough(c.len())) {
            found.push(Insight {
                id: format!("stuck:{activity}"),
                kind: InsightKind::Stuck,
                title: format!(
                    "Зависшие кейсы: {} кейсов остановились на «{activity}» и давно не двигаются",
                    cases.len()
                ),
                owner: owner_of(&activity),
                affected_cases: cases.len(),
                example_cases: cases.iter().take(5).cloned().collect(),
                weekly_hours_lost: idle as f64 / HOUR_MS / weeks,
                action: Action::ProcessChange,
                baseline: cases.len() as f64 / total as f64,
                metric: Metric::EndShare { activity },
            });
        }
    }

    if let Some(model) = regulation {
        // A step done by another lane's team (teams without a lane are
        // reported as reassignments below).
        let lane_names: BTreeSet<&str> = model.lane_names.iter().map(String::as_str).collect();
        let mut wrong: BTreeMap<(String, String), BTreeSet<String>> = BTreeMap::new();
        // Per step: occurrences by lane teams, those by another lane's team, their cases.
        let mut tally: BTreeMap<String, (usize, usize, BTreeSet<String>)> = BTreeMap::new();
        for case in &log.cases {
            for event in &case.events {
                if let (Some(lane), Some(team)) =
                    (model.lanes.get(&event.activity), &event.resource)
                    && lane_names.contains(team.as_str())
                {
                    let entry = tally.entry(event.activity.clone()).or_default();
                    entry.0 += 1;
                    if lane != team {
                        entry.1 += 1;
                        entry.2.insert(case.id.clone());
                        wrong
                            .entry((event.activity.clone(), team.clone()))
                            .or_default()
                            .insert(case.id.clone());
                    }
                }
            }
        }
        let order: BTreeMap<&str, usize> = log
            .cases
            .iter()
            .enumerate()
            .map(|(i, c)| (c.id.as_str(), i))
            .collect();
        // Mostly "another team": one systematic mismatch, not many small ones.
        let systematic: BTreeSet<String> = tally
            .iter()
            .filter(|(_, (known, off, _))| off * 2 > *known)
            .map(|(activity, _)| activity.clone())
            .collect();
        for activity in &systematic {
            let (known, off, cases) = &tally[activity];
            let mut cases: Vec<String> = cases.iter().cloned().collect();
            cases.sort_by_key(|id| order.get(id.as_str()).copied().unwrap_or(usize::MAX));
            let lane = model.lanes.get(activity).cloned().unwrap_or_default();
            found.push(Insight {
                id: format!("performer:{activity}>*"),
                kind: InsightKind::PerformerMismatch,
                title: format!(
                    "«{activity}»: по регламенту шаг выполняет «{lane}», а в журнале — другие команды в {off} из {known} случаев. \
                     Регламент устарел или в событии записан получатель, а не исполнитель"
                ),
                owner: Some(lane.clone()),
                affected_cases: cases.len(),
                example_cases: cases.iter().take(5).cloned().collect(),
                weekly_hours_lost: 0.0,
                action: Action::ProcessChange,
                baseline: cases.len() as f64 / total as f64,
                metric: Metric::OffLaneShare {
                    activity: activity.clone(),
                    lane,
                },
            });
        }
        wrong.retain(|(activity, _), _| !systematic.contains(activity));
        for ((activity, team), cases) in wrong.into_iter().filter(|(_, c)| enough(c.len())) {
            let mut cases: Vec<String> = cases.into_iter().collect();
            cases.sort_by_key(|id| order.get(id.as_str()).copied().unwrap_or(usize::MAX));
            let lane = model.lanes.get(&activity).cloned();
            found.push(Insight {
                id: format!("performer:{activity}>{team}"),
                kind: InsightKind::PerformerMismatch,
                title: format!(
                    "«{activity}» по регламенту выполняет «{}», а фактически «{team}» в {} кейсах",
                    lane.clone().unwrap_or_default(),
                    cases.len()
                ),
                owner: lane,
                affected_cases: cases.len(),
                example_cases: cases.iter().take(5).cloned().collect(),
                weekly_hours_lost: cases.len() as f64 / weeks * extra_hours(&cases),
                action: Action::ProcessChange,
                baseline: cases.len() as f64 / total as f64,
                metric: Metric::PerformerShare { activity, team },
            });
        }

        // Reassignment: work handed to a team the regulation has no lane for.
        let lanes: BTreeSet<&str> = model.lane_names.iter().map(String::as_str).collect();
        if !lanes.is_empty() {
            let mut pairs: BTreeMap<(String, String), Vec<String>> = BTreeMap::new();
            for case in &log.cases {
                let mut seen = BTreeSet::new();
                for w in case.events.windows(2) {
                    if let (Some(from), Some(to)) = (&w[0].resource, &w[1].resource)
                        && from != to
                        && !lanes.contains(to.as_str())
                        && seen.insert((from.clone(), to.clone()))
                    {
                        pairs
                            .entry((from.clone(), to.clone()))
                            .or_default()
                            .push(case.id.clone());
                    }
                }
            }
            for ((from, to), cases) in pairs.into_iter().filter(|(_, cases)| enough(cases.len())) {
                found.push(Insight {
                    id: format!("reassignment:{from}>{to}"),
                    kind: InsightKind::Reassignment,
                    title: format!(
                        "Передачи из «{from}» в «{to}», которой нет в регламенте: {} кейсов",
                        cases.len()
                    ),
                    owner: Some(from.clone()),
                    affected_cases: cases.len(),
                    example_cases: cases.iter().take(5).cloned().collect(),
                    weekly_hours_lost: cases.len() as f64 / weeks * extra_hours(&cases),
                    action: Action::AutomationChange,
                    metric: Metric::HandoffShare { from, to },
                    baseline: cases.len() as f64 / total as f64,
                });
            }
        }

        // Deviations from the regulation, grouped by extra and missing steps.
        let mut groups: BTreeMap<(Vec<String>, Vec<String>), Vec<String>> = BTreeMap::new();
        for variant in variants(log) {
            let trace: Vec<&str> = variant.activities.iter().map(String::as_str).collect();
            let Ok(alignment) = align(&model.net, &trace) else {
                continue;
            };
            if alignment.cost == 0 {
                continue;
            }
            let pick = |log_side: bool| -> Vec<String> {
                let set: BTreeSet<String> = alignment
                    .moves
                    .iter()
                    .filter(|(l, m)| {
                        if log_side {
                            l.is_some() && m.is_none()
                        } else {
                            l.is_none() && m.is_some()
                        }
                    })
                    .filter_map(|(l, m)| if log_side { l.clone() } else { m.clone() })
                    .collect();
                set.into_iter().collect()
            };
            groups
                .entry((pick(true), pick(false)))
                .or_default()
                .extend(variant.cases);
        }
        for ((extra, missing), mut cases) in
            groups.into_iter().filter(|(_, cases)| enough(cases.len()))
        {
            let order: BTreeMap<&str, usize> = log
                .cases
                .iter()
                .enumerate()
                .map(|(i, c)| (c.id.as_str(), i))
                .collect();
            cases.sort_by_key(|id| order.get(id.as_str()).copied().unwrap_or(usize::MAX));
            let describe = |label: &str, list: &[String]| {
                (!list.is_empty()).then(|| format!("{label}: {}", list.join(", ")))
            };
            let parts: Vec<String> = [
                describe("лишние шаги", &extra),
                describe("пропущены", &missing),
            ]
            .into_iter()
            .flatten()
            .collect();
            let key = extra
                .first()
                .or(missing.first())
                .cloned()
                .unwrap_or_default();
            let metric = Metric::ActivityShare {
                activity: key.clone(),
            };
            let baseline = measure(log, &metric).value;
            found.push(Insight {
                id: format!("deviation:{}|{}", extra.join(","), missing.join(",")),
                kind: InsightKind::Deviation,
                title: format!(
                    "Отклонение от регламента ({}) в {} кейсах",
                    parts.join("; "),
                    cases.len()
                ),
                owner: owner_of(&key),
                affected_cases: cases.len(),
                example_cases: cases.iter().take(5).cloned().collect(),
                weekly_hours_lost: cases.len() as f64 / weeks * extra_hours(&cases),
                action: Action::ProcessChange,
                metric,
                baseline,
            });
        }

        // Data gaps: regulated steps the log never records.
        let seen: BTreeSet<&str> = log
            .cases
            .iter()
            .flat_map(|c| &c.events)
            .map(|e| e.activity.as_str())
            .collect();
        let tasks: BTreeSet<&str> = model
            .net
            .transitions
            .iter()
            .filter_map(|t| t.label.as_deref())
            .collect();
        for task in tasks.difference(&seen) {
            found.push(Insight {
                id: format!("data-gap:{task}"),
                kind: InsightKind::DataGap,
                title: format!("Шаг регламента «{task}» не встречается в журнале: события не собираются или шаг не выполняется"),
                owner: owner_of(task),
                affected_cases: 0,
                example_cases: vec![],
                weekly_hours_lost: 0.0,
                action: Action::DataCollection,
                metric: Metric::ActivityShare { activity: task.to_string() },
                baseline: 0.0,
            });
        }
    }

    found.sort_by(|a, b| {
        b.weekly_hours_lost
            .total_cmp(&a.weekly_hours_lost)
            .then(b.affected_cases.cmp(&a.affected_cases))
            .then(a.id.cmp(&b.id))
    });
    found
}

fn weeks_spanned(log: &EventLog) -> f64 {
    let times: Vec<i64> = log
        .cases
        .iter()
        .flat_map(|c| &c.events)
        .map(|e| e.timestamp)
        .collect();
    match (times.iter().min(), times.iter().max()) {
        (Some(first), Some(last)) => ((last - first) as f64 / (7.0 * 24.0 * HOUR_MS)).max(1.0),
        _ => 1.0,
    }
}

/// "45 мин", "2 ч", "1,5 дн".
pub fn duration(ms: u64) -> String {
    let minutes = ms as f64 / 60_000.0;
    let format = |value: f64, unit: &str| {
        let text = if (value - value.round()).abs() < 0.05 {
            format!("{value:.0}")
        } else {
            format!("{value:.1}").replace('.', ",")
        };
        format!("{text} {unit}")
    };
    if minutes < 60.0 {
        format(minutes, "мин")
    } else if minutes < 48.0 * 60.0 {
        format(minutes / 60.0, "ч")
    } else {
        format(minutes / 1440.0, "дн")
    }
}
