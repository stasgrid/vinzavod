//! Conformance checking: token-based replay, optimal alignments and
//! escaping-edges precision (ETConformance with all optimal alignments).
//! Definitions follow Adriansyah et al., "Measuring precision of modeled
//! behavior" (ISeB 2015) and the replay formula in docs/research/process-mining.md.

use std::cmp::Reverse;
use std::collections::{BTreeMap, BTreeSet, BinaryHeap, HashMap, HashSet, VecDeque};

use serde::Serialize;

use crate::log::EventLog;
use crate::petri::{Marking, PetriNet};

/// States explored per search before giving up (protects against huge nets).
const STATE_LIMIT: usize = 2_000_000;
/// Optimal alignments enumerated per trace for precision.
const RUN_LIMIT: usize = 64;

#[derive(Clone, Debug, Default, PartialEq, Serialize)]
pub struct TokenReplay {
    pub produced: u64,
    pub consumed: u64,
    pub missing: u64,
    pub remaining: u64,
    /// ½(1 − missing/consumed) + ½(1 − remaining/produced) over the whole log.
    pub fitness: f64,
    /// Cases replayed without missing or remaining tokens.
    pub fitting_cases: usize,
    /// Events whose activity no transition carries (skipped).
    pub unknown_events: u64,
}

/// Replays every case; silent transitions are fired when (and only as far
/// as) they enable the next event or the final marking.
pub fn token_replay(net: &PetriNet, log: &EventLog) -> TokenReplay {
    let mut totals = TokenReplay::default();
    for case in &log.cases {
        let mut marking = net.initial.clone();
        let (mut p, mut c, mut m) = (
            net.initial.iter().map(|&n| u64::from(n)).sum::<u64>(),
            0u64,
            0u64,
        );
        let fire = |marking: &mut Marking, t: usize, p: &mut u64, c: &mut u64, m: &mut u64| {
            *m += u64::from(net.fire(marking, t));
            *c += net.transitions[t].inputs.len() as u64;
            *p += net.transitions[t].outputs.len() as u64;
        };
        for event in &case.events {
            let candidates: Vec<usize> = (0..net.transitions.len())
                .filter(|&t| net.transitions[t].label.as_deref() == Some(event.activity.as_str()))
                .collect();
            if candidates.is_empty() {
                totals.unknown_events += 1;
                continue;
            }
            let chosen = if let Some(&t) = candidates.iter().find(|&&t| net.enabled(&marking, t)) {
                t
            } else if let Some((path, t)) = silent_path(net, &marking, |mk| {
                candidates.iter().copied().find(|&t| net.enabled(mk, t))
            }) {
                for step in path {
                    fire(&mut marking, step, &mut p, &mut c, &mut m);
                }
                t
            } else {
                *candidates
                    .iter()
                    .min_by_key(|&&t| missing_for(net, &marking, t))
                    .expect("non-empty")
            };
            fire(&mut marking, chosen, &mut p, &mut c, &mut m);
        }
        // Finish with silent moves only if they reach exactly the final
        // marking (an empty final marking would otherwise always "fit").
        if marking != net.final_marking
            && let Some((path, ())) =
                silent_path(net, &marking, |mk| (*mk == net.final_marking).then_some(()))
        {
            for step in path {
                fire(&mut marking, step, &mut p, &mut c, &mut m);
            }
        }
        let mut r = 0u64;
        for (have, &need) in marking.iter().zip(&net.final_marking) {
            m += u64::from(need.saturating_sub(*have));
            c += u64::from(need);
            r += u64::from(have.saturating_sub(need));
        }
        totals.produced += p;
        totals.consumed += c;
        totals.missing += m;
        totals.remaining += r;
        totals.fitting_cases += usize::from(m == 0 && r == 0);
    }
    let ratio = |a: u64, b: u64| if b == 0 { 0.0 } else { a as f64 / b as f64 };
    totals.fitness = 0.5 * (1.0 - ratio(totals.missing, totals.consumed))
        + 0.5 * (1.0 - ratio(totals.remaining, totals.produced));
    totals
}

fn missing_for(net: &PetriNet, marking: &Marking, transition: usize) -> u32 {
    net.fire(&mut marking.clone(), transition)
}

/// Shortest sequence of silent transitions from `marking` to a marking where
/// `goal` succeeds (breadth-first, bounded).
fn silent_path<T>(
    net: &PetriNet,
    marking: &Marking,
    goal: impl Fn(&Marking) -> Option<T>,
) -> Option<(Vec<usize>, T)> {
    let silent: Vec<usize> = (0..net.transitions.len())
        .filter(|&t| net.transitions[t].label.is_none())
        .collect();
    let mut seen: HashSet<Marking> = HashSet::from([marking.clone()]);
    let mut queue: VecDeque<(Marking, Vec<usize>)> =
        VecDeque::from([(marking.clone(), Vec::new())]);
    while let Some((current, path)) = queue.pop_front() {
        if !path.is_empty()
            && let Some(found) = goal(&current)
        {
            return Some((path, found));
        }
        if seen.len() > 10_000 {
            return None;
        }
        for &t in &silent {
            if net.enabled(&current, t) {
                let mut next = current.clone();
                net.fire(&mut next, t);
                if seen.insert(next.clone()) {
                    let mut longer = path.clone();
                    longer.push(t);
                    queue.push_back((next, longer));
                }
            }
        }
    }
    None
}

/// The optimal alignments of one trace.
#[derive(Clone, Debug, PartialEq, Serialize)]
pub struct Alignment {
    /// Log and visible model moves cost 1; synchronous and silent moves 0.
    pub cost: u32,
    /// Moves of one optimal alignment: (log activity, model transition label).
    pub moves: Vec<(Option<String>, Option<String>)>,
    /// Visible model runs of every optimal alignment, distinct.
    pub optimal_runs: Vec<Vec<String>>,
    /// The same runs as transition indices (silent transitions included).
    #[serde(skip)]
    pub optimal_tasks: Vec<Vec<usize>>,
}

type State = (Marking, usize);

#[derive(Clone)]
struct Step {
    from: State,
    log: Option<usize>,
    model: Option<usize>,
}

/// Optimal alignments of a trace with the net (Dijkstra on the synchronous
/// product; all optimal alignments are enumerated, up to a limit).
pub fn align(net: &PetriNet, trace: &[&str]) -> Result<Alignment, String> {
    let start: State = (net.initial.clone(), 0);
    let mut distance: HashMap<State, u32> = HashMap::from([(start.clone(), 0)]);
    let mut previous: HashMap<State, Vec<Step>> = HashMap::new();
    let mut queue: BinaryHeap<Reverse<(u32, u64, State)>> =
        BinaryHeap::from([Reverse((0, 0, start.clone()))]);
    let mut order = 0u64;
    let mut best: Option<u32> = None;
    let mut goals: Vec<State> = Vec::new();
    while let Some(Reverse((cost, _, state))) = queue.pop() {
        if distance.get(&state).is_some_and(|&d| d < cost) {
            continue;
        }
        if best.is_some_and(|b| cost > b) {
            break;
        }
        let (marking, position) = &state;
        if *position == trace.len() && *marking == net.final_marking {
            best = Some(cost);
            goals.push(state.clone());
            continue;
        }
        if distance.len() > STATE_LIMIT {
            return Err(format!("alignment search exceeded {STATE_LIMIT} states"));
        }
        let mut moves: Vec<(State, u32, Option<usize>, Option<usize>)> = Vec::new();
        if *position < trace.len() {
            moves.push(((marking.clone(), position + 1), 1, Some(*position), None));
        }
        for t in net.enabled_transitions(marking) {
            let mut next = marking.clone();
            net.fire(&mut next, t);
            match &net.transitions[t].label {
                None => moves.push(((next, *position), 0, None, Some(t))),
                Some(label) => {
                    if *position < trace.len() && label == trace[*position] {
                        moves.push(((next.clone(), position + 1), 0, Some(*position), Some(t)));
                    }
                    moves.push(((next, *position), 1, None, Some(t)));
                }
            }
        }
        for (next, weight, log, model) in moves {
            let total = cost + weight;
            let known = distance.get(&next).copied();
            if known.is_none_or(|d| total <= d) {
                let step = Step {
                    from: state.clone(),
                    log,
                    model,
                };
                if known.is_some_and(|d| total == d) {
                    previous.entry(next.clone()).or_default().push(step);
                } else {
                    distance.insert(next.clone(), total);
                    previous.insert(next.clone(), vec![step]);
                    order += 1;
                    queue.push(Reverse((total, order, next)));
                }
            }
        }
    }
    let cost = best.ok_or("the final marking is unreachable")?;

    // Walk back over optimal predecessors to list optimal alignments.
    let mut paths: Vec<Vec<Step>> = Vec::new();
    for goal in &goals {
        let mut stack: Vec<(State, Vec<Step>, HashSet<State>)> =
            vec![(goal.clone(), Vec::new(), HashSet::new())];
        while let Some((state, path, on_path)) = stack.pop() {
            if paths.len() >= RUN_LIMIT * 4 {
                break;
            }
            if state == start {
                paths.push(path.into_iter().rev().collect());
                continue;
            }
            for step in previous.get(&state).into_iter().flatten() {
                if on_path.contains(&step.from) {
                    continue; // a zero-cost silent cycle
                }
                let mut longer = path.clone();
                longer.push(step.clone());
                let mut seen = on_path.clone();
                seen.insert(state.clone());
                stack.push((step.from.clone(), longer, seen));
            }
        }
    }
    let label = |t: usize| net.transitions[t].label.clone();
    let mut tasks: BTreeSet<Vec<usize>> = BTreeSet::new();
    for path in &paths {
        tasks.insert(path.iter().filter_map(|s| s.model).collect());
        if tasks.len() >= RUN_LIMIT {
            break;
        }
    }
    let optimal_tasks: Vec<Vec<usize>> = tasks.into_iter().collect();
    let optimal_runs: Vec<Vec<String>> = {
        let runs: BTreeSet<Vec<String>> = optimal_tasks
            .iter()
            .map(|run| run.iter().filter_map(|&t| label(t)).collect())
            .collect();
        runs.into_iter().collect()
    };
    let moves = paths
        .first()
        .map(|path| {
            path.iter()
                .filter(|s| {
                    s.log.is_some() || s.model.is_some_and(|t| net.transitions[t].label.is_some())
                })
                .map(|s| (s.log.map(|i| trace[i].to_owned()), s.model.and_then(label)))
                .collect()
        })
        .unwrap_or_default();
    Ok(Alignment {
        cost,
        moves,
        optimal_runs,
        optimal_tasks,
    })
}

#[derive(Clone, Debug, PartialEq, Serialize)]
pub struct AlignmentFitness {
    /// 1 − Σ cost / (Σ |σ| + N · cost of the cheapest model run).
    pub log_fitness: f64,
    pub average_trace_fitness: f64,
    pub perfectly_fitting: usize,
}

/// Fitness from optimal alignments (each distinct trace aligned once).
pub fn alignment_fitness(net: &PetriNet, log: &EventLog) -> Result<AlignmentFitness, String> {
    let empty = align(net, &[])?.cost;
    let mut cache: HashMap<Vec<String>, u32> = HashMap::new();
    let (mut cost_sum, mut length_sum, mut trace_fitness_sum, mut perfect) = (0u64, 0u64, 0.0, 0);
    for case in &log.cases {
        let trace: Vec<String> = case.events.iter().map(|e| e.activity.clone()).collect();
        let cost = match cache.get(&trace) {
            Some(&cost) => cost,
            None => {
                let refs: Vec<&str> = trace.iter().map(String::as_str).collect();
                let cost = align(net, &refs)?.cost;
                cache.insert(trace.clone(), cost);
                cost
            }
        };
        let denominator = trace.len() as f64 + f64::from(empty);
        trace_fitness_sum += if denominator == 0.0 {
            1.0
        } else {
            1.0 - f64::from(cost) / denominator
        };
        cost_sum += u64::from(cost);
        length_sum += trace.len() as u64;
        perfect += usize::from(cost == 0);
    }
    let n = log.cases.len();
    let denominator = length_sum as f64 + n as f64 * f64::from(empty);
    Ok(AlignmentFitness {
        log_fitness: if denominator == 0.0 {
            1.0
        } else {
            1.0 - cost_sum as f64 / denominator
        },
        average_trace_fitness: if n == 0 {
            1.0
        } else {
            trace_fitness_sum / n as f64
        },
        perfectly_fitting: perfect,
    })
}

/// Escaping-edges precision with every optimal alignment of a trace weighted
/// equally (Λ* in [PREC]); prefixes include the empty one, and states where
/// the model allows nothing contribute nothing.
pub fn precision(net: &PetriNet, log: &EventLog) -> Result<f64, String> {
    let mut variants: BTreeMap<Vec<String>, usize> = BTreeMap::new();
    for case in &log.cases {
        *variants
            .entry(case.events.iter().map(|e| e.activity.clone()).collect())
            .or_default() += 1;
    }
    // prefix of tasks -> (weight, tasks observed next)
    let mut states: HashMap<Vec<usize>, (f64, BTreeSet<usize>)> = HashMap::new();
    for (trace, frequency) in &variants {
        let refs: Vec<&str> = trace.iter().map(String::as_str).collect();
        let runs = align(net, &refs)?.optimal_tasks;
        let weight = *frequency as f64 / runs.len().max(1) as f64;
        for run in &runs {
            for i in 0..=run.len() {
                let entry = states.entry(run[..i].to_vec()).or_default();
                entry.0 += weight;
                if let Some(&next) = run.get(i) {
                    entry.1.insert(next);
                }
            }
        }
    }
    let (mut observed, mut allowed) = (0.0, 0.0);
    for (prefix, (weight, next)) in &states {
        let mut marking = net.initial.clone();
        for &t in prefix {
            net.fire(&mut marking, t);
        }
        let available = net.enabled_transitions(&marking).len();
        if available > 0 {
            observed += weight * next.len() as f64;
            allowed += weight * available as f64;
        }
    }
    Ok(if allowed == 0.0 {
        1.0
    } else {
        observed / allowed
    })
}
