//! The overview of a log: variants and the directly-follows graph with
//! frequencies and durations.

use std::collections::{BTreeMap, HashMap};

use serde::Serialize;

use crate::log::EventLog;

#[derive(Clone, Debug, PartialEq, Eq, Serialize)]
pub struct Variant {
    pub activities: Vec<String>,
    /// Ids of the cases following exactly this sequence.
    pub cases: Vec<String>,
}

/// Most frequent first; equally frequent variants in order of first appearance.
pub fn variants(log: &EventLog) -> Vec<Variant> {
    let mut found: Vec<Variant> = Vec::new();
    let mut index: HashMap<Vec<String>, usize> = HashMap::new();
    for case in &log.cases {
        let activities: Vec<String> = case.events.iter().map(|e| e.activity.clone()).collect();
        let at = *index.entry(activities.clone()).or_insert_with(|| {
            found.push(Variant {
                activities,
                cases: Vec::new(),
            });
            found.len() - 1
        });
        found[at].cases.push(case.id.clone());
    }
    found.sort_by_key(|v| std::cmp::Reverse(v.cases.len())); // stable
    found
}

#[derive(Clone, Debug, Default, PartialEq, Serialize)]
pub struct Dfg {
    /// Events per activity.
    pub activities: BTreeMap<String, usize>,
    /// Cases starting / ending with each activity.
    pub start: BTreeMap<String, usize>,
    pub end: BTreeMap<String, usize>,
    /// Sorted by (from, to).
    pub edges: Vec<Edge>,
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize)]
pub struct Edge {
    pub from: String,
    pub to: String,
    pub frequency: usize,
    pub mean_ms: u64,
    pub median_ms: u64,
    /// 90th percentile, nearest rank.
    pub p90_ms: u64,
}

pub fn dfg(log: &EventLog) -> Dfg {
    let mut graph = Dfg::default();
    let mut durations: BTreeMap<(String, String), Vec<u64>> = BTreeMap::new();
    for case in &log.cases {
        for event in &case.events {
            *graph.activities.entry(event.activity.clone()).or_default() += 1;
        }
        if let (Some(first), Some(last)) = (case.events.first(), case.events.last()) {
            *graph.start.entry(first.activity.clone()).or_default() += 1;
            *graph.end.entry(last.activity.clone()).or_default() += 1;
        }
        for pair in case.events.windows(2) {
            let gap = (pair[1].timestamp - pair[0].timestamp).max(0) as u64;
            durations
                .entry((pair[0].activity.clone(), pair[1].activity.clone()))
                .or_default()
                .push(gap);
        }
    }
    graph.edges = durations
        .into_iter()
        .map(|((from, to), mut gaps)| {
            gaps.sort_unstable();
            let stats = Stats::of(&gaps);
            Edge {
                from,
                to,
                frequency: gaps.len(),
                mean_ms: stats.mean,
                median_ms: stats.median,
                p90_ms: stats.p90,
            }
        })
        .collect();
    graph
}

/// Summary of sorted, non-empty durations.
pub(crate) struct Stats {
    pub mean: u64,
    pub median: u64,
    pub p90: u64,
}

impl Stats {
    pub(crate) fn of(sorted: &[u64]) -> Self {
        let n = sorted.len();
        if n == 0 {
            return Self {
                mean: 0,
                median: 0,
                p90: 0,
            };
        }
        let mean = (sorted.iter().map(|&d| u128::from(d)).sum::<u128>() / n as u128) as u64;
        let median = if n % 2 == 1 {
            sorted[n / 2]
        } else {
            (sorted[n / 2 - 1] + sorted[n / 2]) / 2
        };
        let rank = (n * 9).div_ceil(10).max(1); // nearest rank: ceil(0.9 n)
        Self {
            mean,
            median,
            p90: sorted[rank - 1],
        }
    }
}
