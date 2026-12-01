//! Resolve external unit IDs, input positions and immutable policies once.
//! Indices are in ID order, so they remain valid across an offline reorder.
use crate::{
    model::*,
    topology::{ElementGroup, ExitGroup, Tables},
};
use std::collections::BTreeMap;

#[derive(Clone, Copy)]
pub(crate) struct Edge {
    pub channel: Channel,
    pub src: usize,
    pub dst: usize,
    pub outlet: usize,
    pub input: Option<usize>,
    pub merger: Option<usize>,
    pub to_merger: bool,
}
pub(crate) struct Element {
    pub unit: usize,
    pub split: bool,
    pub edges: Vec<Edge>,
}
pub(crate) struct FacilityPlan {
    pub unit: usize,
    pub groups: Vec<(ExitGroup, Vec<Edge>)>,
    pub transfer: Option<usize>,
}
pub(crate) struct StepPlan {
    pub belts: Vec<Edge>,
    pub predecessor: Vec<Option<usize>>,
    pub linear_belts: bool,
    pub elements: Vec<Element>,
    pub facilities: Vec<FacilityPlan>,
    pub mergers: Vec<(usize, Vec<Edge>)>,
    pub inputs: Vec<Vec<Channel>>,
    pub powered: Vec<bool>,
    pub machines: Vec<usize>,
}
impl StepPlan {
    pub fn new(t: &Tables, p: &Parameters) -> Self {
        // inputs is keyed by every built unit, including isolated facilities.
        let index: BTreeMap<_, _> = t
            .inputs
            .keys()
            .enumerate()
            .map(|(i, id)| (*id, i))
            .collect();
        let powered = index
            .keys()
            .map(|u| p.powered.binary_search(u).is_ok())
            .collect();
        let inputs = t.inputs.values().cloned().collect();
        let mergers: Vec<_> = t
            .layout
            .built
            .iter()
            .filter(|p| p.1 == Kind::汇流器)
            .map(|p| p.0)
            .collect();
        let decisions: BTreeMap<_, _> = mergers.iter().enumerate().map(|(i, u)| (*u, i)).collect();
        let outlets: BTreeMap<_, _> = p.ports.iter().copied().collect();
        let edge = |c: &Channel| {
            let to_merger = decisions.get(&c.1).copied();
            Edge {
                channel: *c,
                src: index[&c.0],
                dst: index[&c.1],
                outlet: outlets.get(c).copied().unwrap_or(0),
                input: t.inputs[&c.1].iter().position(|ch| ch == c),
                merger: to_merger.filter(|_| t.layout.kind(&c.0) != Kind::分流器),
                to_merger: to_merger.is_some(),
            }
        };
        let belts: Vec<_> = t.belts.iter().map(edge).collect();
        let mut predecessor = vec![None; index.len()];
        let mut has_successor = vec![false; index.len()];
        let mut linear_belts = true;
        for (i, c) in belts.iter().enumerate() {
            linear_belts &= predecessor[c.dst].replace(i).is_none() && !has_successor[c.src];
            has_successor[c.src] = true;
        }
        let elements = t
            .elements
            .iter()
            .map(|(g, cs)| {
                let (id, split) = match g {
                    ElementGroup::Split(u) => (u, true),
                    ElementGroup::Into(u) => (u, false),
                };
                Element {
                    unit: index[id],
                    split,
                    edges: cs.iter().map(edge).collect(),
                }
            })
            .collect();
        let transfers: BTreeMap<_, _> = p.transfer_after.iter().copied().collect();
        let facilities = t
            .facilities
            .iter()
            .map(|(u, gs)| FacilityPlan {
                unit: index[u],
                transfer: transfers.get(u).map(|k| (*k).min(gs.len())),
                groups: gs
                    .iter()
                    .map(|(g, cs)| (*g, cs.iter().map(edge).collect()))
                    .collect(),
            })
            .collect();
        let machines = t
            .facilities
            .iter()
            .filter(|(u, _)| t.layout.kind(u).stock_slots() > 0)
            .map(|(u, _)| index[u])
            .collect();
        let mergers = mergers
            .iter()
            .map(|id| (index[id], t.inputs[id].iter().map(edge).collect()))
            .collect();
        Self {
            belts,
            predecessor,
            linear_belts,
            elements,
            facilities,
            mergers,
            inputs,
            powered,
            machines,
        }
    }
}
