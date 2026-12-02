//! Writes the BPMN export of a discovered model to stdout, for a manual check
//! in Stormbpmn, Camunda Modeler or demo.bpmn.io:
//!   cargo run -p process-mining --example export_bpmn > model.bpmn

use process_mining::{BpmnModel, Case, Event, EventLog, inductive_miner};

fn main() {
    let traces = [
        ("abcd", 3),
        ("acbd", 2),
        ("aed", 1),
        ("abd", 1),
        ("abcbd", 1),
    ];
    let mut cases = Vec::new();
    for (trace, count) in traces {
        for _ in 0..count {
            let events = trace
                .chars()
                .enumerate()
                .map(|(i, a)| Event {
                    activity: a.to_string(),
                    timestamp: i as i64,
                    resource: None,
                    attributes: Default::default(),
                })
                .collect();
            cases.push(Case {
                id: format!("c{}", cases.len()),
                events,
            });
        }
    }
    let tree = inductive_miner(&EventLog { cases }, 0.0);
    eprintln!("{tree}");
    print!("{}", BpmnModel::export(&tree, &Default::default()));
}
