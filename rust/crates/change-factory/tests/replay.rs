//! S1: replaying old and new routing rules over the ticket history.

use change_factory::{Rules, Taken, Ticket, replay};

fn ticket(id: &str, date: &str, text: &str) -> Ticket {
    Ticket {
        id: id.into(),
        date: date.into(),
        subject: text.into(),
        text: text.into(),
    }
}

fn rules(toml: &str) -> Rules {
    Rules::from_toml(toml).expect("valid rules")
}

const OLD: &str = r#"
[[intent]]
name = "incidents"
owner = "SRE"
any = ["недоступ", "ошибк"]
action = "queue:sre"

[[intent]]
name = "quota"
owner = "Команда квот"
any = ["квот"]
action = "queue:quota-manual"
"#;

fn new_rules() -> String {
    format!(
        r#"
[[intent]]
name = "gpu_quota_auto"
owner = "Команда квот"
any = ["gpu"]
max_quantity = 8
action = "auto-approve"
{OLD}"#
    )
}

fn history() -> Vec<Ticket> {
    vec![
        ticket("t1", "2026-11-02", "Прошу увеличить квоту до 4 GPU"),
        ticket("t2", "2026-11-03", "Нужна квота 16 GPU"),
        ticket("t3", "2026-11-10", "Ошибка: 2 GPU недоступны"),
        ticket("t4", "2026-11-15", "Квота 32 vCPU"),
    ]
}

#[test]
fn shows_before_and_after_for_every_ticket() {
    let report = replay(&rules(OLD), &rules(&new_rules()), &history());
    let routes: Vec<(&str, Option<&str>, Option<&str>)> = report
        .rows
        .iter()
        .map(|row| {
            (
                row.ticket.id.as_str(),
                row.before.as_deref(),
                row.after.as_deref(),
            )
        })
        .collect();
    assert_eq!(
        routes,
        vec![
            ("t1", Some("quota"), Some("gpu_quota_auto")),
            ("t2", Some("quota"), Some("quota")),
            ("t3", Some("incidents"), Some("gpu_quota_auto")),
            ("t4", Some("quota"), Some("quota")),
        ]
    );
}

#[test]
fn counts_changed_tickets_per_week() {
    let report = replay(&rules(OLD), &rules(&new_rules()), &history());
    assert_eq!(report.changed(), 2);
    assert_eq!(report.per_week, 1.0); // 2 changed over 14 days
}

#[test]
fn names_owners_of_intents_that_lose_tickets() {
    let report = replay(&rules(OLD), &rules(&new_rules()), &history());
    assert_eq!(
        report.taken,
        vec![
            Taken {
                intent: "incidents".into(),
                owner: "SRE".into(),
                tickets: vec!["t3".into()]
            },
            Taken {
                intent: "quota".into(),
                owner: "Команда квот".into(),
                tickets: vec!["t1".into()]
            },
        ]
    );
}

#[test]
fn unmatched_tickets_stay_unrouted() {
    let report = replay(
        &rules(OLD),
        &rules(OLD),
        &[ticket("t9", "2026-11-02", "Вопрос по счёту")],
    );
    assert_eq!(report.rows[0].before, None);
    assert_eq!(report.changed(), 0);
    assert_eq!(report.per_week, 0.0);
}

#[test]
fn all_fragments_must_be_present_when_listed() {
    let narrow = format!(
        "[[intent]]\nname = \"gpu_quota_auto\"\nowner = \"Команда квот\"\nall = [\"квот\", \"gpu\"]\nmax_quantity = 8\naction = \"auto-approve\"\n{OLD}"
    );
    let billing = ticket("t5", "2026-11-12", "Счёт за 2 GPU выставлен дважды");
    let report = replay(
        &rules(OLD),
        &rules(&narrow),
        &[history()[0].clone(), billing],
    );
    let after: Vec<Option<&str>> = report.rows.iter().map(|row| row.after.as_deref()).collect();
    assert_eq!(after, vec![Some("gpu_quota_auto"), None]);
}

#[test]
fn an_intent_without_any_condition_is_rejected() {
    let error =
        Rules::from_toml("[[intent]]\nname = \"all\"\nowner = \"x\"\naction = \"auto-approve\"\n")
            .unwrap_err();
    assert!(error.contains("all"), "{error}");
}

#[test]
fn min_quantity_takes_only_large_requests_and_needs_a_number() {
    let capacity = format!(
        "[[intent]]\nname = \"gpu_capacity\"\nowner = \"Capacity\"\nall = [\"квот\", \"gpu\"]\nmin_quantity = 9\naction = \"queue:capacity\"\n{OLD}"
    );
    let tickets = [
        ticket("t1", "2026-11-02", "Нужна квота 16 GPU"),
        ticket("t2", "2026-11-02", "Прошу увеличить квоту до 4 GPU"),
        ticket("t3", "2026-11-02", "Нужна квота на GPU для команды"),
    ];
    let report = replay(&rules(OLD), &rules(&capacity), &tickets);
    let after: Vec<Option<&str>> = report.rows.iter().map(|row| row.after.as_deref()).collect();
    assert_eq!(
        after,
        vec![Some("gpu_capacity"), Some("quota"), Some("quota")]
    );
    let intent = rules(&capacity).intents[0].clone();
    assert_eq!(
        intent.diagnose(&tickets[1]),
        vec!["число 4 меньше min_quantity 9"]
    );
    assert_eq!(
        intent.diagnose(&tickets[2]),
        vec!["в тексте нет числа для min_quantity 9"]
    );
}
