//! P7: BPMN 2.0 exchange with Stormbpmn and other modelers. The reference
//! model is written by hand (tests/bpmn/ticket.bpmn); round trips are
//! checked by behaviour, not by XML text.

mod support;

use process_mining::{BpmnModel, align, alignment_fitness, inductive_miner, token_replay};
use support::log;

const TICKET: &str = include_str!("bpmn/ticket.bpmn");

fn ticket_log(traces: &[(&[&str], usize)]) -> process_mining::EventLog {
    let mut cases = Vec::new();
    for (trace, count) in traces {
        for _ in 0..*count {
            let events = trace
                .iter()
                .enumerate()
                .map(|(i, a)| process_mining::Event {
                    activity: a.to_string(),
                    timestamp: i as i64,
                    resource: None,
                    attributes: Default::default(),
                })
                .collect();
            cases.push(process_mining::Case {
                id: format!("t{}", cases.len()),
                events,
            });
        }
    }
    process_mining::EventLog { cases }
}

#[test]
fn a_regulated_process_is_imported_with_lanes_and_normalized_names() {
    let model = BpmnModel::from_xml(TICKET).unwrap();
    assert_eq!(model.process_name.as_deref(), Some("Поддержка"));
    let lane = |activity: &str| model.lanes.get(activity).map(String::as_str);
    assert_eq!(lane("Создан"), Some("L1"));
    assert_eq!(
        lane("Направлен в квоты"),
        Some("Квоты"),
        "double space normalized"
    );
    assert_eq!(lane("Уведомление"), Some("Биллинг"));
    let mut labels: Vec<&str> = model
        .net
        .transitions
        .iter()
        .filter_map(|t| t.label.as_deref())
        .collect();
    labels.sort();
    assert_eq!(
        labels,
        [
            "Направлен в биллинг",
            "Направлен в квоты",
            "Проверка лимитов",
            "Решён",
            "Создан",
            "Уведомление"
        ]
    );
}

#[test]
fn reality_is_checked_against_the_regulation() {
    let net = BpmnModel::from_xml(TICKET).unwrap().net;
    let fitting = ticket_log(&[
        (
            &[
                "Создан",
                "Направлен в квоты",
                "Проверка лимитов",
                "Уведомление",
                "Решён",
            ],
            3,
        ),
        (
            &[
                "Создан",
                "Направлен в биллинг",
                "Уведомление",
                "Проверка лимитов",
                "Решён",
            ],
            2,
        ),
    ]);
    assert_eq!(token_replay(&net, &fitting).fitness, 1.0);
    assert_eq!(alignment_fitness(&net, &fitting).unwrap().log_fitness, 1.0);
    // skipping the notification costs one model move; routing to both teams one log move
    assert_eq!(
        align(
            &net,
            &["Создан", "Направлен в квоты", "Проверка лимитов", "Решён"]
        )
        .unwrap()
        .cost,
        1
    );
    assert_eq!(
        align(
            &net,
            &[
                "Создан",
                "Направлен в квоты",
                "Направлен в биллинг",
                "Проверка лимитов",
                "Уведомление",
                "Решён"
            ]
        )
        .unwrap()
        .cost,
        1
    );
}

#[test]
fn unsupported_elements_are_named() {
    let inclusive = TICKET.replace(
        r#"<bpmn:exclusiveGateway id="Route" name="Тема?" />"#,
        r#"<bpmn:inclusiveGateway id="Route" name="Тема?" />"#,
    );
    let error = BpmnModel::from_xml(&inclusive).unwrap_err();
    assert!(
        error.contains("inclusiveGateway") && error.contains("Route"),
        "{error}"
    );
    let boundary = TICKET.replace(
        "<bpmn:endEvent id=\"End\" />",
        "<bpmn:endEvent id=\"End\" /><bpmn:boundaryEvent id=\"Timer\" attachedToRef=\"Notify\" />",
    );
    let error = BpmnModel::from_xml(&boundary).unwrap_err();
    assert!(
        error.contains("boundaryEvent") && error.contains("Timer"),
        "{error}"
    );
    assert!(
        BpmnModel::from_xml("<not-bpmn/>")
            .unwrap_err()
            .contains("process")
    );
}

#[test]
fn embedded_subprocesses_are_flattened() {
    let nested = TICKET.replace(
        r#"<bpmn:serviceTask id="CheckLimits" name="Проверка лимитов" />"#,
        r#"<bpmn:subProcess id="CheckLimits" name="Проверка">
             <bpmn:startEvent id="SubStart" />
             <bpmn:task id="Limits" name="Проверка лимитов" />
             <bpmn:task id="Debt" name="Проверка задолженности" />
             <bpmn:endEvent id="SubEnd" />
             <bpmn:sequenceFlow id="s1" sourceRef="SubStart" targetRef="Limits" />
             <bpmn:sequenceFlow id="s2" sourceRef="Limits" targetRef="Debt" />
             <bpmn:sequenceFlow id="s3" sourceRef="Debt" targetRef="SubEnd" />
           </bpmn:subProcess>"#,
    );
    let net = BpmnModel::from_xml(&nested).unwrap().net;
    let trace = [
        "Создан",
        "Направлен в квоты",
        "Проверка лимитов",
        "Уведомление",
        "Проверка задолженности",
        "Решён",
    ];
    assert_eq!(
        align(&net, &trace).unwrap().cost,
        0,
        "the subprocess runs in parallel with the notification"
    );
}

#[test]
fn discovered_models_round_trip_through_bpmn() {
    for traces in [
        vec![("abcd", 3), ("acbd", 2), ("aed", 1)],
        vec![("abd", 1), ("abcbd", 1), ("abcbcbd", 1)],
        vec![("ab", 2), ("a", 1)],
        vec![("abcd", 1), ("dab", 1), ("adc", 1), ("bcd", 1)],
    ] {
        let source = log(&traces);
        let tree = inductive_miner(&source, 0.0);
        let direct = tree.to_petri_net(); // behaviour reference
        let xml = BpmnModel::export(&tree, &Default::default());
        let imported = BpmnModel::from_xml(&xml)
            .unwrap_or_else(|e| panic!("{traces:?}: {e}\n{xml}"))
            .net;
        assert_eq!(
            alignment_fitness(&imported, &source).unwrap().log_fitness,
            1.0,
            "{traces:?}"
        );
        for probe in [
            &["a"][..],
            &["a", "d"],
            &["d", "a"],
            &["a", "b", "b", "d"],
            &["c"],
        ] {
            assert_eq!(
                align(&direct, probe).unwrap().cost,
                align(&imported, probe).unwrap().cost,
                "{traces:?} {probe:?}"
            );
        }
    }
}

#[test]
fn exported_xml_opens_in_modelers() {
    let tree = inductive_miner(&log(&[("abcd", 3), ("acbd", 2), ("aed", 1)]), 0.0);
    let mut documentation = std::collections::BTreeMap::new();
    documentation.insert("b".to_owned(), "Событий: 5, медиана 2 мин".to_owned());
    let xml = BpmnModel::export(&tree, &documentation);
    assert!(xml.starts_with("<?xml version=\"1.0\" encoding=\"UTF-8\"?>"));
    assert!(xml.contains("xmlns:bpmn=\"http://www.omg.org/spec/BPMN/20100524/MODEL\""));
    assert!(xml.contains("<bpmn:documentation>Событий: 5, медиана 2 мин</bpmn:documentation>"));
    // every flow node has a shape and every sequence flow an edge (BPMNDI)
    let count = |needle: &str| xml.matches(needle).count();
    let nodes = count("<bpmn:task ")
        + count("<bpmn:startEvent ")
        + count("<bpmn:endEvent ")
        + count("<bpmn:exclusiveGateway ")
        + count("<bpmn:parallelGateway ");
    assert_eq!(count("<bpmndi:BPMNShape "), nodes);
    assert_eq!(count("<bpmndi:BPMNEdge "), count("<bpmn:sequenceFlow "));
    assert_eq!(count("<bpmn:task "), 5, "a b c d e");
}
