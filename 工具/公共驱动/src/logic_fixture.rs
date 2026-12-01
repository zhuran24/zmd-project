//! Logical netlist adapter from the frozen long217 fixture.
//! Its panic locations are part of the command's stderr on invalid input.
#![allow(clippy::explicit_counter_loop)] // Keep the fixture's checked ID increment.

use endfield_sim::{
    Action, Channel, Counter, CounterPolicy, Event, Id, Item, Kind, LegalBase, Parameters,
};
use serde_json::{Value, from_value, json};
use std::collections::{BTreeMap, VecDeque};

pub const CAP: usize = 80_000;
pub const ORES: [Item; 2] = [Item::源矿, Item::蓝铁矿];
pub const PRODUCTS: [Item; 2] = [Item::高容谷地电池, Item::精选荞愈胶囊];

fn parse<T>(encoded_value: &Value, from_value: fn(Value) -> serde_json::Result<T>) -> T {
    from_value(encoded_value.clone()).unwrap()
}

pub fn logical(doc: &Value) -> Fixture {
    let mut events = Vec::new();
    let mut ids = BTreeMap::new();
    let mut powered = Vec::new();
    let mut transfer_after = Vec::new();
    let mut terminals = Vec::new();
    let mut kinds = BTreeMap::new();
    for (name, kind) in doc["units"].as_object().unwrap() {
        let id = ids.len() as Id + 1;
        let kind: Kind = parse(kind, from_value);
        ids.insert(name.as_str(), id);
        kinds.insert(id, kind);
        events.push(Event::Build(id, kind));
        if kind.stock_slots() > 0 || kind == Kind::协议储存箱 {
            powered.push(id);
        }
        if kind == Kind::协议储存箱 {
            transfer_after.push((id, 0));
        }
        if matches!(kind, Kind::封装机 | Kind::灌装机) {
            terminals.push(id);
        }
    }
    assert_eq!(powered.len(), 219);
    let targets: Vec<_> = doc["ore_opening"]
        .as_array()
        .unwrap()
        .iter()
        .map(|r| {
            (
                ids[r[0].as_str().unwrap()],
                parse::<usize>(&r[1], from_value),
                parse::<Item>(&r[2], from_value),
            )
        })
        .collect();
    let mut pending = BTreeMap::<Id, VecDeque<usize>>::new();
    for (id, outlet, _) in &targets {
        pending.entry(*id).or_default().push_back(*outlet);
    }
    let mut pickup_ports = Vec::new();
    let mut next = ids.len() as Id + 1;
    for r in doc["links"].as_array().unwrap() {
        let source = ids[r[0].as_str().unwrap()];
        let dest = ids[r[1].as_str().unwrap()];
        events.push(Event::Build(next, Kind::传送带));
        let entry = Channel(source, next);
        events.extend([Event::Connect(entry), Event::Connect(Channel(next, dest))]);
        if let Some(q) = pending.get_mut(&source) {
            pickup_ports.push((entry, q.pop_front().unwrap()));
        }
        next += 1;
    }
    assert!(pending.values().all(VecDeque::is_empty));
    for r in doc["direct"].as_array().unwrap() {
        let source = ids[r[0].as_str().unwrap()];
        let dest = ids[r[1].as_str().unwrap()];
        assert!(kinds[&source].transport() || kinds[&dest].transport());
        events.push(Event::Connect(Channel(source, dest)));
    }
    pickup_ports.sort();
    let policy = CounterPolicy {
        count: Counter::保留,
        quotas: Counter::保留,
    };
    let mut base = LegalBase::new(
        &events,
        Parameters {
            ports: pickup_ports.clone(),
            powered,
            transfer_after,
            on_change: policy,
            on_offline: policy,
        },
        &json!({}),
    )
    .unwrap();
    for &(id, outlet, item) in &targets {
        base.apply(&Action::Target(id, outlet, Some(item))).unwrap();
    }
    for r in doc["seed_opening"].as_array().unwrap() {
        base.apply(&Action::Put(
            ids[r[0].as_str().unwrap()],
            parse(&r[1], from_value),
            parse(&r[2], from_value),
        ))
        .unwrap();
    }
    for r in doc["filters"].as_array().unwrap() {
        base.apply(&Action::SetGate(
            ids[r[0].as_str().unwrap()],
            Some(parse(&r[1], from_value)),
            None,
            None,
        ))
        .unwrap();
    }
    Fixture {
        base,
        terminals,
        product_pickups: targets.iter().any(|(_, _, item)| PRODUCTS.contains(item)),
    }
}
#[inline]
pub fn step(base: &mut LegalBase) {
    base.step();
    for x in ORES {
        if let used @ 1.. = CAP - base.warehouse(x) {
            base.apply(&Action::Store(x, used)).unwrap();
        }
    }
}

pub struct Fixture {
    pub base: LegalBase,
    pub terminals: Vec<Id>,
    pub product_pickups: bool,
}
