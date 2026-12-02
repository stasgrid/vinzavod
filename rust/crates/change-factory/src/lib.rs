//! Change factory: takes a change request for a support automation, finds
//! where it fits, checks it against regulations and the current logic,
//! replays it over the ticket history and prepares a reviewed change.

mod codex;
mod pipeline;
mod replay;
mod rules;

pub use pipeline::{
    ChangePlan, ChangeRequest, EvalCase, EvalMismatch, EvalReport, Finding, FindingKind, Model,
    Outcome, ReadyChange, Regulation, RegulationIssue, Workspace, merge_change, run,
};

pub use codex::CodexModel;
pub use replay::{ReplayReport, ReplayRow, Taken, replay};
pub use rules::{Intent, Rules, Ticket};
