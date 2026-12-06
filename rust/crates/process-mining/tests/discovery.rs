//! P3: Inductive Miner. Expected trees are derived by hand from the cut
//! definitions in Leemans, Fahland, van der Aalst, "Discovering
//! block-structured process models from event logs" (2013); L1 is from van
//! der Aalst, "Process Mining: Data Science in Action".
//! Notation: -> sequence, X exclusive choice, + parallel, * loop (do, redo);
//! children of X and + are listed tau first, then by notation.

use process_mining::{CsvMapping, EventLog, inductive_miner};

fn log(traces: &[(&str, usize)]) -> EventLog {
    let mut csv = String::from("case,activity,time\n");
    let mut case = 0;
    for (trace, count) in traces {
        for _ in 0..*count {
            case += 1;
            if trace.is_empty() {
                continue; // an empty trace has no events, so no rows
            }
            for (i, activity) in trace.chars().enumerate() {
                csv += &format!(
                    "c{case},{activity},2026-11-02T10:{:02}:{:02}Z\n",
                    i / 60,
                    i % 60
                );
            }
        }
    }
    let mapping = CsvMapping {
        case: "case".into(),
        activity: "activity".into(),
        timestamp: "time".into(),
        resource: None,
    };
    let mut log = EventLog::from_csv(csv.as_bytes(), &mapping).unwrap();
    // CSV cannot express empty cases; add them explicitly.
    for (trace, count) in traces {
        if trace.is_empty() {
            for i in 0..*count {
                log.cases.push(process_mining::Case {
                    id: format!("empty{i}"),
                    events: vec![],
                });
            }
        }
    }
    log
}

#[test]
fn l1_gives_the_textbook_model() {
    let tree = inductive_miner(&log(&[("abcd", 3), ("acbd", 2), ("aed", 1)]), 0.0);
    assert_eq!(tree.to_string(), "->(a, X(+(b, c), e), d)");
}

#[test]
fn a_repeated_pair_becomes_a_loop() {
    let tree = inductive_miner(&log(&[("abd", 1), ("abcbd", 1), ("abcbcbd", 1)]), 0.0);
    assert_eq!(tree.to_string(), "->(a, *(b, c), d)");
}

#[test]
fn a_skipped_activity_becomes_a_choice_with_tau() {
    let tree = inductive_miner(&log(&[("ab", 2), ("a", 1)]), 0.0);
    assert_eq!(tree.to_string(), "->(a, X(tau, b))");
}

#[test]
fn imf_filters_infrequent_behaviour() {
    let noisy = log(&[("abcd", 30), ("acbd", 20), ("aed", 10), ("abd", 1)]);
    assert_eq!(
        inductive_miner(&noisy, 0.0).to_string(),
        "->(a, X(+(X(tau, c), b), e), d)"
    );
    assert_eq!(
        inductive_miner(&noisy, 0.2).to_string(),
        "->(a, X(+(b, c), e), d)"
    );
}

#[test]
fn degenerate_logs() {
    assert_eq!(inductive_miner(&log(&[]), 0.0).to_string(), "tau");
    assert_eq!(inductive_miner(&log(&[("", 3)]), 0.0).to_string(), "tau");
    assert_eq!(inductive_miner(&log(&[("a", 2)]), 0.0).to_string(), "a");
    assert_eq!(
        inductive_miner(&log(&[("a", 1), ("aa", 1)]), 0.0).to_string(),
        "*(a, tau)"
    );
}

mod support;

/// Leemans et al., SoSyM 2018, §4.1 running example. Log-based IM uses the
/// activity-once-per-trace fall-through on {f, g, h} (rust4pm agrees); the
/// published IMd tree has a flower model there instead.
#[test]
fn imd_running_example_with_log_based_im() {
    let traces: Vec<(&str, usize)> = [
        "abcfghi",
        "abcghfi",
        "abchfgi",
        "acbfghi",
        "acbghfi",
        "acbhfgi",
        "adfghi",
        "adedghfi",
        "adededhfgi",
    ]
    .into_iter()
    .map(|t| (t, 1))
    .collect();
    assert_eq!(
        inductive_miner(&support::log(&traces), 0.0).to_string(),
        "->(a, X(*(d, e), +(b, c)), +(f, g, h), i)"
    );
}

/// Base cases and operators from rust4pm's IM tests (a second, independent implementation).
#[test]
fn rust4pm_regression_cases() {
    let cases: [(&[(&str, usize)], &str); 9] = [
        (&[("abc", 1)], "->(a, b, c)"),
        (&[("a", 1), ("b", 1)], "X(a, b)"),
        (&[("ab", 1), ("ba", 1)], "+(a, b)"),
        (&[("ac", 1), ("acbac", 1)], "*(->(a, c), b)"),
        (&[("aa", 1)], "*(a, tau)"),
        (&[("a", 1), ("", 1)], "X(tau, a)"),
        (&[("abd", 1), ("acd", 1)], "->(a, X(b, c), d)"),
        (&[("abc", 100), ("cab", 1)], "+(->(a, b), c)"),
        (&[("a", 1000), ("", 1)], "X(tau, a)"),
    ];
    for (traces, expected) in cases {
        assert_eq!(
            inductive_miner(&support::log(traces), 0.0).to_string(),
            expected,
            "{traces:?}"
        );
    }
    assert_eq!(
        inductive_miner(&support::log(&[("abc", 100), ("cab", 1)]), 0.2).to_string(),
        "->(a, b, c)"
    );
    assert_eq!(
        inductive_miner(&support::log(&[("a", 1000), ("", 1)]), 0.2).to_string(),
        "a"
    );
}

/// Nested operators of one kind collapse into one node.
#[test]
fn nested_operators_are_flattened() {
    // two sequence cuts in a row would otherwise nest: ->(a, ->(b, c))
    assert_eq!(
        inductive_miner(&support::log(&[("abc", 2)]), 0.0).to_string(),
        "->(a, b, c)"
    );
    assert_eq!(
        inductive_miner(&support::log(&[("a", 1), ("b", 1), ("c", 1)]), 0.0).to_string(),
        "X(a, b, c)"
    );
}

/// A rare activity whose edges are all filtered must not turn into a choice
/// that can skip the whole process: an exclusive branch without traces is
/// dropped. 30 x <c,n,r> + 5 x <c,n,r,x,r> (x = reopened), noise 0.2:
/// r>x (5) is below 20 % of r's strongest way out (35 trace ends), so x is
/// noise; r may repeat.
#[test]
fn imf_drops_exclusive_branches_without_traces() {
    let reopened = support::log(&[("cnr", 30), ("cnrxr", 5)]);
    assert_eq!(
        inductive_miner(&reopened, 0.2).to_string(),
        "->(c, n, *(r, tau))"
    );
    assert_eq!(
        inductive_miner(&reopened, 0.0).to_string(),
        "->(c, n, *(r, x))"
    );
}
