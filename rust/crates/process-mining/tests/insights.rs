//! P8: deterministic insights and metrics; expected values are hand counts.

use process_mining::{
    Action, BpmnModel, CsvMapping, EventLog, InsightKind, Metric, insights, measure,
};

/// 10 tickets over two weeks. All: Создан (L1) +10 min Направлен (Квоты)
/// +120 min Решён (Квоты). T1, T2 are reassigned to Capacity after routing;
/// T3 is reopened and resolved again.
fn tickets() -> EventLog {
    let mut csv = String::from("case,activity,time,team\n");
    for i in 1..=10 {
        let day = if i <= 5 { 2 } else { 10 };
        let at = |minutes: i64| {
            format!(
                "2026-11-{day:02}T{:02}:{:02}:00Z",
                9 + minutes / 60,
                minutes % 60
            )
        };
        csv += &format!("T{i},Создан,{},L1\n", at(0));
        csv += &format!("T{i},Направлен,{},Квоты\n", at(10));
        if i <= 2 {
            csv += &format!("T{i},Переназначен,{},Capacity\n", at(40));
            csv += &format!("T{i},Решён,{},Capacity\n", at(130));
        } else {
            csv += &format!("T{i},Решён,{},Квоты\n", at(130));
        }
        if i == 3 {
            csv += &format!("T{i},Переоткрыт,{},L1\n", at(200));
            csv += &format!("T{i},Решён,{},Квоты\n", at(260));
        }
    }
    let mapping = CsvMapping {
        case: "case".into(),
        activity: "activity".into(),
        timestamp: "time".into(),
        resource: Some("team".into()),
    };
    EventLog::from_csv(csv.as_bytes(), &mapping).unwrap()
}

const REGULATION: &str = r#"<bpmn:definitions xmlns:bpmn="http://www.omg.org/spec/BPMN/20100524/MODEL" id="d" targetNamespace="x">
  <bpmn:process id="p" name="Регламент">
    <bpmn:laneSet id="ls">
      <bpmn:lane id="l1" name="L1"><bpmn:flowNodeRef>a</bpmn:flowNodeRef></bpmn:lane>
      <bpmn:lane id="l2" name="Квоты"><bpmn:flowNodeRef>b</bpmn:flowNodeRef><bpmn:flowNodeRef>n</bpmn:flowNodeRef><bpmn:flowNodeRef>c</bpmn:flowNodeRef></bpmn:lane>
    </bpmn:laneSet>
    <bpmn:startEvent id="s" /><bpmn:task id="a" name="Создан" /><bpmn:task id="b" name="Направлен" />
    <bpmn:exclusiveGateway id="x" /><bpmn:task id="n" name="Уведомление" /><bpmn:exclusiveGateway id="y" />
    <bpmn:task id="c" name="Решён" /><bpmn:endEvent id="e" />
    <bpmn:sequenceFlow id="1" sourceRef="s" targetRef="a" /><bpmn:sequenceFlow id="2" sourceRef="a" targetRef="b" />
    <bpmn:sequenceFlow id="3" sourceRef="b" targetRef="x" /><bpmn:sequenceFlow id="4" sourceRef="x" targetRef="n" />
    <bpmn:sequenceFlow id="5" sourceRef="x" targetRef="y" /><bpmn:sequenceFlow id="6" sourceRef="n" targetRef="y" />
    <bpmn:sequenceFlow id="7" sourceRef="y" targetRef="c" /><bpmn:sequenceFlow id="8" sourceRef="c" targetRef="e" />
  </bpmn:process>
</bpmn:definitions>"#;

#[test]
fn metrics_are_measured_the_same_way_everywhere() {
    let log = tickets();
    let share = measure(
        &log,
        &Metric::ActivityShare {
            activity: "Переназначен".into(),
        },
    );
    assert_eq!((share.value, share.cases), (0.2, 10));
    let wait = measure(
        &log,
        &Metric::TransitionMedian {
            from: "Создан".into(),
            to: "Направлен".into(),
        },
    );
    assert_eq!(wait.value, 600_000.0); // 10 min in all 10 cases
    let repeat = measure(
        &log,
        &Metric::RepeatShare {
            activity: "Решён".into(),
        },
    );
    assert_eq!(repeat.value, 0.1);
    let handoff = measure(
        &log,
        &Metric::HandoffShare {
            from: "Квоты".into(),
            to: "Capacity".into(),
        },
    );
    assert_eq!(handoff.value, 0.2);
    // cycle: 8 cases of 130 min, T3 260 min, T1/T2 130 min -> median 130 min
    assert_eq!(measure(&log, &Metric::CycleMedian).value, 7_800_000.0);
}

#[test]
fn insights_name_the_problem_the_owner_and_the_baseline() {
    let regulation = BpmnModel::from_xml(REGULATION).unwrap();
    let found = insights(&tickets(), Some(&regulation));
    let of = |kind: InsightKind| {
        found
            .iter()
            .filter(move |i| i.kind == kind)
            .collect::<Vec<_>>()
    };

    let reassigned = of(InsightKind::Reassignment);
    assert_eq!(reassigned.len(), 1);
    let r = reassigned[0];
    assert_eq!(
        (r.owner.as_deref(), r.affected_cases, r.action),
        (Some("Квоты"), 2, Action::AutomationChange)
    );
    assert_eq!(
        r.metric,
        Metric::HandoffShare {
            from: "Квоты".into(),
            to: "Capacity".into()
        }
    );
    assert_eq!(r.baseline, 0.2);
    assert_eq!(r.example_cases, vec!["T1", "T2"]);

    let rework = of(InsightKind::Rework);
    assert_eq!(rework.len(), 1);
    assert_eq!(
        (rework[0].metric.clone(), rework[0].baseline),
        (
            Metric::RepeatShare {
                activity: "Решён".into()
            },
            0.1
        )
    );

    let gaps = of(InsightKind::DataGap);
    assert_eq!(gaps.len(), 1);
    assert!(gaps[0].title.contains("Уведомление"), "{}", gaps[0].title);
    assert_eq!(
        (gaps[0].owner.as_deref(), gaps[0].action),
        (Some("Квоты"), Action::DataCollection)
    );

    let deviations = of(InsightKind::Deviation);
    let extra: Vec<(&str, usize)> = deviations
        .iter()
        .map(|d| (d.title.as_str(), d.affected_cases))
        .collect();
    assert_eq!(deviations.len(), 2, "{extra:?}");
    assert!(deviations.iter().all(|d| d.action == Action::ProcessChange));

    let bottleneck = of(InsightKind::Bottleneck);
    assert_eq!(bottleneck.len(), 1);
    assert_eq!(
        bottleneck[0].metric,
        Metric::TransitionMedian {
            from: "Направлен".into(),
            to: "Решён".into()
        }
    );
    assert_eq!(bottleneck[0].baseline, 7_200_000.0); // 120 min in the 8 cases with that transition

    // ordered by estimated hours lost per week, each estimate non-negative
    assert!(
        found
            .windows(2)
            .all(|w| w[0].weekly_hours_lost >= w[1].weekly_hours_lost)
    );
    assert!(
        found
            .iter()
            .all(|i| i.weekly_hours_lost >= 0.0 && !i.id.is_empty())
    );
    // ids are stable across runs (tasks refer to them)
    let again = insights(&tickets(), Some(&regulation));
    assert_eq!(
        found.iter().map(|i| &i.id).collect::<Vec<_>>(),
        again.iter().map(|i| &i.id).collect::<Vec<_>>()
    );
}

#[test]
fn without_a_regulation_only_log_based_insights_appear() {
    let found = insights(&tickets(), None);
    assert!(found.iter().all(|i| !matches!(
        i.kind,
        InsightKind::Deviation | InsightKind::DataGap | InsightKind::Reassignment
    )));
    assert!(found.iter().any(|i| i.kind == InsightKind::Rework));
}

/// Leaving an activity that usually ends the case is a return (a reopening),
/// not a wait to speed up: such transitions are never bottlenecks.
#[test]
fn returns_after_the_usual_end_are_not_bottlenecks() {
    let mut csv = String::from("case,activity,time,team\n");
    for i in 1..=10 {
        csv += &format!(
            "R{i},Создан,2026-11-02T09:00:00Z,L1\nR{i},Решён,2026-11-02T09:40:00Z,Квоты\n"
        );
        if i <= 4 {
            // reopened a day later, resolved again
            csv += &format!(
                "R{i},Переоткрыт,2026-11-03T09:40:00Z,L1\nR{i},Решён,2026-11-03T10:00:00Z,Квоты\n"
            );
        }
    }
    let mapping = CsvMapping {
        case: "case".into(),
        activity: "activity".into(),
        timestamp: "time".into(),
        resource: Some("team".into()),
    };
    let log = EventLog::from_csv(csv.as_bytes(), &mapping).unwrap();
    let bottlenecks: Vec<Metric> = insights(&log, None)
        .into_iter()
        .filter(|i| i.kind == InsightKind::Bottleneck)
        .map(|i| i.metric)
        .collect();
    // Решён ends 10 of its 14 occurrences, so Решён > Переоткрыт (24 h) is a return;
    // the real wait is Создан > Решён (40 min, 10 cases).
    assert_eq!(
        bottlenecks,
        vec![Metric::TransitionMedian {
            from: "Создан".into(),
            to: "Решён".into()
        }]
    );
}

/// 20 tickets, one a day from 2026-11-02: Создан (L1) → Направлен (Квоты)
/// → Решён (Квоты), 130 min. W1–W3 bounce: Квоты send them back to L1 for
/// clarification and get them again. In W4, W5 L1 routes the ticket itself
/// although the regulation gives «Направлен» to Квоты. W18–W20 stop at «Направлен» on their
/// first days and never move while the log goes on for two more weeks.
fn mismatches() -> EventLog {
    let mut csv = String::from("case,activity,time,team\n");
    for i in 1..=20 {
        let day = if i >= 18 { 2 + (i - 18) } else { 1 + i };
        let at = |m: i64| format!("2026-11-{day:02}T{:02}:{:02}:00Z", 9 + m / 60, m % 60);
        let router = if i == 4 || i == 5 { "L1" } else { "Квоты" };
        csv += &format!(
            "W{i},Создан,{},L1\nW{i},Направлен,{},{router}\n",
            at(0),
            at(10)
        );
        if i >= 18 {
            continue;
        }
        if i <= 3 {
            csv += &format!(
                "W{i},Уточнение,{},L1\nW{i},Направлен,{},Квоты\n",
                at(30),
                at(60)
            );
        }
        csv += &format!("W{i},Решён,{},Квоты\n", at(130));
    }
    let mapping = CsvMapping {
        case: "case".into(),
        activity: "activity".into(),
        timestamp: "time".into(),
        resource: Some("team".into()),
    };
    EventLog::from_csv(csv.as_bytes(), &mapping).unwrap()
}

#[test]
fn ping_pong_wrong_performers_and_stuck_cases_are_found() {
    let log = mismatches();
    let regulation = BpmnModel::from_xml(REGULATION).unwrap();
    let found = insights(&log, Some(&regulation));
    let get = |kind: InsightKind| {
        found
            .iter()
            .find(|i| i.kind == kind)
            .unwrap_or_else(|| panic!("{kind:?} in {found:#?}"))
    };

    let bounce = get(InsightKind::PingPong);
    assert_eq!(bounce.id, "ping-pong:L1<>Квоты");
    assert_eq!(bounce.affected_cases, 3);
    assert_eq!(bounce.example_cases, ["W1", "W2", "W3"]);
    assert_eq!(
        bounce.metric,
        Metric::PingPongShare {
            a: "L1".into(),
            b: "Квоты".into()
        }
    );
    assert!((bounce.baseline - 0.15).abs() < 1e-9);
    assert_eq!(bounce.action, Action::ProcessChange);

    let performer = get(InsightKind::PerformerMismatch);
    assert_eq!(performer.id, "performer:Направлен>L1");
    assert_eq!(performer.affected_cases, 2);
    assert_eq!(
        performer.owner.as_deref(),
        Some("Квоты"),
        "the lane owner of the step"
    );
    assert_eq!(
        performer.metric,
        Metric::PerformerShare {
            activity: "Направлен".into(),
            team: "L1".into()
        }
    );
    assert!((measure(&log, &performer.metric).value - 0.1).abs() < 1e-9);

    let stuck = get(InsightKind::Stuck);
    assert_eq!(stuck.id, "stuck:Направлен");
    assert_eq!(stuck.affected_cases, 3);
    assert_eq!(stuck.example_cases, ["W18", "W19", "W20"]);
    assert_eq!(
        stuck.metric,
        Metric::EndShare {
            activity: "Направлен".into()
        }
    );
    assert!((stuck.baseline - 0.15).abs() < 1e-9);
    assert!(stuck.weekly_hours_lost > 0.0);

    // Without a regulation there are no lanes to compare performers with.
    let plain = insights(&log, None);
    assert!(plain.iter().any(|i| i.kind == InsightKind::PingPong));
    assert!(plain.iter().any(|i| i.kind == InsightKind::Stuck));
    assert!(
        !plain
            .iter()
            .any(|i| i.kind == InsightKind::PerformerMismatch)
    );
    // The ten tickets of the other test have none of these.
    let calm = insights(&tickets(), Some(&regulation));
    assert!(
        !calm.iter().any(|i| matches!(
            i.kind,
            InsightKind::PingPong | InsightKind::Stuck | InsightKind::PerformerMismatch
        )),
        "{calm:#?}"
    );
}

/// When a step is "done by another team" in most of its occurrences, it is
/// one systematic mismatch between the regulation and the log (an outdated
/// regulation, or a team column that names the receiver), not many small ones.
#[test]
fn a_systematic_performer_mismatch_is_one_finding() {
    // The regulation gives «Направлен» to L1; every ticket records Квоты.
    let regulation = BpmnModel::from_xml(&REGULATION.replace(
        r#"<bpmn:flowNodeRef>a</bpmn:flowNodeRef></bpmn:lane>"#,
        r#"<bpmn:flowNodeRef>a</bpmn:flowNodeRef><bpmn:flowNodeRef>b</bpmn:flowNodeRef></bpmn:lane>"#,
    ).replace(r#"<bpmn:flowNodeRef>b</bpmn:flowNodeRef><bpmn:flowNodeRef>n</bpmn:flowNodeRef>"#, r#"<bpmn:flowNodeRef>n</bpmn:flowNodeRef>"#))
    .unwrap();
    assert_eq!(
        regulation.lanes.get("Направлен").map(String::as_str),
        Some("L1")
    );
    let found = insights(&tickets(), Some(&regulation));
    let performers: Vec<_> = found
        .iter()
        .filter(|i| i.kind == InsightKind::PerformerMismatch)
        .collect();
    assert_eq!(performers.len(), 1, "{performers:#?}");
    let one = performers[0];
    assert_eq!(one.id, "performer:Направлен>*");
    assert_eq!(one.affected_cases, 10);
    assert_eq!(
        one.metric,
        Metric::OffLaneShare {
            activity: "Направлен".into(),
            lane: "L1".into()
        }
    );
    assert!((measure(&tickets(), &one.metric).value - 1.0).abs() < 1e-9);
    assert!(one.title.contains("регламент"), "{}", one.title);
}
