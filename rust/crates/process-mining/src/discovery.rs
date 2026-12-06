//! Inductive Miner (IM and its infrequent variant IMf): recursively finds a
//! cut in the directly-follows graph, splits the log along it and mines the
//! parts. The result is a process tree, which is sound by construction.
//! Reference: Leemans, Fahland, van der Aalst, "Discovering block-structured
//! process models from event logs" (2013) and "... containing infrequent
//! behaviour" (2014).

use std::collections::{BTreeMap, BTreeSet};
use std::fmt;

use serde::Serialize;

use crate::log::EventLog;

#[derive(Clone, Debug, PartialEq, Eq, Serialize)]
#[serde(tag = "kind", rename_all = "snake_case")]
pub enum ProcessTree {
    Tau,
    Activity {
        label: String,
    },
    Sequence {
        children: Vec<ProcessTree>,
    },
    Xor {
        children: Vec<ProcessTree>,
    },
    Parallel {
        children: Vec<ProcessTree>,
    },
    /// Do the body, then optionally a redo child and the body again, repeatedly.
    Loop {
        body: Box<ProcessTree>,
        redo: Vec<ProcessTree>,
    },
}

impl fmt::Display for ProcessTree {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        let list = |f: &mut fmt::Formatter<'_>, op: &str, children: &[ProcessTree]| {
            let parts: Vec<String> = children.iter().map(ToString::to_string).collect();
            write!(f, "{op}({})", parts.join(", "))
        };
        match self {
            ProcessTree::Tau => write!(f, "tau"),
            ProcessTree::Activity { label } => write!(f, "{label}"),
            ProcessTree::Sequence { children } => list(f, "->", children),
            ProcessTree::Xor { children } => list(f, "X", children),
            ProcessTree::Parallel { children } => list(f, "+", children),
            ProcessTree::Loop { body, redo } => {
                let mut children = vec![(**body).clone()];
                children.extend(redo.iter().cloned());
                list(f, "*", &children)
            }
        }
    }
}

/// Nested operators of the same kind collapse: ->(a, ->(b, c)) is ->(a, b, c).
fn flatten(
    children: Vec<ProcessTree>,
    same: fn(&ProcessTree) -> Option<&Vec<ProcessTree>>,
) -> Vec<ProcessTree> {
    children
        .into_iter()
        .flat_map(|child| match same(&child) {
            Some(inner) => inner.clone(),
            None => vec![child],
        })
        .collect()
}

fn sequence(children: Vec<ProcessTree>) -> ProcessTree {
    fn same(t: &ProcessTree) -> Option<&Vec<ProcessTree>> {
        match t {
            ProcessTree::Sequence { children } => Some(children),
            _ => None,
        }
    }
    ProcessTree::Sequence {
        children: flatten(children, same),
    }
}

fn xor(children: Vec<ProcessTree>) -> ProcessTree {
    fn same(t: &ProcessTree) -> Option<&Vec<ProcessTree>> {
        match t {
            ProcessTree::Xor { children } => Some(children),
            _ => None,
        }
    }
    ProcessTree::Xor {
        children: canonical(flatten(children, same)),
    }
}

fn parallel(children: Vec<ProcessTree>) -> ProcessTree {
    fn same(t: &ProcessTree) -> Option<&Vec<ProcessTree>> {
        match t {
            ProcessTree::Parallel { children } => Some(children),
            _ => None,
        }
    }
    ProcessTree::Parallel {
        children: canonical(flatten(children, same)),
    }
}

/// Unordered operators list their children canonically: tau first, then by
/// their notation.
fn canonical(mut children: Vec<ProcessTree>) -> Vec<ProcessTree> {
    children.sort_by_key(|child| (*child != ProcessTree::Tau, child.to_string()));
    children
}

/// Traces with their multiplicity.
type Log = BTreeMap<Vec<String>, usize>;

/// Mines a process tree. `noise` is the IMf threshold in [0, 1): 0 is plain
/// IM (every behaviour kept); 0.2 drops directly-follows edges weaker than
/// 20 % of the strongest edge leaving the same activity.
pub fn inductive_miner(log: &EventLog, noise: f64) -> ProcessTree {
    let mut traces: Log = BTreeMap::new();
    for case in &log.cases {
        *traces
            .entry(case.events.iter().map(|e| e.activity.clone()).collect())
            .or_default() += 1;
    }
    mine(&traces, noise.clamp(0.0, 0.99))
}

fn mine(log: &Log, noise: f64) -> ProcessTree {
    let total: usize = log.values().sum();
    let empty = log.get(&Vec::new()).copied().unwrap_or(0);
    if total == 0 || empty == total {
        return ProcessTree::Tau;
    }
    if empty > 0 {
        let rest: Log = log
            .iter()
            .filter(|(t, _)| !t.is_empty())
            .map(|(t, n)| (t.clone(), *n))
            .collect();
        let keep_skip = noise == 0.0 || empty as f64 / total as f64 > noise;
        let mined = mine(&rest, noise);
        return if keep_skip {
            xor(vec![ProcessTree::Tau, mined])
        } else {
            mined
        };
    }
    let activities: BTreeSet<&String> = log.keys().flatten().collect();
    if activities.len() == 1 {
        let label = (*activities.iter().next().expect("one activity")).clone();
        let activity = ProcessTree::Activity { label };
        return if log.keys().all(|t| t.len() == 1) {
            activity
        } else {
            ProcessTree::Loop {
                body: Box::new(activity),
                redo: vec![ProcessTree::Tau],
            }
        };
    }

    let graph = Graph::of(log, noise);
    if let Some(groups) = graph.xor_cut() {
        // A branch no trace went to (its activity was noise) is dropped:
        // mining it would yield tau, a way to skip everything else.
        let parts: Vec<Log> = split_xor(log, &groups)
            .into_iter()
            .filter(|part| !part.is_empty())
            .collect();
        return match parts.as_slice() {
            [only] => mine(only, noise),
            _ => xor(parts.iter().map(|part| mine(part, noise)).collect()),
        };
    }
    if let Some(groups) = graph.sequence_cut() {
        return sequence(
            groups
                .iter()
                .map(|g| mine(&project(log, g), noise))
                .collect(),
        );
    }
    if let Some(groups) = graph.parallel_cut() {
        let children = groups
            .iter()
            .map(|g| mine(&project(log, g), noise))
            .collect();
        return ProcessTree::Parallel {
            children: canonical(children),
        };
    }
    if let Some((body, redos)) = graph.loop_cut() {
        let (body_log, redo_logs) = split_loop(log, &body, &redos);
        let redo = canonical(redo_logs.iter().map(|part| mine(part, noise)).collect());
        return ProcessTree::Loop {
            body: Box::new(mine(&body_log, noise)),
            redo,
        };
    }
    fall_through(log, &activities, noise)
}

/// No cut: an activity occurring exactly once per trace runs in parallel
/// with the rest; otherwise the flower model allows everything. Among several
/// such activities, pick the one whose remainder has the most constraining
/// cut (sequence, then choice, loop, parallel), alphabetically on ties. The
/// literature leaves the choice open; this matches rust4pm's results.
fn fall_through(log: &Log, activities: &BTreeSet<&String>, noise: f64) -> ProcessTree {
    let candidates = activities.iter().filter(|activity| {
        log.keys()
            .all(|t| t.iter().filter(|a| a == *activity).count() == 1)
    });
    let rest_of = |activity: &String| -> BTreeSet<String> {
        activities
            .iter()
            .filter(|a| **a != activity)
            .map(|a| (*a).clone())
            .collect()
    };
    let best = candidates.min_by_key(|activity| {
        let rest = project(log, &rest_of(activity));
        let graph = Graph::of(&rest, noise);
        let rank = if graph.sequence_cut().is_some() {
            0
        } else if graph.xor_cut().is_some() {
            1
        } else if graph.loop_cut().is_some() {
            2
        } else if graph.parallel_cut().is_some() {
            3
        } else {
            4
        };
        (rank, (**activity).clone())
    });
    if let Some(activity) = best {
        let rest = project(log, &rest_of(activity));
        return parallel(vec![
            ProcessTree::Activity {
                label: (*activity).clone(),
            },
            mine(&rest, noise),
        ]);
    }
    let redo = activities
        .iter()
        .map(|a| ProcessTree::Activity {
            label: (*a).clone(),
        })
        .collect();
    ProcessTree::Loop {
        body: Box::new(ProcessTree::Tau),
        redo: canonical(redo),
    }
}

/// The directly-follows graph of a (sub)log, filtered for IMf.
struct Graph {
    activities: Vec<String>,
    edges: BTreeSet<(String, String)>,
    start: BTreeSet<String>,
    end: BTreeSet<String>,
}

impl Graph {
    fn of(log: &Log, noise: f64) -> Self {
        let mut counts: BTreeMap<(String, String), usize> = BTreeMap::new();
        let mut starts: BTreeMap<String, usize> = BTreeMap::new();
        let mut ends: BTreeMap<String, usize> = BTreeMap::new();
        for (trace, n) in log {
            if let (Some(first), Some(last)) = (trace.first(), trace.last()) {
                *starts.entry(first.clone()).or_default() += n;
                *ends.entry(last.clone()).or_default() += n;
            }
            for pair in trace.windows(2) {
                *counts
                    .entry((pair[0].clone(), pair[1].clone()))
                    .or_default() += n;
            }
        }
        // The strongest way out of an activity, ending the trace included: an
        // activity that mostly ends traces makes its rare successors noise.
        let mut strongest: BTreeMap<&String, usize> = ends.iter().map(|(a, n)| (a, *n)).collect();
        for ((from, _), n) in &counts {
            let best = strongest.entry(from).or_default();
            *best = (*best).max(*n);
        }
        let edges = counts
            .iter()
            .filter(|((from, _), n)| **n as f64 >= noise * strongest[from] as f64)
            .map(|(edge, _)| edge.clone())
            .collect();
        let keep = |map: &BTreeMap<String, usize>| {
            let best = map.values().copied().max().unwrap_or(0);
            map.iter()
                .filter(|(_, n)| **n as f64 >= noise * best as f64)
                .map(|(a, _)| a.clone())
                .collect()
        };
        let activities = log
            .keys()
            .flatten()
            .cloned()
            .collect::<BTreeSet<_>>()
            .into_iter()
            .collect();
        Graph {
            activities,
            edges,
            start: keep(&starts),
            end: keep(&ends),
        }
    }

    fn edge(&self, from: &str, to: &str) -> bool {
        self.edges.contains(&(from.to_owned(), to.to_owned()))
    }

    /// Groups of the activities as connected by `linked`, in activity order.
    fn components(
        &self,
        members: &[String],
        linked: impl Fn(&str, &str) -> bool,
    ) -> Vec<BTreeSet<String>> {
        let mut parent: Vec<usize> = (0..members.len()).collect();
        fn root(parent: &mut [usize], mut i: usize) -> usize {
            while parent[i] != i {
                parent[i] = parent[parent[i]];
                i = parent[i];
            }
            i
        }
        for i in 0..members.len() {
            for j in i + 1..members.len() {
                if linked(&members[i], &members[j]) {
                    let (a, b) = (root(&mut parent, i), root(&mut parent, j));
                    parent[a.max(b)] = a.min(b);
                }
            }
        }
        let mut groups: BTreeMap<usize, BTreeSet<String>> = BTreeMap::new();
        for (i, member) in members.iter().enumerate() {
            groups
                .entry(root(&mut parent, i))
                .or_default()
                .insert(member.clone());
        }
        groups.into_values().collect()
    }

    fn xor_cut(&self) -> Option<Vec<BTreeSet<String>>> {
        let groups = self.components(&self.activities, |a, b| self.edge(a, b) || self.edge(b, a));
        (groups.len() > 1).then_some(groups)
    }

    fn reachability(&self) -> BTreeMap<String, BTreeSet<String>> {
        let mut reach: BTreeMap<String, BTreeSet<String>> = BTreeMap::new();
        for start in &self.activities {
            let mut seen = BTreeSet::new();
            let mut stack = vec![start.clone()];
            while let Some(node) = stack.pop() {
                for (from, to) in &self.edges {
                    if *from == node && seen.insert(to.clone()) {
                        stack.push(to.clone());
                    }
                }
            }
            reach.insert(start.clone(), seen);
        }
        reach
    }

    fn sequence_cut(&self) -> Option<Vec<BTreeSet<String>>> {
        let reach = self.reachability();
        let reaches = |a: &str, b: &str| reach[a].contains(b);
        // Same group: mutually reachable, or not ordered at all.
        let mut groups = self.components(&self.activities, |a, b| reaches(a, b) == reaches(b, a));
        if groups.len() < 2 {
            return None;
        }
        // Order groups: a group reached by more activities comes later.
        groups.sort_by_key(|g| {
            let first = g.iter().next().expect("non-empty group");
            self.activities.iter().filter(|a| reaches(a, first)).count()
        });
        for (i, earlier) in groups.iter().enumerate() {
            for later in &groups[i + 1..] {
                let ordered = earlier
                    .iter()
                    .all(|a| later.iter().all(|b| reaches(a, b) && !reaches(b, a)));
                if !ordered {
                    return None;
                }
            }
        }
        Some(groups)
    }

    fn parallel_cut(&self) -> Option<Vec<BTreeSet<String>>> {
        let groups = self.components(&self.activities, |a, b| {
            !(self.edge(a, b) && self.edge(b, a))
        });
        let complete = |g: &BTreeSet<String>| {
            g.iter().any(|a| self.start.contains(a)) && g.iter().any(|a| self.end.contains(a))
        };
        let (mut valid, incomplete): (Vec<_>, Vec<_>) = groups.into_iter().partition(complete);
        if valid.len() < 2 {
            return None;
        }
        // A group without start or end activities cannot run on its own.
        for group in incomplete {
            valid[0].extend(group);
        }
        // Every pair across groups must be connected both ways.
        for (i, left) in valid.iter().enumerate() {
            for right in &valid[i + 1..] {
                if !left
                    .iter()
                    .all(|a| right.iter().all(|b| self.edge(a, b) && self.edge(b, a)))
                {
                    return None;
                }
            }
        }
        Some(valid)
    }

    fn loop_cut(&self) -> Option<(BTreeSet<String>, Vec<BTreeSet<String>>)> {
        let mut body: BTreeSet<String> = self.start.union(&self.end).cloned().collect();
        let rest: Vec<String> = self
            .activities
            .iter()
            .filter(|a| !body.contains(*a))
            .cloned()
            .collect();
        let mut redos = Vec::new();
        for component in self.components(&rest, |a, b| self.edge(a, b) || self.edge(b, a)) {
            let from_body = |inner: &String| {
                body.iter()
                    .filter(|b| self.edge(b, inner))
                    .collect::<Vec<_>>()
            };
            let to_body = |inner: &String| {
                body.iter()
                    .filter(|b| self.edge(inner, b))
                    .collect::<Vec<_>>()
            };
            // Entered only from end activities, left only to start activities...
            let entered_badly = component
                .iter()
                .any(|c| from_body(c).iter().any(|b| !self.end.contains(*b)));
            let left_badly = component
                .iter()
                .any(|c| to_body(c).iter().any(|b| !self.start.contains(*b)));
            // ...and every end activity reaches each entry, every exit reaches each start.
            let entries_complete = component
                .iter()
                .filter(|c| !from_body(c).is_empty())
                .all(|c| self.end.iter().all(|e| self.edge(e, c)));
            let exits_complete = component
                .iter()
                .filter(|c| !to_body(c).is_empty())
                .all(|c| self.start.iter().all(|s| self.edge(c, s)));
            if entered_badly || left_badly || !entries_complete || !exits_complete {
                body.extend(component);
            } else {
                redos.push(component);
            }
        }
        (!redos.is_empty()).then_some((body, redos))
    }
}

/// Keeps only the given activities in every trace.
fn project(log: &Log, keep: &BTreeSet<String>) -> Log {
    let mut out: Log = BTreeMap::new();
    for (trace, n) in log {
        *out.entry(
            trace
                .iter()
                .filter(|a| keep.contains(*a))
                .cloned()
                .collect(),
        )
        .or_default() += n;
    }
    out
}

/// Each trace goes to the group holding most of its events (IMf drops the rest).
fn split_xor(log: &Log, groups: &[BTreeSet<String>]) -> Vec<Log> {
    let mut parts = vec![Log::new(); groups.len()];
    for (trace, n) in log {
        let best = (0..groups.len())
            .max_by_key(|&i| {
                (
                    trace.iter().filter(|a| groups[i].contains(*a)).count(),
                    std::cmp::Reverse(i),
                )
            })
            .unwrap_or(0);
        let projected: Vec<String> = trace
            .iter()
            .filter(|a| groups[best].contains(*a))
            .cloned()
            .collect();
        *parts[best].entry(projected).or_default() += n;
    }
    parts
}

/// Cuts traces into runs of body activities and runs of each redo group.
fn split_loop(log: &Log, body: &BTreeSet<String>, redos: &[BTreeSet<String>]) -> (Log, Vec<Log>) {
    let group_of = |a: &String| -> Option<usize> { redos.iter().position(|g| g.contains(a)) };
    let mut body_log = Log::new();
    let mut redo_logs = vec![Log::new(); redos.len()];
    for (trace, n) in log {
        let mut run: Vec<String> = Vec::new();
        let mut current: Option<usize> = None; // None = body
        let flush = |run: &mut Vec<String>,
                     current: Option<usize>,
                     body_log: &mut Log,
                     redo_logs: &mut [Log]| {
            let target = match current {
                None => &mut *body_log,
                Some(i) => &mut redo_logs[i],
            };
            *target.entry(std::mem::take(run)).or_default() += n;
        };
        for activity in trace {
            let group = if body.contains(activity) {
                None
            } else {
                group_of(activity)
            };
            if group != current && !(run.is_empty() && current.is_none() && group.is_some()) {
                flush(&mut run, current, &mut body_log, &mut redo_logs);
            }
            current = group;
            run.push(activity.clone());
        }
        flush(&mut run, current, &mut body_log, &mut redo_logs);
    }
    (body_log, redo_logs)
}
