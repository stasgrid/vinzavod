//! How long cases take, what gets redone, and how work moves between teams.

use std::collections::{BTreeMap, BTreeSet};

use serde::Serialize;

use crate::log::EventLog;
use crate::map::Stats;

#[derive(Clone, Debug, Default, PartialEq, Eq, Serialize)]
pub struct DurationStats {
    pub mean_ms: u64,
    pub median_ms: u64,
    /// 90th percentile, nearest rank.
    pub p90_ms: u64,
}

#[derive(Clone, Debug, Default, PartialEq, Eq, Serialize)]
pub struct Performance {
    pub cases: usize,
    /// From the first to the last event of each case.
    pub cycle: DurationStats,
    /// Activity -> number of cases where it happened more than once.
    pub rework: BTreeMap<String, usize>,
    pub cases_with_rework: usize,
}

pub fn performance(log: &EventLog) -> Performance {
    let mut cycles: Vec<u64> = Vec::new();
    let mut rework: BTreeMap<String, usize> = BTreeMap::new();
    let mut cases_with_rework = 0;
    for case in &log.cases {
        if let (Some(first), Some(last)) = (case.events.first(), case.events.last()) {
            cycles.push((last.timestamp - first.timestamp).max(0) as u64);
        }
        let mut seen = BTreeSet::new();
        let mut repeated = BTreeSet::new();
        for event in &case.events {
            if !seen.insert(event.activity.as_str()) {
                repeated.insert(event.activity.as_str());
            }
        }
        cases_with_rework += usize::from(!repeated.is_empty());
        for activity in repeated {
            *rework.entry(activity.to_owned()).or_default() += 1;
        }
    }
    cycles.sort_unstable();
    let stats = Stats::of(&cycles);
    Performance {
        cases: log.cases.len(),
        cycle: DurationStats {
            mean_ms: stats.mean,
            median_ms: stats.median,
            p90_ms: stats.p90,
        },
        rework,
        cases_with_rework,
    }
}

/// Work passing from one resource to the next within a case.
#[derive(Clone, Debug, PartialEq, Eq, Serialize)]
pub struct Handoff {
    pub from: String,
    pub to: String,
    pub count: usize,
    /// Cases where it happened, each once.
    pub cases: Vec<String>,
}

/// Most frequent first, then by (from, to).
pub fn handoffs(log: &EventLog) -> Vec<Handoff> {
    let mut found: BTreeMap<(String, String), (usize, Vec<String>)> = BTreeMap::new();
    for case in &log.cases {
        for pair in case.events.windows(2) {
            let (Some(from), Some(to)) = (&pair[0].resource, &pair[1].resource) else {
                continue;
            };
            if from == to {
                continue;
            }
            let entry = found.entry((from.clone(), to.clone())).or_default();
            entry.0 += 1;
            if entry.1.last() != Some(&case.id) {
                entry.1.push(case.id.clone());
            }
        }
    }
    let mut list: Vec<Handoff> = found
        .into_iter()
        .map(|((from, to), (count, cases))| Handoff {
            from,
            to,
            count,
            cases,
        })
        .collect();
    list.sort_by_key(|h| std::cmp::Reverse(h.count)); // stable: ties stay in (from, to) order
    list
}
