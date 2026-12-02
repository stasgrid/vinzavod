//! Replays two versions of the routing rules over the ticket history: the
//! "было / стало" view, the weekly volume of affected tickets and the intents
//! (with owners) that would lose tickets.

use std::collections::BTreeMap;

use serde::Serialize;

use crate::rules::{Rules, Ticket};

#[derive(Clone, Debug, PartialEq, Serialize)]
pub struct ReplayReport {
    pub rows: Vec<ReplayRow>,
    /// Changed tickets per week over the history's date span.
    pub per_week: f64,
    /// Intents that handled a ticket before and no longer do, by intent name.
    pub taken: Vec<Taken>,
}

#[derive(Clone, Debug, PartialEq, Serialize)]
pub struct ReplayRow {
    pub ticket: Ticket,
    pub before: Option<String>,
    pub after: Option<String>,
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize)]
pub struct Taken {
    pub intent: String,
    pub owner: String,
    pub tickets: Vec<String>,
}

impl ReplayRow {
    pub fn changed(&self) -> bool {
        self.before != self.after
    }
}

impl ReplayReport {
    pub fn changed(&self) -> usize {
        self.rows.iter().filter(|row| row.changed()).count()
    }
}

pub fn replay(old: &Rules, new: &Rules, tickets: &[Ticket]) -> ReplayReport {
    let name = |intent: Option<&crate::rules::Intent>| intent.map(|i| i.name.clone());
    let rows: Vec<ReplayRow> = tickets
        .iter()
        .map(|ticket| ReplayRow {
            ticket: ticket.clone(),
            before: name(old.route(ticket)),
            after: name(new.route(ticket)),
        })
        .collect();

    let mut taken: BTreeMap<String, Vec<String>> = BTreeMap::new();
    for row in rows.iter().filter(|row| row.changed()) {
        if let Some(before) = &row.before {
            taken
                .entry(before.clone())
                .or_default()
                .push(row.ticket.id.clone());
        }
    }
    let taken = taken
        .into_iter()
        .map(|(intent, tickets)| Taken {
            owner: old
                .intent(&intent)
                .map(|i| i.owner.clone())
                .unwrap_or_default(),
            intent,
            tickets,
        })
        .collect();

    let changed = rows.iter().filter(|row| row.changed()).count();
    ReplayReport {
        per_week: changed as f64 / weeks_spanned(tickets),
        rows,
        taken,
    }
}

/// Whole days between the first and last ticket, inclusive, in weeks (at least one).
fn weeks_spanned(tickets: &[Ticket]) -> f64 {
    let days: Vec<i64> = tickets.iter().filter_map(|t| day_number(&t.date)).collect();
    match (days.iter().min(), days.iter().max()) {
        (Some(first), Some(last)) => ((last - first + 1) as f64 / 7.0).max(1.0),
        _ => 1.0,
    }
}

/// Days since 1970-01-01 for a YYYY-MM-DD date (proleptic Gregorian).
fn day_number(date: &str) -> Option<i64> {
    let mut parts = date.splitn(3, '-').map(|p| p.parse::<i64>().ok());
    let (y, m, d) = (parts.next()??, parts.next()??, parts.next()??);
    if !(1..=12).contains(&m) || !(1..=31).contains(&d) {
        return None;
    }
    let y = if m <= 2 { y - 1 } else { y };
    let era = y.div_euclid(400);
    let year_of_era = y - era * 400;
    let day_of_year = (153 * ((m + 9) % 12) + 2) / 5 + d - 1;
    let day_of_era = year_of_era * 365 + year_of_era / 4 - year_of_era / 100 + day_of_year;
    Some(era * 146_097 + day_of_era - 719_468)
}
