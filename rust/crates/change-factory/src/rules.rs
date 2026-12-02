//! The target automation: a deterministic support-ticket router. `route` is
//! its dry-run mode: it decides without touching any ticket system.

use serde::{Deserialize, Serialize};

#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct Ticket {
    pub id: String,
    /// YYYY-MM-DD
    pub date: String,
    pub subject: String,
    pub text: String,
}

/// Routing rules as stored in the automation's repository (`rules.toml`).
/// Intents are tried in order; the first match wins.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct Rules {
    #[serde(rename = "intent", default)]
    pub intents: Vec<Intent>,
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct Intent {
    pub name: String,
    /// The team or person to talk to about this intent.
    pub owner: String,
    /// Matches when the ticket contains any of these fragments (case-insensitive)...
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub any: Vec<String>,
    /// ...and all of these. An intent needs `any` or `all`.
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub all: Vec<String>,
    /// ...and none of these.
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub none: Vec<String>,
    /// ...and the first number in the ticket, if any, is at most this.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub max_quantity: Option<u64>,
    /// ...and the first number in the ticket is at least this; a ticket
    /// without a number does not match.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub min_quantity: Option<u64>,
    /// How matching tickets are handled, e.g. `queue:sre` or `auto-approve`.
    pub action: String,
}

impl Rules {
    pub fn from_toml(text: &str) -> Result<Self, String> {
        let rules: Self = toml::from_str(text).map_err(|e| format!("rules.toml: {e}"))?;
        match rules
            .intents
            .iter()
            .find(|i| i.any.is_empty() && i.all.is_empty())
        {
            Some(intent) => Err(format!(
                "rules.toml: intent {:?} needs `any` or `all` fragments",
                intent.name
            )),
            None => Ok(rules),
        }
    }

    pub fn to_toml(&self) -> String {
        toml::to_string_pretty(self).expect("rules serialize")
    }

    pub fn intent(&self, name: &str) -> Option<&Intent> {
        self.intents.iter().find(|intent| intent.name == name)
    }

    /// The intent that would handle the ticket, `None` when nothing matches.
    pub fn route(&self, ticket: &Ticket) -> Option<&Intent> {
        let text = searchable(ticket);
        self.intents.iter().find(|intent| intent.matches(&text))
    }
}

impl Intent {
    /// Why this intent does not match the ticket, one reason per failed
    /// condition; empty when it matches.
    pub fn diagnose(&self, ticket: &Ticket) -> Vec<String> {
        let text = searchable(ticket);
        let has = |fragment: &&String| text.contains(&fragment.to_lowercase());
        let mut reasons = Vec::new();
        if !self.any.is_empty() && !self.any.iter().any(|f| has(&f)) {
            reasons.push(format!(
                "нет ни одного фрагмента из any: {}",
                self.any.join(", ")
            ));
        }
        let missing: Vec<&str> = self
            .all
            .iter()
            .filter(|f| !has(f))
            .map(String::as_str)
            .collect();
        if !missing.is_empty() {
            reasons.push(format!(
                "нет обязательных фрагментов из all: {}",
                missing.join(", ")
            ));
        }
        let excluded: Vec<&str> = self.none.iter().filter(has).map(String::as_str).collect();
        if !excluded.is_empty() {
            reasons.push(format!(
                "сработало исключение из none: {}",
                excluded.join(", ")
            ));
        }
        if let (Some(max), Some(n)) = (self.max_quantity, first_number(&text))
            && n > max
        {
            reasons.push(format!("число {n} больше max_quantity {max}"));
        }
        if let Some(min) = self.min_quantity {
            match first_number(&text) {
                Some(n) if n < min => reasons.push(format!("число {n} меньше min_quantity {min}")),
                None => reasons.push(format!("в тексте нет числа для min_quantity {min}")),
                _ => {}
            }
        }
        reasons
    }

    fn matches(&self, text: &str) -> bool {
        let has = |fragment: &String| text.contains(&fragment.to_lowercase());
        (self.any.is_empty() || self.any.iter().any(has))
            && self.all.iter().all(has)
            && !self.none.iter().any(has)
            && self
                .max_quantity
                .is_none_or(|max| first_number(text).is_none_or(|n| n <= max))
            && self
                .min_quantity
                .is_none_or(|min| first_number(text).is_some_and(|n| n >= min))
    }
}

fn searchable(ticket: &Ticket) -> String {
    format!("{} {}", ticket.subject, ticket.text).to_lowercase()
}

fn first_number(text: &str) -> Option<u64> {
    let start = text.find(|c: char| c.is_ascii_digit())?;
    let digits: String = text[start..]
        .chars()
        .take_while(char::is_ascii_digit)
        .collect();
    digits.parse().ok()
}
