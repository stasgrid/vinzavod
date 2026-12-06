use serde_json::{Value, json};
use std::io::{BufRead, BufReader, Write};
use std::process::{Command, Stdio};

fn run(steps: &[(&str, Value)]) -> (bool, Value) {
    let mut runner = Command::new(env!("CARGO_BIN_EXE_factory-harness"))
        .arg("abcdef123456")
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::null())
        .spawn()
        .unwrap();
    let mut input = runner.stdin.take().unwrap();
    let mut lines = BufReader::new(runner.stdout.take().unwrap()).lines();
    for (step, reply) in steps {
        let request: Value = serde_json::from_str(&lines.next().unwrap().unwrap()).unwrap();
        assert_eq!(request["step"], *step);
        writeln!(input, "{}", reply).unwrap();
    }
    drop(input);
    let report: Value = serde_json::from_str(&lines.next().unwrap().unwrap()).unwrap();
    assert!(lines.next().is_none());
    (
        runner.wait().unwrap().success(),
        report["execution"].clone(),
    )
}

#[test]
fn unavailable_kata_stops_the_workflow_before_release() {
    let (success, report) = run(&[
        ("generate", json!({"result":{"mode":"single"}})),
        ("kata", json!({"error":"Kata validation failed"})),
    ]);
    assert!(!success);
    assert_eq!(report["status"], "failed");
    assert!(
        report["error"]
            .as_str()
            .unwrap()
            .contains("Kata validation failed")
    );
}

#[test]
fn incomplete_evidence_prevents_release() {
    let (success, report) = run(&[
        ("generate", json!({"result":{"mode":"single"}})),
        (
            "kata",
            json!({"result":{"runtime":"kata-clh","ok":true,"health_status":200}}),
        ),
    ]);
    assert!(!success);
    assert!(report["error"].as_str().unwrap().contains("evidence"));
}

#[test]
fn release_uses_one_recorded_kata_check() {
    let (success, report) = run(&[
        ("generate", json!({"result":{"mode":"swarm"}})),
        (
            "kata",
            json!({"result":{"runtime":"kata-clh","ok":true,"sandbox_id":"guest",
                                  "health_status":200,"root_status":200,"sha256":"6".repeat(64)}}),
        ),
        ("release", json!({"result":{"environment":"development"}})),
    ]);
    assert!(success);
    assert_eq!(report["status"], "succeeded");
}
