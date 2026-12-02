//! Process mining for the Software Factory: event logs, process maps,
//! discovery, conformance, performance and handoffs.

mod bpmn;
mod conformance;
mod discovery;
mod insights;
mod log;
mod map;
mod performance;
mod petri;

pub use bpmn::{BpmnModel, normalize};
pub use conformance::{
    Alignment, AlignmentFitness, TokenReplay, align, alignment_fitness, precision, token_replay,
};
pub use discovery::{ProcessTree, inductive_miner};
pub use insights::{
    Action, Insight, InsightKind, Measurement, Metric, duration, insights, measure,
};
pub use log::{Case, CsvMapping, Event, EventLog, parse_time};
pub use map::{Dfg, Edge, Variant, dfg, variants};
pub use performance::{DurationStats, Handoff, Performance, handoffs, performance};
pub use petri::{Marking, PetriNet, Transition};
