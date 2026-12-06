//! W4: dry runs over historical inputs: nothing leaves the engine; reached
//! nodes, intended actions and approvals are counted.

use serde_json::json;
use workflow_engine::{Catalog, ToolInfo, Workflow, simulate};

fn escalation() -> Workflow {
    serde_json::from_value(json!({
        "id": "escalation", "name": "Эскалация", "trigger": {"kind": "webhook"}, "start": "check",
        "nodes": [
            {"id": "check", "kind": "condition", "rule": {"left": "{{ trigger.body.wait_minutes }}", "op": "gt", "right": 60},
             "then": "notify", "else": null},
            {"id": "notify", "kind": "notify", "url": "{{ secrets.HOOK }}", "text": "{{ trigger.body.case_id }} ждёт", "next": "ask"},
            {"id": "ask", "kind": "approval", "message": "Создать задачу?", "then": "create", "else": null},
            {"id": "create", "kind": "mcp", "server": "tracker", "tool": "create_issue", "arguments": {"title": "x"}, "next": null}
        ]
    }))
    .unwrap()
}

#[test]
fn a_dry_run_counts_what_would_happen_on_history() {
    let mut catalog = Catalog::default();
    catalog.add(
        "tracker",
        "create_issue",
        ToolInfo {
            writes: true,
            schema: json!({"type": "object"}),
        },
    );
    let inputs = vec![
        (
            "T1".to_owned(),
            json!({"body": {"case_id": "T1", "wait_minutes": 30}}),
        ),
        (
            "T2".to_owned(),
            json!({"body": {"case_id": "T2", "wait_minutes": 150}}),
        ),
        (
            "T3".to_owned(),
            json!({"body": {"case_id": "T3", "wait_minutes": 200}}),
        ),
    ];
    let report = simulate(&escalation(), &catalog, &inputs);
    assert_eq!(report.runs, 3);
    assert_eq!(report.reached.get("check"), Some(&3));
    assert_eq!(report.reached.get("notify"), Some(&2));
    // approvals stop the dry run: the changing tool is never reached
    assert_eq!(report.approvals, 2);
    assert_eq!(report.reached.get("create"), None);
    assert_eq!(report.actions.get("notify"), Some(&2));
    assert_eq!(report.triggered_cases, vec!["T2", "T3"]);
    assert_eq!(report.failures, 0);
}
