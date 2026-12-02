//! BPMN 2.0 exchange with Stormbpmn, Camunda Modeler, bpmn.io and other
//! modelers: regulated ("to-be") models are imported as Petri nets for
//! conformance checking; discovered ("as-is") models are exported as BPMN XML
//! with diagram layout (BPMNDI).
//!
//! Import supports start/end and intermediate events, tasks of every kind,
//! call activities, exclusive, parallel and event-based gateways, sequence
//! flows, embedded subprocesses and lanes. Inclusive and complex gateways and
//! boundary events are rejected with the element named.

use std::collections::{BTreeMap, HashMap};

use quick_xml::Reader;
use quick_xml::events::{BytesStart, Event};

use crate::discovery::ProcessTree;
use crate::petri::{PetriNet, Transition};

#[derive(Clone, Debug, PartialEq)]
pub struct BpmnModel {
    pub net: PetriNet,
    /// Task label -> lane (team) name.
    pub lanes: BTreeMap<String, String>,
    /// Every lane of the process, including lanes without tasks.
    pub lane_names: Vec<String>,
    /// The pool (participant) or process name.
    pub process_name: Option<String>,
}

#[derive(Clone, Debug, PartialEq)]
enum Kind {
    Start,
    End,
    Task(String),
    /// Intermediate events: pass the token on without a visible activity.
    Silent,
    Xor,
    And,
    SubProcess,
}

#[derive(Clone, Debug)]
struct Node {
    kind: Kind,
    /// The embedded subprocess holding it, if any.
    parent: Option<String>,
}

#[derive(Default)]
struct Process {
    id: String,
    name: Option<String>,
    nodes: BTreeMap<String, Node>,
    flows: Vec<(String, String)>,
    lanes: Vec<(String, Vec<String>)>,
}

/// Task labels are compared after trimming and collapsing whitespace.
pub fn normalize(label: &str) -> String {
    label.split_whitespace().collect::<Vec<_>>().join(" ")
}

fn attribute(element: &BytesStart, name: &str) -> Option<String> {
    element
        .attributes()
        .flatten()
        .find(|a| a.key.local_name().as_ref() == name)
        .and_then(|a| {
            a.normalized_value(quick_xml::XmlVersion::Implicit1_0)
                .ok()
                .map(|v| v.into_owned())
        })
}

fn local(element: &BytesStart) -> String {
    element.local_name().as_ref().to_owned()
}

impl BpmnModel {
    pub fn from_xml(xml: &str) -> Result<Self, String> {
        let (processes, participants) = parse(xml)?;
        let process = processes
            .into_iter()
            .max_by_key(|p| {
                p.nodes
                    .values()
                    .filter(|n| matches!(n.kind, Kind::Task(_)))
                    .count()
            })
            .ok_or("BPMN: в файле нет элемента process")?;
        let process_name = participants
            .get(&process.id)
            .cloned()
            .flatten()
            .or_else(|| process.name.clone());
        let mut lanes = BTreeMap::new();
        for (lane, refs) in &process.lanes {
            for id in refs {
                if let Some(Node {
                    kind: Kind::Task(label),
                    ..
                }) = process.nodes.get(id)
                {
                    lanes.insert(label.clone(), lane.clone());
                }
            }
        }
        // Tasks inside a subprocess inherit the subprocess's lane.
        for node in process.nodes.values() {
            if let (Kind::Task(label), Some(parent)) = (&node.kind, &node.parent)
                && !lanes.contains_key(label)
                && let Some((lane, _)) =
                    process.lanes.iter().find(|(_, refs)| refs.contains(parent))
            {
                lanes.insert(label.clone(), lane.clone());
            }
        }
        let lane_names = process.lanes.iter().map(|(name, _)| name.clone()).collect();
        Ok(BpmnModel {
            net: translate(&process)?,
            lanes,
            lane_names,
            process_name,
        })
    }
}

/// Processes and participant names (process id -> pool name).
type Parsed = (Vec<Process>, HashMap<String, Option<String>>);

fn parse(xml: &str) -> Result<Parsed, String> {
    let mut reader = Reader::from_str(xml);
    reader.config_mut().trim_text(true);
    let mut processes: Vec<Process> = Vec::new();
    let mut participants: HashMap<String, Option<String>> = HashMap::new();
    let mut containers: Vec<String> = Vec::new(); // open subprocess ids
    let mut lane: Option<(String, Vec<String>)> = None;
    let mut in_flow_node_ref = false;
    loop {
        let event = reader
            .read_event()
            .map_err(|e| format!("BPMN: XML не разобран: {e}"))?;
        let (element, empty) = match &event {
            Event::Start(e) => (Some(e.clone()), false),
            Event::Empty(e) => (Some(e.clone()), true),
            Event::End(e) => {
                let name = e.local_name().as_ref().to_owned();
                match name.as_str() {
                    "subProcess" => {
                        containers.pop();
                    }
                    "lane" => {
                        if let (Some(done), Some(process)) = (lane.take(), processes.last_mut()) {
                            process.lanes.push(done);
                        }
                    }
                    "flowNodeRef" => in_flow_node_ref = false,
                    _ => {}
                }
                (None, false)
            }
            Event::Text(text) => {
                if in_flow_node_ref && let Some((_, refs)) = lane.as_mut() {
                    let value = quick_xml::escape::unescape(text.as_ref())
                        .map_err(|e| format!("BPMN: {e}"))?;
                    refs.push(value.trim().to_owned());
                }
                (None, false)
            }
            Event::Eof => break,
            _ => (None, false),
        };
        let Some(element) = element else { continue };
        let name = local(&element);
        let id = attribute(&element, "id").unwrap_or_default();
        let label = attribute(&element, "name");
        match name.as_str() {
            "participant" => {
                if let Some(process) = attribute(&element, "processRef") {
                    participants.insert(process, label);
                }
            }
            "process" => {
                processes.push(Process {
                    id,
                    name: label,
                    ..Default::default()
                });
                containers.clear();
            }
            "lane" => {
                lane = Some((label.unwrap_or(id), Vec::new()));
                if empty && let (Some(done), Some(process)) = (lane.take(), processes.last_mut()) {
                    process.lanes.push(done);
                }
            }
            "flowNodeRef" => in_flow_node_ref = !empty,
            "sequenceFlow" => {
                let (Some(source), Some(target)) = (
                    attribute(&element, "sourceRef"),
                    attribute(&element, "targetRef"),
                ) else {
                    return Err(format!(
                        "BPMN: sequenceFlow {id} без sourceRef или targetRef"
                    ));
                };
                if let Some(process) = processes.last_mut() {
                    process.flows.push((source, target));
                }
            }
            "inclusiveGateway" | "complexGateway" | "boundaryEvent" | "transaction"
            | "adHocSubProcess" => {
                let shown = label
                    .map(|l| format!(" «{}»", normalize(&l)))
                    .unwrap_or_default();
                return Err(format!(
                    "BPMN: элемент {name} id={id}{shown} пока не поддерживается"
                ));
            }
            _ => {
                let kind = match name.as_str() {
                    "startEvent" => Some(Kind::Start),
                    "endEvent" => Some(Kind::End),
                    "task" | "userTask" | "serviceTask" | "manualTask" | "scriptTask"
                    | "businessRuleTask" | "sendTask" | "receiveTask" | "callActivity" => {
                        Some(Kind::Task(normalize(label.as_deref().unwrap_or(&id))))
                    }
                    "intermediateThrowEvent" | "intermediateCatchEvent" => Some(Kind::Silent),
                    "exclusiveGateway" | "eventBasedGateway" => Some(Kind::Xor),
                    "parallelGateway" => Some(Kind::And),
                    "subProcess" => Some(Kind::SubProcess),
                    _ => None,
                };
                if let (Some(kind), Some(process)) = (kind, processes.last_mut()) {
                    let parent = containers.last().cloned();
                    process.nodes.insert(
                        id.clone(),
                        Node {
                            kind: kind.clone(),
                            parent,
                        },
                    );
                    if kind == Kind::SubProcess && !empty {
                        containers.push(id);
                    }
                }
            }
        }
    }
    Ok((processes, participants))
}

/// Place per sequence flow; the net starts with a token in `source` and is
/// complete when no tokens remain (end events consume their token).
fn translate(process: &Process) -> Result<PetriNet, String> {
    let mut places: Vec<String> = vec!["source".into()];
    let mut transitions: Vec<Transition> = Vec::new();
    let mut flow_place: Vec<usize> = Vec::new();
    for (i, _) in process.flows.iter().enumerate() {
        places.push(format!("flow{i}"));
        flow_place.push(places.len() - 1);
    }
    let incoming = |id: &str| -> Vec<usize> {
        process
            .flows
            .iter()
            .enumerate()
            .filter(|(_, (_, t))| t == id)
            .map(|(i, _)| flow_place[i])
            .collect()
    };
    let outgoing = |id: &str| -> Vec<usize> {
        process
            .flows
            .iter()
            .enumerate()
            .filter(|(_, (s, _))| s == id)
            .map(|(i, _)| flow_place[i])
            .collect()
    };
    let silent = |inputs: Vec<usize>, outputs: Vec<usize>, transitions: &mut Vec<Transition>| {
        transitions.push(Transition {
            label: None,
            inputs,
            outputs,
        });
    };
    // Entry place of an activity-like node: its single incoming flow, or a
    // merge place fed by every incoming flow (implicit exclusive merge).
    let entry = |id: &str, places: &mut Vec<String>, transitions: &mut Vec<Transition>| -> usize {
        let inputs = incoming(id);
        if inputs.len() == 1 {
            return inputs[0];
        }
        places.push(format!("{id}_in"));
        let merged = places.len() - 1;
        for input in inputs {
            transitions.push(Transition {
                label: None,
                inputs: vec![input],
                outputs: vec![merged],
            });
        }
        merged
    };
    let mut subprocess_exit: HashMap<String, usize> = HashMap::new();
    for (id, node) in &process.nodes {
        if node.kind == Kind::SubProcess {
            places.push(format!("{id}_done"));
            subprocess_exit.insert(id.clone(), places.len() - 1);
        }
    }
    let mut subprocess_entry: HashMap<String, usize> = HashMap::new();
    for (id, node) in &process.nodes {
        if node.kind == Kind::SubProcess {
            let at = entry(id, &mut places, &mut transitions);
            subprocess_entry.insert(id.clone(), at);
        }
    }
    let mut starts = 0;
    for (id, node) in &process.nodes {
        match &node.kind {
            Kind::Start => {
                let from = match &node.parent {
                    None => {
                        starts += 1;
                        0
                    }
                    Some(parent) => subprocess_entry[parent],
                };
                silent(vec![from], outgoing(id), &mut transitions);
            }
            Kind::End => {
                let into: Vec<usize> = node.parent.iter().map(|p| subprocess_exit[p]).collect();
                for input in incoming(id) {
                    silent(vec![input], into.clone(), &mut transitions);
                }
            }
            Kind::Task(label) => {
                let from = entry(id, &mut places, &mut transitions);
                transitions.push(Transition {
                    label: Some(label.clone()),
                    inputs: vec![from],
                    outputs: outgoing(id),
                });
            }
            Kind::Silent => {
                let from = entry(id, &mut places, &mut transitions);
                silent(vec![from], outgoing(id), &mut transitions);
            }
            Kind::Xor => {
                for input in incoming(id) {
                    for output in outgoing(id) {
                        silent(vec![input], vec![output], &mut transitions);
                    }
                }
            }
            Kind::And => silent(incoming(id), outgoing(id), &mut transitions),
            Kind::SubProcess => {
                if !process
                    .nodes
                    .values()
                    .any(|n| n.kind == Kind::Start && n.parent.as_deref() == Some(id))
                {
                    return Err(format!("BPMN: подпроцесс {id} без стартового события"));
                }
                silent(vec![subprocess_exit[id]], outgoing(id), &mut transitions);
            }
        }
    }
    if starts == 0 {
        return Err("BPMN: в процессе нет стартового события".into());
    }
    let mut initial = vec![0; places.len()];
    initial[0] = 1;
    let final_marking = vec![0; places.len()];
    Ok(PetriNet {
        places,
        transitions,
        initial,
        final_marking,
    })
}

// ---------- export ----------

const TASK: (i64, i64) = (100, 80);
const GATEWAY: i64 = 50;
const EVENT: i64 = 36;
const GAP_X: i64 = 50;
const GAP_Y: i64 = 30;

#[derive(Clone, Copy, PartialEq)]
enum Shape {
    Start,
    End,
    Task,
    Xor,
    And,
}

struct Drawn {
    id: String,
    shape: Shape,
    name: Option<String>,
    x: i64,
    y: i64,
    w: i64,
    h: i64,
}

#[derive(Default)]
struct Diagram {
    nodes: Vec<Drawn>,
    flows: Vec<(String, usize, usize, bool)>, // id, from, to, backward
}

/// Entry and exit node of a drawn block; `None` passes straight through (tau).
type Ports = Option<(usize, usize)>;

impl Diagram {
    fn node(&mut self, shape: Shape, name: Option<String>, x: i64, y: i64) -> usize {
        let (w, h) = match shape {
            Shape::Task => TASK,
            Shape::Xor | Shape::And => (GATEWAY, GATEWAY),
            Shape::Start | Shape::End => (EVENT, EVENT),
        };
        let prefix = match shape {
            Shape::Start => "StartEvent",
            Shape::End => "EndEvent",
            Shape::Task => "Activity",
            Shape::Xor | Shape::And => "Gateway",
        };
        let id = format!("{prefix}_{}", self.nodes.len() + 1);
        self.nodes.push(Drawn {
            id,
            shape,
            name,
            x,
            y,
            w,
            h,
        });
        self.nodes.len() - 1
    }

    fn flow(&mut self, from: usize, to: usize, backward: bool) {
        let id = format!("Flow_{}", self.flows.len() + 1);
        self.flows.push((id, from, to, backward));
    }

    /// Connects `from` through a block (or straight past it) and returns the
    /// node the next flow starts from.
    fn connect_through(&mut self, from: usize, ports: Ports, to: usize) {
        match ports {
            Some((entry, exit)) => {
                self.flow(from, entry, false);
                self.flow(exit, to, false);
            }
            None => self.flow(from, to, false),
        }
    }
}

fn size(tree: &ProcessTree) -> (i64, i64) {
    match tree {
        ProcessTree::Tau => (0, 0),
        ProcessTree::Activity { .. } => TASK,
        ProcessTree::Sequence { children } => {
            let parts: Vec<(i64, i64)> = children.iter().map(size).filter(|s| s.0 > 0).collect();
            let width =
                parts.iter().map(|s| s.0).sum::<i64>() + GAP_X * (parts.len() as i64 - 1).max(0);
            (width, parts.iter().map(|s| s.1).max().unwrap_or(0))
        }
        ProcessTree::Xor { children } | ProcessTree::Parallel { children } => {
            let parts: Vec<(i64, i64)> = children.iter().map(size).collect();
            let inner = parts.iter().map(|s| s.0).max().unwrap_or(0);
            let height = parts.iter().map(|s| s.1.max(GATEWAY)).sum::<i64>()
                + GAP_Y * (parts.len() as i64 - 1);
            (2 * GATEWAY + 2 * GAP_X + inner, height)
        }
        ProcessTree::Loop { body, redo } => {
            let body = size(body);
            let redos: Vec<(i64, i64)> = redo.iter().map(size).collect();
            let inner = redos.iter().map(|s| s.0).max().unwrap_or(0).max(body.0);
            let height = body.1.max(GATEWAY)
                + redos
                    .iter()
                    .map(|s| s.1.max(GATEWAY / 2) + GAP_Y)
                    .sum::<i64>();
            (2 * GATEWAY + 2 * GAP_X + inner, height)
        }
    }
}

fn draw(tree: &ProcessTree, diagram: &mut Diagram, x: i64, top: i64) -> Ports {
    let (_, height) = size(tree);
    match tree {
        ProcessTree::Tau => None,
        ProcessTree::Activity { label } => {
            let node = diagram.node(Shape::Task, Some(label.clone()), x, top);
            Some((node, node))
        }
        ProcessTree::Sequence { children } => {
            let mut ports: Option<(usize, usize)> = None;
            let mut cursor = x;
            for child in children {
                let (w, h) = size(child);
                if w == 0 {
                    continue;
                }
                let Some((entry, exit)) = draw(child, diagram, cursor, top + (height - h) / 2)
                else {
                    continue;
                };
                ports = Some(match ports {
                    None => (entry, exit),
                    Some((first, last)) => {
                        diagram.flow(last, entry, false);
                        (first, exit)
                    }
                });
                cursor += w + GAP_X;
            }
            ports
        }
        ProcessTree::Xor { children } | ProcessTree::Parallel { children } => {
            let shape = if matches!(tree, ProcessTree::Xor { .. }) {
                Shape::Xor
            } else {
                Shape::And
            };
            let (width, _) = size(tree);
            let middle = top + height / 2 - GATEWAY / 2;
            let split = diagram.node(shape, None, x, middle);
            let join = diagram.node(shape, None, x + width - GATEWAY, middle);
            let mut row = top;
            for child in children {
                let (_, h) = size(child);
                let ports = draw(child, diagram, x + GATEWAY + GAP_X, row);
                diagram.connect_through(split, ports, join);
                row += h.max(GATEWAY) + GAP_Y;
            }
            Some((split, join))
        }
        ProcessTree::Loop { body, redo } => {
            let (width, _) = size(tree);
            let (_, body_height) = size(body);
            let row = body_height.max(GATEWAY);
            let middle = top + row / 2 - GATEWAY / 2;
            let join = diagram.node(Shape::Xor, None, x, middle);
            let split = diagram.node(Shape::Xor, None, x + width - GATEWAY, middle);
            let ports = draw(
                body,
                diagram,
                x + GATEWAY + GAP_X,
                top + (row - body_height) / 2,
            );
            diagram.connect_through(join, ports, split);
            let mut below = top + row + GAP_Y;
            for child in redo {
                let (_, h) = size(child);
                match draw(child, diagram, x + GATEWAY + GAP_X, below) {
                    Some((entry, exit)) => {
                        diagram.flow(split, entry, true);
                        diagram.flow(exit, join, true);
                    }
                    None => diagram.flow(split, join, true),
                }
                below += h.max(GATEWAY / 2) + GAP_Y;
            }
            Some((join, split))
        }
    }
}

fn escape(text: &str) -> String {
    text.replace('&', "&amp;")
        .replace('<', "&lt;")
        .replace('>', "&gt;")
        .replace('"', "&quot;")
        .replace('\'', "&apos;")
}

impl BpmnModel {
    /// BPMN 2.0 XML with diagram layout for a discovered model; `documentation`
    /// maps a task label to text shown in the modeler (frequencies, durations).
    pub fn export(tree: &ProcessTree, documentation: &BTreeMap<String, String>) -> String {
        let mut diagram = Diagram::default();
        let (width, height) = size(tree);
        let (x0, top) = (100, 80);
        let middle = top + height.max(EVENT) / 2;
        let start = diagram.node(Shape::Start, None, x0, middle - EVENT / 2);
        let ports = draw(tree, &mut diagram, x0 + EVENT + GAP_X, top);
        let end_x = x0 + EVENT + GAP_X + width + if width > 0 { GAP_X } else { 0 };
        let end = diagram.node(Shape::End, None, end_x, middle - EVENT / 2);
        diagram.connect_through(start, ports, end);

        let mut xml = String::from("<?xml version=\"1.0\" encoding=\"UTF-8\"?>\n");
        xml += "<bpmn:definitions xmlns:bpmn=\"http://www.omg.org/spec/BPMN/20100524/MODEL\" \
                xmlns:bpmndi=\"http://www.omg.org/spec/BPMN/20100524/DI\" \
                xmlns:dc=\"http://www.omg.org/spec/DD/20100524/DC\" \
                xmlns:di=\"http://www.omg.org/spec/DD/20100524/DI\" \
                id=\"Definitions_1\" targetNamespace=\"http://bpmn.io/schema/bpmn\" \
                exporter=\"Software Factory process mining\" exporterVersion=\"1\">\n";
        xml += "  <bpmn:process id=\"Process_1\" isExecutable=\"false\">\n";
        for node in &diagram.nodes {
            let name = node
                .name
                .as_deref()
                .map(|n| format!(" name=\"{}\"", escape(n)))
                .unwrap_or_default();
            let tag = match node.shape {
                Shape::Start => "startEvent",
                Shape::End => "endEvent",
                Shape::Task => "task",
                Shape::Xor => "exclusiveGateway",
                Shape::And => "parallelGateway",
            };
            match node.name.as_ref().and_then(|n| documentation.get(n)) {
                Some(text) => {
                    xml += &format!("    <bpmn:{tag} id=\"{}\"{name}>\n", node.id);
                    xml += &format!(
                        "      <bpmn:documentation>{}</bpmn:documentation>\n",
                        escape(text)
                    );
                    xml += &format!("    </bpmn:{tag}>\n");
                }
                None => xml += &format!("    <bpmn:{tag} id=\"{}\"{name} />\n", node.id),
            }
        }
        for (id, from, to, _) in &diagram.flows {
            let (source, target) = (&diagram.nodes[*from].id, &diagram.nodes[*to].id);
            xml += &format!(
                "    <bpmn:sequenceFlow id=\"{id}\" sourceRef=\"{source}\" targetRef=\"{target}\" />\n"
            );
        }
        xml += "  </bpmn:process>\n";
        xml += "  <bpmndi:BPMNDiagram id=\"BPMNDiagram_1\">\n    <bpmndi:BPMNPlane id=\"BPMNPlane_1\" bpmnElement=\"Process_1\">\n";
        for node in &diagram.nodes {
            let marker = if matches!(node.shape, Shape::Xor) {
                " isMarkerVisible=\"true\""
            } else {
                ""
            };
            xml += &format!(
                "      <bpmndi:BPMNShape id=\"{0}_di\" bpmnElement=\"{0}\"{marker}>\n        <dc:Bounds x=\"{1}\" y=\"{2}\" width=\"{3}\" height=\"{4}\" />\n      </bpmndi:BPMNShape>\n",
                node.id, node.x, node.y, node.w, node.h
            );
        }
        for (id, from, to, backward) in &diagram.flows {
            let (a, b) = (&diagram.nodes[*from], &diagram.nodes[*to]);
            let points: Vec<(i64, i64)> = if *backward {
                // down from the source, along below, up into the target
                let below = a.y.max(b.y) + a.h.max(b.h) + GAP_Y / 2;
                let (ax, bx) = (a.x + a.w / 2, b.x + b.w / 2);
                if a.y + a.h < b.y || b.y + b.h < a.y {
                    vec![
                        (ax, a.y + a.h / 2),
                        (bx.max(ax), a.y + a.h / 2),
                        (bx, b.y + b.h / 2),
                    ]
                } else {
                    vec![(ax, a.y + a.h), (ax, below), (bx, below), (bx, b.y + b.h)]
                }
            } else {
                let (sx, sy) = (a.x + a.w, a.y + a.h / 2);
                let (tx, ty) = (b.x, b.y + b.h / 2);
                if sy == ty {
                    vec![(sx, sy), (tx, ty)]
                } else {
                    let mid = (sx + tx) / 2;
                    vec![(sx, sy), (mid, sy), (mid, ty), (tx, ty)]
                }
            };
            xml += &format!("      <bpmndi:BPMNEdge id=\"{id}_di\" bpmnElement=\"{id}\">\n");
            for (x, y) in points {
                xml += &format!("        <di:waypoint x=\"{x}\" y=\"{y}\" />\n");
            }
            xml += "      </bpmndi:BPMNEdge>\n";
        }
        xml += "    </bpmndi:BPMNPlane>\n  </bpmndi:BPMNDiagram>\n</bpmn:definitions>\n";
        xml
    }
}
