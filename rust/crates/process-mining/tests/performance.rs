//! P5: performance and handoffs; expected values are hand counts.

use process_mining::{CsvMapping, EventLog, Handoff, handoffs, performance};

fn tickets() -> EventLog {
    let csv = "case,activity,time,team\n\
               T1,Создан,2026-11-02T10:00:00Z,L1\n\
               T1,Направлен,2026-11-02T10:10:00Z,Квоты\n\
               T1,Переназначен,2026-11-02T10:40:00Z,SRE\n\
               T1,Направлен,2026-11-02T11:00:00Z,Квоты\n\
               T1,Решён,2026-11-02T11:30:00Z,Квоты\n\
               T2,Создан,2026-11-02T10:00:00Z,L1\n\
               T2,Направлен,2026-11-02T10:05:00Z,Биллинг\n\
               T2,Решён,2026-11-02T10:25:00Z,Биллинг\n";
    let mapping = CsvMapping {
        case: "case".into(),
        activity: "activity".into(),
        timestamp: "time".into(),
        resource: Some("team".into()),
    };
    EventLog::from_csv(csv.as_bytes(), &mapping).unwrap()
}

#[test]
fn handoffs_between_teams_with_their_cases() {
    let list = handoffs(&tickets());
    let found: Vec<(&str, &str, usize, Vec<&str>)> = list
        .iter()
        .map(
            |Handoff {
                 from,
                 to,
                 count,
                 cases,
             }| {
                (
                    from.as_str(),
                    to.as_str(),
                    *count,
                    cases.iter().map(String::as_str).collect(),
                )
            },
        )
        .collect();
    // T1: L1>Квоты, Квоты>SRE, SRE>Квоты (Квоты>Квоты is no handoff); T2: L1>Биллинг
    assert_eq!(
        found,
        vec![
            ("L1", "Биллинг", 1, vec!["T2"]),
            ("L1", "Квоты", 1, vec!["T1"]),
            ("SRE", "Квоты", 1, vec!["T1"]),
            ("Квоты", "SRE", 1, vec!["T1"]),
        ]
    );
}

#[test]
fn cycle_time_and_rework() {
    let report = performance(&tickets());
    assert_eq!(report.cases, 2);
    // T1 90 min, T2 25 min
    assert_eq!(
        (
            report.cycle.mean_ms,
            report.cycle.median_ms,
            report.cycle.p90_ms
        ),
        (3_450_000, 3_450_000, 5_400_000)
    );
    assert_eq!(report.cases_with_rework, 1);
    assert_eq!(report.rework.get("Направлен"), Some(&1));
    assert_eq!(report.rework.len(), 1);
}
