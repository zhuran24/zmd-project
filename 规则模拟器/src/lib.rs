//! Reference simulator. LegalBase is the solver entry point.
//! The v1 historical replay interface lives in oracle.
mod action;
mod json;
mod model;
mod movement;
pub mod oracle;
pub mod probe;
pub mod site;
mod site_input;
pub mod sketch;
mod snapshot;
mod state;
mod step;
mod topology;

pub use action::Action;
pub use model::{Cell, Channel, Counter, CounterPolicy, Event, Id, Item, Kind, Parameters, Slot};
pub type Res<T> = Result<T, String>;
use action::Simulation;
use serde_json::Value;
use std::collections::BTreeSet;
use topology::{History, Tables};

/// Dispatch a v1 document to the field or historical replay format.
pub fn run_script(input: &str, out: &mut impl std::io::Write) -> Res<()> {
    let v = json::parse(input)?;
    if v.get("施工").is_some() {
        return writeln!(out, "{}", sketch::static_drawing(&v)?).map_err(|e| e.to_string());
    }
    match (v.get("段"), v.get("场地")) {
        (Some(_), None) => oracle::OracleRunner::run_document(&v, out),
        (None, Some(_)) => site_input::run(&v, out),
        (None, None) | (Some(_), Some(_)) => Err("顶层须且只能有段、场地中的一键".into()),
    }
}

/// A base with a compliant event history, port limits at every prefix, and a
/// route to a terminal for every connected transport unit except bridge cells
/// unreachable from facilities or initial cargo.
#[derive(Clone)]
pub struct LegalBase(Simulation);
impl LegalBase {
    fn tables(h: &History) -> Res<(Tables, BTreeSet<Id>)> {
        let bridges = h.check_legal()?;
        let tables = Tables::build(
            h,
            |_, _| None,
            |cs| {
                if cs
                    .iter()
                    .all(|Channel(a, b)| bridges.contains(a) && bridges.contains(b))
                {
                    Ok(())
                } else {
                    Err(format!("合法基地的通道组没有级别 {cs:?}"))
                }
            },
        )?;
        Ok((tables, bridges))
    }
    pub fn new(events: &[Event], params: Parameters, snapshot: &Value) -> Res<Self> {
        let mut bridges = BTreeSet::new();
        let base = Self(Simulation::new(events.to_vec(), params, snapshot, |h| {
            let (tables, without_terminal) = Self::tables(h)?;
            bridges = without_terminal;
            Ok(tables)
        })?);
        if !bridges.is_empty() {
            let loaded = base.0.state.units.iter().filter_map(|(&id, unit)| {
                matches!(unit.body, state::Body::Transport { load: Some(_), .. }).then_some(id)
            });
            if !base
                .0
                .tables
                .layout
                .reachable_from(loaded)
                .is_disjoint(&bridges)
            {
                return Err("初态的运输格货物可达没有末端的桥接器格".into());
            }
        }
        base.check_rate_limit(None)?;
        Ok(base)
    }
    // Enabling (or updating) a gate counts it once at its proposed rate.
    fn check_rate_limit(&self, enabling: Option<Id>) -> Res<()> {
        let active = self
            .0
            .state
            .units
            .iter()
            .filter(|(id, unit)| {
                if let state::Body::Transport {
                    device: state::Transport::Gate(g),
                    ..
                } = &unit.body
                {
                    Some(**id) == enabling
                        || matches!(g.filter, state::Filter::Item { rate: Some(_), .. })
                } else {
                    false
                }
            })
            .count();
        if active > 50 {
            return Err("开启每5tick上限的物品准入口超过 50 个".into());
        }
        Ok(())
    }
    pub fn step(&mut self) {
        self.0
            .state
            .step(&self.0.tables, &self.0.params, &step::Twice)
    }
    pub fn apply(&mut self, action: &Action) -> Res<()> {
        if let Action::SetGate(id, _, _, Some(_)) = action {
            self.check_rate_limit(Some(*id))?;
        }
        // Offline preserves the network, so initial cargo still cannot reach these bridges.
        self.0
            .apply(action, |h| Self::tables(h).map(|(tables, _)| tables))
    }
    /// Current event order, including a successfully applied offline rebuild.
    pub fn history(&self) -> &[Event] {
        &self.0.events
    }
    pub fn snapshot(&self) -> Value {
        self.0.state.snapshot()
    }
    /// Current stock of one item, without exporting a snapshot.
    pub fn warehouse(&self, item: Item) -> usize {
        self.0.state.warehouse[item as usize]
    }
    /// Compare the resident state of two cursors with the same tables and parameters.
    /// Callers may exclude selected inventory counts when proving a bounded stock drift.
    pub fn same_runtime_state(&self, other: &Self, ignored_warehouse: &[Item]) -> bool {
        let a = &self.0.state;
        let b = &other.0.state;
        if ignored_warehouse.is_empty() {
            return a == b;
        }
        a.warehouse
            .iter()
            .zip(&b.warehouse)
            .enumerate()
            .all(|(i, (a, b))| a == b || ignored_warehouse.iter().any(|&x| x as usize == i))
            && a.units == b.units
    }
    /// An offline rebuild with these events would leave both the tables and state unchanged.
    pub fn offline_is_noop(&self, events: &[Event]) -> bool {
        let policy = self.0.params.on_offline;
        policy.count == Counter::保留 && policy.quotas == Counter::保留 && self.history() == events
    }
    /// Compare the `货` and `制造中` snapshot fields of cursors on the same layout.
    pub fn same_cargo_and_batches(&self, other: &Self) -> bool {
        use state::{Body, Facility};

        let a = &self.0.state.units;
        let b = &other.0.state.units;
        a.len() == b.len()
            && a.iter().zip(b).all(|((id_a, a), (id_b, b))| {
                id_a == id_b
                    && match (&a.body, &b.body) {
                        (Body::Transport { load: a, .. }, Body::Transport { load: b, .. }) => {
                            a.as_ref().map(|load| load.item) == b.as_ref().map(|load| load.item)
                        }
                        (Body::Facility { device: a, .. }, Body::Facility { device: b, .. }) => {
                            match (a, b) {
                                (Facility::Machine(a), Facility::Machine(b)) => {
                                    a.stock == b.stock && a.output == b.output && a.batch == b.batch
                                }
                                (Facility::Box(a), Facility::Box(b)) => a.slots == b.slots,
                                (Facility::Core(_), Facility::Core(_))
                                | (Facility::Pickup(_), Facility::Pickup(_)) => true,
                                _ => false,
                            }
                        }
                        _ => false,
                    }
            })
    }
}

/// Render a construction list after its demonstration or an explicit number of steps.
pub fn sketch_state(input: &str, steps: Option<u64>) -> Res<Value> {
    let mut plan = sketch::assemble(&json::parse(input)?)?;
    match steps {
        Some(n) => {
            for _ in 0..n {
                plan.base.step()
            }
        }
        None => plan.play_demo()?,
    }
    plan.drawing(true)
}
