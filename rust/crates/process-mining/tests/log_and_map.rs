//! P1 (CSV import) and P2 (variants, directly-follows graph). Expected values
//! come from van der Aalst, "Process Mining: Data Science in Action", log L1,
//! and from hand counts written next to each assertion.

use process_mining::{CsvMapping, EventLog, Variant, dfg, variants};

/// L1 = [<a,b,c,d>^3, <a,c,b,d>^2, <a,e,d>], one minute between events.
fn l1() -> EventLog {
    let mut csv = String::from("case,activity,time,team\n");
    let traces: [(&str, usize); 3] = [("abcd", 3), ("acbd", 2), ("aed", 1)];
    let mut case = 0;
    for (trace, count) in traces {
        for _ in 0..count {
            case += 1;
            for (i, activity) in trace.chars().enumerate() {
                csv += &format!("c{case},{activity},2026-11-02T10:{i:02}:00Z,t\n");
            }
        }
    }
    EventLog::from_csv(csv.as_bytes(), &mapping()).unwrap()
}

fn mapping() -> CsvMapping {
    CsvMapping {
        case: "case".into(),
        activity: "activity".into(),
        timestamp: "time".into(),
        resource: Some("team".into()),
    }
}

#[test]
fn csv_import_groups_events_by_case_in_time_order() {
    let csv = "case,activity,time,team,channel\n\
               T1,Создан,2026-11-02T10:05:00Z,L1,email\n\
               T2,Создан,2026-11-02 09:00:00,L1,portal\n\
               T1,Направлен,2026-11-02T10:01:00+03:00,Квоты,email\n\
               T1,\"Решён, закрыт\",2026-11-02T10:30:00Z,Квоты,email\n";
    let log = EventLog::from_csv(csv.as_bytes(), &mapping()).unwrap();
    let cases: Vec<(&str, Vec<&str>)> = log
        .cases
        .iter()
        .map(|c| {
            (
                c.id.as_str(),
                c.events.iter().map(|e| e.activity.as_str()).collect(),
            )
        })
        .collect();
    // 10:01+03:00 is 07:01Z, so "Направлен" comes before "Создан" in T1.
    assert_eq!(
        cases,
        vec![
            ("T1", vec!["Направлен", "Создан", "Решён, закрыт"]),
            ("T2", vec!["Создан"])
        ]
    );
    let first = &log.cases[0].events[0];
    assert_eq!(first.resource.as_deref(), Some("Квоты"));
    assert_eq!(
        first.attributes.get("channel").map(String::as_str),
        Some("email")
    );
    assert_eq!(log.cases[1].events[0].timestamp, 1_793_610_000_000); // 2026-11-02T09:00:00Z in ms
}

#[test]
fn csv_import_reports_the_problem_and_the_line() {
    let missing = EventLog::from_csv(
        "case,time\nT1,2026-11-02T10:00:00Z\n".as_bytes(),
        &mapping(),
    )
    .unwrap_err();
    assert!(missing.contains("activity"), "{missing}");
    let bad_time = EventLog::from_csv(
        "case,activity,time,team\nT1,a,вчера,L1\n".as_bytes(),
        &mapping(),
    )
    .unwrap_err();
    assert!(
        bad_time.contains("строка 2") && bad_time.contains("вчера"),
        "{bad_time}"
    );
}

#[test]
fn variants_of_l1_by_frequency() {
    let found: Vec<(String, usize)> = variants(&l1())
        .into_iter()
        .map(|Variant { activities, cases }| (activities.join(""), cases.len()))
        .collect();
    assert_eq!(
        found,
        vec![("abcd".into(), 3), ("acbd".into(), 2), ("aed".into(), 1)]
    );
}

#[test]
fn directly_follows_graph_of_l1() {
    let graph = dfg(&l1());
    let mut edges: Vec<(&str, &str, usize)> = graph
        .edges
        .iter()
        .map(|e| (e.from.as_str(), e.to.as_str(), e.frequency))
        .collect();
    edges.sort();
    // abcd x3: a>b b>c c>d; acbd x2: a>c c>b b>d; aed x1: a>e e>d
    assert_eq!(
        edges,
        vec![
            ("a", "b", 3),
            ("a", "c", 2),
            ("a", "e", 1),
            ("b", "c", 3),
            ("b", "d", 2),
            ("c", "b", 2),
            ("c", "d", 3),
            ("e", "d", 1)
        ]
    );
    assert_eq!(graph.start.get("a"), Some(&6));
    assert_eq!(graph.end.get("d"), Some(&6));
    let counts: Vec<(&str, usize)> = graph
        .activities
        .iter()
        .map(|(a, n)| (a.as_str(), *n))
        .collect();
    assert_eq!(
        counts,
        vec![("a", 6), ("b", 5), ("c", 5), ("d", 6), ("e", 1)]
    );
}

#[test]
fn edge_durations_mean_median_and_p90() {
    // case 1: a, then b after 10 min, then c after 20 min; case 2: a, then b after 20 min
    let csv = "case,activity,time,team\n\
               1,a,2026-11-02T10:00:00Z,t\n1,b,2026-11-02T10:10:00Z,t\n1,c,2026-11-02T10:30:00Z,t\n\
               2,a,2026-11-02T10:00:00Z,t\n2,b,2026-11-02T10:20:00Z,t\n";
    let graph = dfg(&EventLog::from_csv(csv.as_bytes(), &mapping()).unwrap());
    let ab = graph
        .edges
        .iter()
        .find(|e| e.from == "a" && e.to == "b")
        .unwrap();
    assert_eq!(
        (ab.mean_ms, ab.median_ms, ab.p90_ms),
        (900_000, 900_000, 1_200_000)
    ); // [10, 20] min, nearest rank
    let bc = graph
        .edges
        .iter()
        .find(|e| e.from == "b" && e.to == "c")
        .unwrap();
    assert_eq!(
        (bc.mean_ms, bc.median_ms, bc.p90_ms),
        (1_200_000, 1_200_000, 1_200_000)
    );
}
