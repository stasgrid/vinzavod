//! Event logs: cases of time-ordered events. Importers fill this structure;
//! every algorithm in the crate reads only this.

use std::collections::{BTreeMap, HashMap};
use std::io::Read;

use serde::{Deserialize, Serialize};

#[derive(Clone, Debug, Default, PartialEq, Serialize, Deserialize)]
pub struct EventLog {
    /// In order of each case's first appearance in the source.
    pub cases: Vec<Case>,
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct Case {
    pub id: String,
    /// Ordered by time; events with equal time keep their source order.
    pub events: Vec<Event>,
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct Event {
    pub activity: String,
    /// Milliseconds since the Unix epoch, UTC.
    pub timestamp: i64,
    /// Who performed it: a team or a person.
    pub resource: Option<String>,
    /// Every other column of the source, by name.
    pub attributes: BTreeMap<String, String>,
}

/// Which CSV columns hold the case id, activity, time and (optionally) resource.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct CsvMapping {
    pub case: String,
    pub activity: String,
    pub timestamp: String,
    pub resource: Option<String>,
}

impl EventLog {
    /// Reads a CSV with a header row. Times are RFC 3339, or
    /// `YYYY-MM-DD HH:MM:SS[.fff]` / `YYYY-MM-DDTHH:MM:SS[.fff]` taken as UTC.
    pub fn from_csv(source: impl Read, mapping: &CsvMapping) -> Result<Self, String> {
        let mut reader = csv::ReaderBuilder::new()
            .flexible(false)
            .from_reader(source);
        let headers = reader.headers().map_err(|e| format!("CSV: {e}"))?.clone();
        let column = |name: &str| {
            headers
                .iter()
                .position(|h| h.trim() == name)
                .ok_or_else(|| format!("CSV: нет колонки {name:?}"))
        };
        let (case_at, activity_at, time_at) = (
            column(&mapping.case)?,
            column(&mapping.activity)?,
            column(&mapping.timestamp)?,
        );
        let resource_at = mapping.resource.as_deref().map(column).transpose()?;
        let mut log = EventLog::default();
        let mut index: HashMap<String, usize> = HashMap::new();
        for record in reader.records() {
            let record = record.map_err(|e| format!("CSV: {e}"))?;
            let line = record.position().map_or(0, |p| p.line());
            let field = |at: usize| record.get(at).unwrap_or("").trim();
            let case_id = field(case_at);
            if case_id.is_empty() {
                return Err(format!("строка {line}: пустой идентификатор кейса"));
            }
            let raw_time = field(time_at);
            let timestamp = parse_time(raw_time)
                .ok_or_else(|| format!("строка {line}: не удалось разобрать время {raw_time:?}"))?;
            let attributes = headers
                .iter()
                .enumerate()
                .filter(|(at, _)| {
                    ![Some(case_at), Some(activity_at), Some(time_at), resource_at]
                        .contains(&Some(*at))
                })
                .map(|(at, name)| (name.trim().to_owned(), field(at).to_owned()))
                .collect();
            let event = Event {
                activity: field(activity_at).to_owned(),
                timestamp,
                resource: resource_at
                    .map(field)
                    .filter(|r| !r.is_empty())
                    .map(str::to_owned),
                attributes,
            };
            let at = *index.entry(case_id.to_owned()).or_insert_with(|| {
                log.cases.push(Case {
                    id: case_id.to_owned(),
                    events: Vec::new(),
                });
                log.cases.len() - 1
            });
            log.cases[at].events.push(event);
        }
        for case in &mut log.cases {
            case.events.sort_by_key(|e| e.timestamp); // stable: ties keep source order
        }
        Ok(log)
    }
}

/// Milliseconds since the epoch for RFC 3339 / ISO 8601 with an offset, or a
/// date-time without offset (`T` or space separated) taken as UTC.
pub fn parse_time(text: &str) -> Option<i64> {
    if let Ok(instant) = text.parse::<jiff::Timestamp>() {
        return Some(instant.as_millisecond());
    }
    let civil = text.parse::<jiff::civil::DateTime>().ok()?;
    Some(
        civil
            .to_zoned(jiff::tz::TimeZone::UTC)
            .ok()?
            .timestamp()
            .as_millisecond(),
    )
}
