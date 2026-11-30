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
use topology::{History, Tables};

/// Dispatch a v1 document to the field or historical replay format.
pub fn run_script(input: &str, out: &mut impl std::io::Write) -> Res<()> {
    let v = json::parse(input)?;
    if v.get("施工").is_some() {
        return writeln!(out, "{}", sketch::assemble(&v)?.drawing(false)?)
            .map_err(|e| e.to_string());
    }
    match (v.get("段"), v.get("场地")) {
        (Some(_), None) => oracle::OracleRunner::run_document(&v, out),
        (None, Some(_)) => site_input::run(&v, out),
        (None, None) | (Some(_), Some(_)) => Err("顶层须且只能有段、场地中的一键".into()),
    }
}

/// A base with a compliant event history, port limits at every prefix, and a
/// route to a terminal for every connected transport unit in the final layout.
#[derive(Clone)]
pub struct LegalBase(Simulation);
impl LegalBase {
    fn tables(h: &History) -> Res<Tables> {
        if !h.legal() {
            return Err("正式基地的历史端口数不合或现布局走不通".into());
        }
        Tables::build(
            h,
            |_, _| None,
            |cs| Err(format!("合法基地的通道组没有级别 {cs:?}")),
        )
    }
    pub fn new(events: &[Event], params: Parameters, snapshot: &Value) -> Res<Self> {
        let base = Self(Simulation::new(
            events.to_vec(),
            params,
            snapshot,
            Self::tables,
        )?);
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
        self.0.apply(action, Self::tables)
    }
    /// Current event order, including a successfully applied offline rebuild.
    pub fn history(&self) -> &[Event] {
        &self.0.events
    }
    pub fn snapshot(&self) -> Value {
        self.0.state.snapshot()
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
