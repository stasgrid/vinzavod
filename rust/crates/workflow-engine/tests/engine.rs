//! W1: running and resuming workflows with fake connectors.

use std::sync::Mutex;

use serde_json::{Value, json};
use workflow_engine::{
    Catalog, Connectors, ExecutionStatus, HttpRequest, HttpResponse, Secrets, ToolInfo, Trigger,
    Workflow, resume, run, simulate, validate, wake,
};

/// Records every call; HTTP fails `fail_http` times before succeeding.
#[derive(Default)]
struct Fake {
    http: Mutex<Vec<HttpRequest>>,
    tools: Mutex<Vec<(String, String, Value)>>,
    changes: Mutex<Vec<String>>,
    fail_http: Mutex<u32>,
}

impl Connectors for Fake {
    fn http(&self, request: &HttpRequest) -> Result<HttpResponse, String> {
        self.http.lock().unwrap().push(request.clone());
        let mut fail = self.fail_http.lock().unwrap();
        if *fail > 0 {
            *fail -= 1;
            return Ok(HttpResponse {
                status: 503,
                body: json!("busy"),
            });
        }
        Ok(HttpResponse {
            status: 200,
            body: json!({"ok": true}),
        })
    }
    fn call_tool(&self, server: &str, tool: &str, arguments: &Value) -> Result<Value, String> {
        self.tools
            .lock()
            .unwrap()
            .push((server.into(), tool.into(), arguments.clone()));
        Ok(json!({"issue": "OPS-42"}))
    }
    fn submit_change(&self, text: &str) -> Result<String, String> {
        self.changes.lock().unwrap().push(text.into());
        Ok("c0ffee0000000001".into())
    }
}

fn catalog() -> Catalog {
    let mut catalog = Catalog::default();
    catalog.add(
        "tracker",
        "search_issues",
        ToolInfo { writes: false, schema: json!({"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]}) },
    );
    catalog.add(
        "tracker",
        "create_issue",
        ToolInfo {
            writes: true,
            schema: json!({"type": "object", "properties": {"title": {"type": "string"}, "priority": {"type": "integer"}}, "required": ["title"]}),
        },
    );
    catalog
}

fn secrets() -> Secrets {
    Secrets::from_pairs([("HOOK", "https://chat.example.test/hooks/s3cr3t-t0ken")])
}

fn workflow(json: Value) -> Workflow {
    serde_json::from_value(json).expect("valid workflow")
}

fn escalation() -> Workflow {
    workflow(json!({
        "id": "escalation", "name": "Эскалация", "trigger": {"kind": "webhook"}, "start": "check",
        "nodes": [
            {"id": "check", "kind": "condition", "rule": {"left": "{{ trigger.body.wait_minutes }}", "op": "gt", "right": 120},
             "then": "notify", "else": null},
            {"id": "notify", "kind": "notify", "url": "{{ secrets.HOOK }}",
             "text": "Тикет {{ trigger.body.case_id }} ждёт {{ trigger.body.wait_minutes }} мин", "next": null}
        ]
    }))
}

#[test]
fn a_condition_routes_to_a_templated_notification() {
    let fake = Fake::default();
    let done = run(
        &escalation(),
        &catalog(),
        "e1",
        json!({"body": {"case_id": "SUP-4103", "wait_minutes": 180}}),
        &fake,
        &secrets(),
    );
    assert_eq!(done.status, ExecutionStatus::Succeeded, "{:?}", done.error);
    let sent = fake.http.lock().unwrap().clone();
    assert_eq!(sent.len(), 1);
    assert_eq!(sent[0].method, "POST");
    assert_eq!(sent[0].url, "https://chat.example.test/hooks/s3cr3t-t0ken");
    assert_eq!(
        sent[0].body,
        Some(json!({"text": "Тикет SUP-4103 ждёт 180 мин"}))
    );
    assert_eq!(
        done.steps
            .iter()
            .map(|s| s.node.as_str())
            .collect::<Vec<_>>(),
        ["check", "notify"]
    );

    let quick = run(
        &escalation(),
        &catalog(),
        "e2",
        json!({"body": {"case_id": "SUP-1", "wait_minutes": 30}}),
        &fake,
        &secrets(),
    );
    assert_eq!(quick.status, ExecutionStatus::Succeeded);
    assert_eq!(
        quick.steps.len(),
        1,
        "the else branch is empty: the run ends"
    );
}

#[test]
fn secrets_never_appear_in_the_execution_record() {
    let fake = Fake::default();
    let done = run(
        &escalation(),
        &catalog(),
        "e1",
        json!({"body": {"case_id": "SUP-4103", "wait_minutes": 180}}),
        &fake,
        &secrets(),
    );
    let record = serde_json::to_string(&done).unwrap();
    assert!(!record.contains("s3cr3t-t0ken"), "{record}");
    assert!(record.contains("***"), "{record}");
}

#[test]
fn whole_templates_keep_their_type() {
    let fake = Fake::default();
    let wf = workflow(json!({
        "id": "set", "name": "Поля", "trigger": {"kind": "manual"}, "start": "fields",
        "nodes": [{"id": "fields", "kind": "set", "fields": {"count": "{{ trigger.n }}", "label": "n={{ trigger.n }}", "flag": true}, "next": null}]
    }));
    let done = run(&wf, &catalog(), "e1", json!({"n": 7}), &fake, &secrets());
    assert_eq!(
        done.outputs["fields"],
        json!({"count": 7, "label": "n=7", "flag": true})
    );
}

#[test]
fn http_steps_retry_and_then_fail_with_the_node_named() {
    let wf = |retries: u32| {
        workflow(json!({
            "id": "call", "name": "Вызов", "trigger": {"kind": "manual"}, "start": "api",
            "nodes": [{"id": "api", "kind": "http", "method": "GET", "url": "https://api.example.test/x",
                       "retries": retries, "retry_delay_ms": 0, "next": null}]
        }))
    };
    let fake = Fake::default();
    *fake.fail_http.lock().unwrap() = 2;
    let done = run(&wf(2), &catalog(), "e1", json!({}), &fake, &secrets());
    assert_eq!(done.status, ExecutionStatus::Succeeded);
    assert_eq!(fake.http.lock().unwrap().len(), 3);
    assert_eq!(done.outputs["api"]["status"], 200);

    let fake = Fake::default();
    *fake.fail_http.lock().unwrap() = 2;
    let failed = run(&wf(1), &catalog(), "e2", json!({}), &fake, &secrets());
    assert_eq!(failed.status, ExecutionStatus::Failed);
    assert!(
        failed.error.as_deref().unwrap().contains("api")
            && failed.error.as_deref().unwrap().contains("503"),
        "{:?}",
        failed.error
    );
}

fn ticket_from_insight() -> Workflow {
    workflow(json!({
        "id": "ticket", "name": "Задача по находке", "trigger": {"kind": "manual"}, "start": "find",
        "nodes": [
            {"id": "find", "kind": "mcp", "server": "tracker", "tool": "search_issues",
             "arguments": {"query": "{{ trigger.topic }}"}, "next": "ask"},
            {"id": "ask", "kind": "approval", "message": "Создать задачу «{{ trigger.topic }}»?", "then": "create", "else": "skip"},
            {"id": "create", "kind": "mcp", "server": "tracker", "tool": "create_issue",
             "arguments": {"title": "{{ trigger.topic }}", "priority": "{{ trigger.priority }}"}, "next": null},
            {"id": "skip", "kind": "set", "fields": {"skipped": true}, "next": null}
        ]
    }))
}

#[test]
fn an_approval_pauses_the_run_until_a_person_decides() {
    let fake = Fake::default();
    let input = json!({"topic": "Ускорить проверку лимитов", "priority": 2});
    let waiting = run(
        &ticket_from_insight(),
        &catalog(),
        "e1",
        input.clone(),
        &fake,
        &secrets(),
    );
    assert_eq!(waiting.status, ExecutionStatus::WaitingApproval);
    assert_eq!(waiting.waiting.as_deref(), Some("ask"));
    assert_eq!(
        waiting.approval_message.as_deref(),
        Some("Создать задачу «Ускорить проверку лимитов»?")
    );
    assert_eq!(
        fake.tools.lock().unwrap().len(),
        1,
        "only the read call so far"
    );

    let done = resume(
        &ticket_from_insight(),
        &catalog(),
        waiting.clone(),
        true,
        "Ада",
        &fake,
        &secrets(),
    );
    assert_eq!(done.status, ExecutionStatus::Succeeded, "{:?}", done.error);
    assert_eq!(
        done.outputs["ask"],
        json!({"decision": "approved", "by": "Ада"})
    );
    let calls = fake.tools.lock().unwrap().clone();
    assert_eq!(
        calls[1],
        (
            "tracker".into(),
            "create_issue".into(),
            json!({"title": "Ускорить проверку лимитов", "priority": 2})
        )
    );

    let rejected = resume(
        &ticket_from_insight(),
        &catalog(),
        waiting,
        false,
        "Ада",
        &fake,
        &secrets(),
    );
    assert_eq!(rejected.outputs["skip"], json!({"skipped": true}));
    assert_eq!(rejected.outputs["ask"]["decision"], "rejected");
}

#[test]
fn tool_arguments_are_checked_against_the_schema_before_the_call() {
    let fake = Fake::default();
    let wf = workflow(json!({
        "id": "bad", "name": "Ошибка", "trigger": {"kind": "manual"}, "start": "find",
        "nodes": [{"id": "find", "kind": "mcp", "server": "tracker", "tool": "search_issues", "arguments": {"query": 5}, "next": null}]
    }));
    let failed = run(&wf, &catalog(), "e1", json!({}), &fake, &secrets());
    assert_eq!(failed.status, ExecutionStatus::Failed);
    assert!(
        failed.error.as_deref().unwrap().contains("query"),
        "{:?}",
        failed.error
    );
    assert!(
        fake.tools.lock().unwrap().is_empty(),
        "no call with invalid arguments"
    );
}

#[test]
fn saving_enforces_the_center_rules() {
    assert_eq!(validate(&ticket_from_insight(), &catalog()), Ok(()));
    let unguarded = workflow(json!({
        "id": "u", "name": "Без согласования", "trigger": {"kind": "manual"}, "start": "create",
        "nodes": [{"id": "create", "kind": "mcp", "server": "tracker", "tool": "create_issue", "arguments": {"title": "x"}, "next": null}]
    }));
    let errors = validate(&unguarded, &catalog()).unwrap_err();
    assert!(
        errors
            .iter()
            .any(|e| e.contains("create") && e.contains("согласован")),
        "{errors:?}"
    );
    let unknown = workflow(json!({
        "id": "x", "name": "Чужой", "trigger": {"kind": "manual"}, "start": "a",
        "nodes": [{"id": "a", "kind": "mcp", "server": "erp", "tool": "pay", "arguments": {}, "next": "ghost"}]
    }));
    let errors = validate(&unknown, &catalog()).unwrap_err();
    assert!(errors.iter().any(|e| e.contains("erp")), "{errors:?}");
    assert!(errors.iter().any(|e| e.contains("ghost")), "{errors:?}");
}

#[test]
fn cycles_stop_at_the_step_limit() {
    let fake = Fake::default();
    let wf = workflow(json!({
        "id": "loop", "name": "Цикл", "trigger": {"kind": "manual"}, "start": "again",
        "nodes": [{"id": "again", "kind": "set", "fields": {}, "next": "again"}]
    }));
    let failed = run(&wf, &catalog(), "e1", json!({}), &fake, &secrets());
    assert_eq!(failed.status, ExecutionStatus::Failed);
    assert!(
        failed.error.as_deref().unwrap().contains("шагов"),
        "{:?}",
        failed.error
    );
}

#[test]
fn a_workflow_can_request_a_change_from_the_factory() {
    let fake = Fake::default();
    let wf = workflow(json!({
        "id": "cr", "name": "Запрос", "trigger": {"kind": "manual"}, "start": "ask",
        "nodes": [{"id": "ask", "kind": "change_request", "text": "Квоты GPU больше {{ trigger.n }} направлять в Capacity", "next": null}]
    }));
    let done = run(&wf, &catalog(), "e1", json!({"n": 8}), &fake, &secrets());
    assert_eq!(
        done.outputs["ask"],
        json!({"change_id": "c0ffee0000000001"})
    );
    assert_eq!(
        fake.changes.lock().unwrap().clone(),
        vec!["Квоты GPU больше 8 направлять в Capacity"]
    );
}

/// Stored workflows without an anchor stay byte-for-byte the same; an anchor
/// names the log and the spot of the process map.
#[test]
fn an_anchor_ties_a_workflow_to_a_place_in_the_process() {
    let plain = escalation();
    assert!(plain.anchor.is_none());
    assert!(
        serde_json::to_value(&plain)
            .unwrap()
            .get("anchor")
            .is_none()
    );

    let anchored = workflow(json!({
        "id": "wait", "name": "Ожидание", "trigger": {"kind": "webhook"}, "start": "n",
        "nodes": [{"id": "n", "kind": "set", "fields": {}, "next": null}],
        "anchor": {"log": "demo-tickets", "insight": "bottleneck:a→b",
                   "place": {"kind": "transition", "from": "Проверка лимитов", "to": "Решён"}}
    }));
    let anchor = anchored.anchor.clone().unwrap();
    assert_eq!(anchor.log, "demo-tickets");
    assert_eq!(
        anchor.place,
        workflow_engine::Place::Transition {
            from: "Проверка лимитов".into(),
            to: "Решён".into()
        }
    );
    let back: Workflow = serde_json::from_value(serde_json::to_value(&anchored).unwrap()).unwrap();
    assert_eq!(back, anchored);
}

/// Retries and their delays are bounded, so one execution cannot hang for hours.
#[test]
fn retries_are_bounded() {
    let wf = |retries: u32, delay: u64| {
        workflow(
            json!({"id": "r", "name": "r", "trigger": {"kind": "manual"}, "start": "h",
            "nodes": [{"id": "h", "kind": "http", "method": "GET", "url": "https://example.test/",
                       "retries": retries, "retry_delay_ms": delay, "next": null}]}),
        )
    };
    assert!(validate(&wf(5, 30_000), &catalog()).is_ok());
    assert!(validate(&wf(6, 1000), &catalog()).unwrap_err()[0].contains("повтор"));
    assert!(validate(&wf(1, 30_001), &catalog()).unwrap_err()[0].contains("пауза"));
}

/// A failing step with an error branch: the failure is recorded, its text is
/// available to the branch, and the run goes on there instead of failing.
#[test]
fn an_error_branch_handles_a_failed_step() {
    let fake = Fake::default();
    *fake.fail_http.lock().unwrap() = 10;
    let wf = workflow(
        json!({"id": "e", "name": "e", "trigger": {"kind": "manual"}, "start": "call",
        "nodes": [
            {"id": "call", "kind": "http", "method": "POST", "url": "https://api.example.test/x", "retry_delay_ms": 0,
             "next": "done", "on_error": "alert"},
            {"id": "alert", "kind": "notify", "url": "{{ secrets.HOOK }}", "text": "Сбой: {{ nodes.call.error }}", "next": null},
            {"id": "done", "kind": "set", "fields": {}, "next": null}
        ]}),
    );
    *fake.fail_http.lock().unwrap() = 1; // the call fails once (no retries), the alert succeeds
    let execution = run(&wf, &catalog(), "e1", json!({}), &fake, &secrets());
    assert_eq!(
        execution.status,
        ExecutionStatus::Succeeded,
        "{execution:?}"
    );
    assert!(!execution.steps[0].ok);
    assert_eq!(execution.steps[1].node, "alert");
    let sent = fake.http.lock().unwrap()[1].body.clone().unwrap();
    assert!(
        sent["text"].as_str().unwrap().contains("HTTP 503"),
        "{sent}"
    );
    assert!(!execution.outputs.contains_key("done"));
}

/// A wait pauses the run on disk until its time; waking earlier does nothing.
#[test]
fn a_wait_pauses_until_its_time_and_then_continues() {
    let fake = Fake::default();
    let wf = workflow(
        json!({"id": "w", "name": "w", "trigger": {"kind": "webhook"}, "start": "pause",
        "nodes": [
            {"id": "pause", "kind": "wait", "minutes": 120, "next": "remind"},
            {"id": "remind", "kind": "notify", "url": "{{ secrets.HOOK }}", "text": "Кейс {{ trigger.body.case_id }} всё ещё ждёт", "next": null}
        ]}),
    );
    let execution = run(
        &wf,
        &catalog(),
        "w1",
        json!({"body": {"case_id": "T1"}}),
        &fake,
        &secrets(),
    );
    assert_eq!(execution.status, ExecutionStatus::WaitingTimer);
    assert_eq!(execution.waiting.as_deref(), Some("pause"));
    let due = execution.resume_at_ms.unwrap();
    assert!(due >= execution.started_ms + 120 * 60_000);
    assert!(fake.http.lock().unwrap().is_empty());

    let early = wake(
        &wf,
        &catalog(),
        execution.clone(),
        due - 1,
        &fake,
        &secrets(),
    );
    assert_eq!(early.status, ExecutionStatus::WaitingTimer, "not yet");
    let done = wake(&wf, &catalog(), execution, due, &fake, &secrets());
    assert_eq!(done.status, ExecutionStatus::Succeeded, "{done:?}");
    assert_eq!(done.resume_at_ms, None);
    let sent = fake.http.lock().unwrap()[0].body.clone().unwrap();
    assert_eq!(
        sent["text"], "Кейс T1 всё ещё ждёт",
        "the trigger survives the pause"
    );

    // On history a wait passes at once.
    let report = simulate(
        &wf,
        &catalog(),
        &[("T1".into(), json!({"body": {"case_id": "T1"}}))],
    );
    assert_eq!(report.triggered_cases, vec!["T1".to_owned()]);
}

#[test]
fn waits_error_branches_and_schedules_are_checked() {
    let wf = |node: Value| {
        workflow(
            json!({"id": "v", "name": "v", "trigger": {"kind": "manual"}, "start": "n", "nodes": [node,
            {"id": "end", "kind": "set", "fields": {}, "next": null}]}),
        )
    };
    assert!(
        validate(
            &wf(json!({"id": "n", "kind": "wait", "minutes": 0, "next": "end"})),
            &catalog()
        )
        .is_err()
    );
    assert!(
        validate(
            &wf(json!({"id": "n", "kind": "wait", "minutes": 43_201, "next": "end"})),
            &catalog()
        )
        .is_err()
    );
    assert!(
        validate(
            &wf(json!({"id": "n", "kind": "wait", "minutes": 60, "next": "end"})),
            &catalog()
        )
        .is_ok()
    );
    let missing = validate(
        &wf(json!({"id": "n", "kind": "set", "fields": {}, "next": "end", "on_error": "nowhere"})),
        &catalog(),
    );
    assert!(missing.unwrap_err()[0].contains("nowhere"));
    // A changing tool on the error path still needs an approval before it.
    let unguarded = workflow(
        json!({"id": "u", "name": "u", "trigger": {"kind": "manual"}, "start": "call", "nodes": [
        {"id": "call", "kind": "http", "method": "GET", "url": "https://x.test", "next": null, "on_error": "create"},
        {"id": "create", "kind": "mcp", "server": "tracker", "tool": "create_issue", "arguments": {"title": "x"}, "next": null}]}),
    );
    assert!(validate(&unguarded, &catalog()).is_err());

    let daily: Trigger =
        serde_json::from_value(json!({"kind": "daily", "at": "09:30", "weekdays_only": true}))
            .unwrap();
    assert_eq!(
        daily,
        Trigger::Daily {
            at: "09:30".into(),
            weekdays_only: true,
            utc_offset_minutes: 180
        }
    );
    let bad = workflow(
        json!({"id": "d", "name": "d", "trigger": {"kind": "daily", "at": "25:00"}, "start": "end",
        "nodes": [{"id": "end", "kind": "set", "fields": {}, "next": null}]}),
    );
    assert!(validate(&bad, &catalog()).unwrap_err()[0].contains("25:00"));
    let hooked: Trigger = serde_json::from_value(json!({"kind": "webhook"})).unwrap();
    assert_eq!(
        hooked,
        Trigger::Webhook {
            dedupe_key: None,
            dedupe_hours: None
        },
        "stored webhooks stay valid"
    );
}

/// The approval rule holds at run time too: a tool that became "changing"
/// after the workflow was saved does not run until a person approves.
#[test]
fn a_changing_tool_never_runs_without_an_approval_in_the_run() {
    let fake = Fake::default();
    let wf = workflow(
        json!({"id": "t", "name": "t", "trigger": {"kind": "manual"}, "start": "create",
        "nodes": [{"id": "create", "kind": "mcp", "server": "tracker", "tool": "create_issue", "arguments": {"title": "x"}, "next": null}]}),
    );
    // Saved while the tool was read-only…
    let mut read_only = catalog();
    read_only.add(
        "tracker",
        "create_issue",
        ToolInfo {
            writes: false,
            schema: json!({"type": "object"}),
        },
    );
    assert!(validate(&wf, &read_only).is_ok());
    // …and run after it was found to change data.
    let execution = run(&wf, &catalog(), "t1", json!({}), &fake, &secrets());
    assert_eq!(execution.status, ExecutionStatus::Failed, "{execution:?}");
    assert!(execution.error.unwrap().contains("согласования"));
    assert!(
        fake.tools.lock().unwrap().is_empty(),
        "the tool was not called"
    );

    // With an approval granted in the run it goes through.
    let guarded = workflow(
        json!({"id": "g", "name": "g", "trigger": {"kind": "manual"}, "start": "ask",
        "nodes": [{"id": "ask", "kind": "approval", "message": "Создать?", "then": "create", "else": null},
                  {"id": "create", "kind": "mcp", "server": "tracker", "tool": "create_issue", "arguments": {"title": "x"}, "next": null}]}),
    );
    let waiting = run(&guarded, &catalog(), "g1", json!({}), &fake, &secrets());
    let done = resume(
        &guarded,
        &catalog(),
        waiting,
        true,
        "Ада",
        &fake,
        &secrets(),
    );
    assert_eq!(done.status, ExecutionStatus::Succeeded, "{done:?}");
    assert_eq!(fake.tools.lock().unwrap().len(), 1);
}
