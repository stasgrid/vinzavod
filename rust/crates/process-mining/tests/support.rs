//! Shared test helpers: logs from compact traces.
#![allow(dead_code)]

use process_mining::{Case, Event, EventLog};

/// One case per trace repetition; each char is an activity, one second apart.
pub fn log(traces: &[(&str, usize)]) -> EventLog {
    let mut cases = Vec::new();
    for (trace, count) in traces {
        for _ in 0..*count {
            let events = trace
                .chars()
                .enumerate()
                .map(|(i, a)| Event {
                    activity: a.to_string(),
                    timestamp: i as i64 * 1000,
                    resource: None,
                    attributes: Default::default(),
                })
                .collect();
            cases.push(Case {
                id: format!("c{}", cases.len() + 1),
                events,
            });
        }
    }
    EventLog { cases }
}
