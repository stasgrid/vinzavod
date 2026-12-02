//! Petri nets (workflow nets) and the translation of process trees into them.

use std::collections::HashMap;

use serde::Serialize;

use crate::discovery::ProcessTree;

/// Token counts per place.
pub type Marking = Vec<u32>;

#[derive(Clone, Debug, PartialEq, Eq, Serialize)]
pub struct Transition {
    /// `None` for a silent (tau) transition.
    pub label: Option<String>,
    /// Input and output places; a place listed twice is an arc of weight two.
    pub inputs: Vec<usize>,
    pub outputs: Vec<usize>,
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize)]
pub struct PetriNet {
    pub places: Vec<String>,
    pub transitions: Vec<Transition>,
    pub initial: Marking,
    pub final_marking: Marking,
}

impl PetriNet {
    /// Builds a net from (label, input places, output places) by place name;
    /// a label of `None` is a silent transition.
    pub fn from_arcs(
        arcs: &[(Option<&str>, &[&str], &[&str])],
        initial: &[&str],
        final_marking: &[&str],
    ) -> Self {
        let mut places: Vec<String> = Vec::new();
        let mut index: HashMap<String, usize> = HashMap::new();
        let mut place = |name: &str| -> usize {
            *index.entry(name.to_owned()).or_insert_with(|| {
                places.push(name.to_owned());
                places.len() - 1
            })
        };
        let transitions: Vec<Transition> = arcs
            .iter()
            .map(|(label, inputs, outputs)| Transition {
                label: label.map(str::to_owned),
                inputs: inputs.iter().map(|p| place(p)).collect(),
                outputs: outputs.iter().map(|p| place(p)).collect(),
            })
            .collect();
        let initial: Vec<usize> = initial.iter().map(|p| place(p)).collect();
        let final_places: Vec<usize> = final_marking.iter().map(|p| place(p)).collect();
        let marking_of = |list: &[usize], size: usize| {
            let mut marking = vec![0; size];
            for &p in list {
                marking[p] += 1;
            }
            marking
        };
        let size = places.len();
        PetriNet {
            initial: marking_of(&initial, size),
            final_marking: marking_of(&final_places, size),
            places,
            transitions,
        }
    }

    pub fn enabled(&self, marking: &Marking, transition: usize) -> bool {
        let mut need: HashMap<usize, u32> = HashMap::new();
        for &p in &self.transitions[transition].inputs {
            *need.entry(p).or_default() += 1;
        }
        need.iter().all(|(&p, &n)| marking[p] >= n)
    }

    /// Fires without checking; returns the tokens that were missing.
    pub fn fire(&self, marking: &mut Marking, transition: usize) -> u32 {
        let mut missing = 0;
        for &p in &self.transitions[transition].inputs {
            if marking[p] == 0 {
                missing += 1;
            } else {
                marking[p] -= 1;
            }
        }
        for &p in &self.transitions[transition].outputs {
            marking[p] += 1;
        }
        missing
    }

    pub fn enabled_transitions(&self, marking: &Marking) -> Vec<usize> {
        (0..self.transitions.len())
            .filter(|&t| self.enabled(marking, t))
            .collect()
    }
}

impl ProcessTree {
    /// The standard block translation: each node gets an entry and an exit
    /// place; parallel and loop nodes add silent split/join transitions. The
    /// result is a sound workflow net with M0 = [source], Mf = [sink].
    pub fn to_petri_net(&self) -> PetriNet {
        let mut builder = Builder::default();
        let source = builder.place("source");
        let sink = builder.place("sink");
        builder.translate(self, source, sink);
        let size = builder.places.len();
        let mut initial = vec![0; size];
        initial[source] = 1;
        let mut final_marking = vec![0; size];
        final_marking[sink] = 1;
        PetriNet {
            places: builder.places,
            transitions: builder.transitions,
            initial,
            final_marking,
        }
    }
}

#[derive(Default)]
struct Builder {
    places: Vec<String>,
    transitions: Vec<Transition>,
}

impl Builder {
    fn place(&mut self, name: &str) -> usize {
        self.places.push(name.to_owned());
        self.places.len() - 1
    }

    fn fresh(&mut self) -> usize {
        let name = format!("p{}", self.places.len());
        self.place(&name)
    }

    fn transition(&mut self, label: Option<String>, inputs: Vec<usize>, outputs: Vec<usize>) {
        self.transitions.push(Transition {
            label,
            inputs,
            outputs,
        });
    }

    fn translate(&mut self, tree: &ProcessTree, entry: usize, exit: usize) {
        match tree {
            ProcessTree::Tau => self.transition(None, vec![entry], vec![exit]),
            ProcessTree::Activity { label } => {
                self.transition(Some(label.clone()), vec![entry], vec![exit])
            }
            ProcessTree::Sequence { children } => {
                let mut from = entry;
                for (i, child) in children.iter().enumerate() {
                    let to = if i + 1 == children.len() {
                        exit
                    } else {
                        self.fresh()
                    };
                    self.translate(child, from, to);
                    from = to;
                }
            }
            ProcessTree::Xor { children } => {
                for child in children {
                    self.translate(child, entry, exit);
                }
            }
            ProcessTree::Parallel { children } => {
                let (starts, ends): (Vec<usize>, Vec<usize>) = children
                    .iter()
                    .map(|_| (self.fresh(), self.fresh()))
                    .unzip();
                self.transition(None, vec![entry], starts.clone());
                for ((child, &start), &end) in children.iter().zip(&starts).zip(&ends) {
                    self.translate(child, start, end);
                }
                self.transition(None, ends, vec![exit]);
            }
            ProcessTree::Loop { body, redo } => {
                let (start, end) = (self.fresh(), self.fresh());
                self.transition(None, vec![entry], vec![start]);
                self.translate(body, start, end);
                for child in redo {
                    self.translate(child, end, start);
                }
                self.transition(None, vec![end], vec![exit]);
            }
        }
    }
}
