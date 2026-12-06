//! P4: token-based replay, optimal alignments and precision. Oracles from
//! Adriansyah, Munoz-Gama, Carmona, van Dongen, van der Aalst, "Measuring
//! precision of modeled behavior" (ISeB 2015), Fig. 2 and Table 1; token and
//! alignment numbers recomputed by hand (docs/research/process-mining.md §4.4).

mod support;

use process_mining::{
    PetriNet, align, alignment_fitness, inductive_miner, precision, token_replay,
};
use support::log;

/// [PREC] Fig. 2: no silent transitions, M0 = [p0], Mf = [p5].
fn fig2() -> PetriNet {
    PetriNet::from_arcs(
        &[
            (Some("a"), &["p0"], &["p1", "p2"]),
            (Some("b"), &["p1"], &["p3"]),
            (Some("c"), &["p2"], &["p4"]),
            (Some("d"), &["p3", "p4"], &["p5"]),
            (Some("e"), &["p3", "p4"], &["p5"]),
            (Some("i"), &["p3"], &["p1"]),
            (Some("f"), &["p1", "p2"], &["p6"]),
            (Some("g"), &["p6"], &["p7"]),
            (Some("h"), &["p7"], &["p5"]),
        ],
        &["p0"],
        &["p5"],
    )
}

/// [PREC] Table 1.
fn table1() -> process_mining::EventLog {
    log(&[
        ("a", 1),
        ("abcd", 1),
        ("acbe", 1),
        ("afgh", 1),
        ("abibcd", 1),
    ])
}

fn round4(x: f64) -> f64 {
    (x * 10_000.0).round() / 10_000.0
}

#[test]
fn token_replay_counts_for_a_deviating_trace() {
    let replay = token_replay(&fig2(), &log(&[("abde", 1)]));
    // a: c1 p3; b: c2 p4; d: p4 missing, c4 p5; e: p3, p4 missing, c6 p6; end: c7, p2 and one p5 remain
    assert_eq!(
        (
            replay.produced,
            replay.consumed,
            replay.missing,
            replay.remaining
        ),
        (6, 7, 3, 2)
    );
    assert_eq!(round4(replay.fitness), 0.6190);
}

#[test]
fn token_replay_over_the_table1_log() {
    let replay = token_replay(&fig2(), &table1());
    assert_eq!(
        (
            replay.produced,
            replay.consumed,
            replay.missing,
            replay.remaining
        ),
        (29, 28, 1, 2)
    );
    assert_eq!(round4(replay.fitness), 0.9477);
    assert_eq!(replay.fitting_cases, 4, "all but <a>");
}

#[test]
fn optimal_alignment_costs() {
    let net = fig2();
    assert_eq!(align(&net, &["a", "b", "d", "e"]).unwrap().cost, 2);
    let short = align(&net, &["a"]).unwrap();
    assert_eq!(short.cost, 3);
    // [PREC] Table 1: five optimal alignments for <a>, by model run
    let mut runs: Vec<String> = short.optimal_runs.iter().map(|run| run.concat()).collect();
    runs.sort();
    assert_eq!(runs, vec!["abcd", "abce", "acbd", "acbe", "afgh"]);
}

#[test]
fn alignment_fitness_over_the_table1_log() {
    let fitness = alignment_fitness(&fig2(), &table1()).unwrap();
    // 1 - 3 / (19 + 5 * 4): 19 events, cheapest model run costs 4
    assert_eq!(round4(fitness.log_fitness), 0.9231);
    assert_eq!(round4(fitness.average_trace_fitness), 0.88); // <a>: 1 - 3/5 = 0.4, others 1
    assert_eq!(fitness.perfectly_fitting, 4);
}

#[test]
fn escaping_edges_precision_with_all_optimal_alignments() {
    // [PREC] p. 48: 0.83 with every optimal alignment weighted equally (37.2 / 45)
    let value = precision(&fig2(), &table1()).unwrap();
    assert!((value - 37.2 / 45.0).abs() < 1e-9, "{value}");
}

#[test]
fn inductive_miner_models_replay_their_log_perfectly() {
    for traces in [
        vec![("abcd", 3), ("acbd", 2), ("aed", 1)],
        vec![("abd", 1), ("abcbd", 1), ("abcbcbd", 1)],
        vec![("ab", 2), ("a", 1)],
        vec![("abcd", 1), ("dab", 1), ("adc", 1), ("bcd", 1)],
    ] {
        let source = log(&traces);
        let net = inductive_miner(&source, 0.0).to_petri_net();
        assert_eq!(token_replay(&net, &source).fitness, 1.0, "{traces:?}");
        assert_eq!(
            alignment_fitness(&net, &source).unwrap().log_fitness,
            1.0,
            "{traces:?}"
        );
    }
}
