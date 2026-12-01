use crate::{
    model::*,
    state::*,
    step_plan::{Edge, StepPlan},
};

#[derive(Clone, Copy)]
pub(crate) enum Place {
    Belt,
    Box(usize),
    Stock(usize),
    Output,
    Warehouse,
}
impl Place {
    fn cell(self, u: &Id) -> Option<Cell> {
        let slot = match self {
            Self::Belt => Slot::Grid(0),
            Self::Box(i) => Slot::Grid(i),
            Self::Stock(i) => Slot::Stock(i),
            Self::Output => Slot::Output,
            Self::Warehouse => return None,
        };
        Some(Cell(*u, slot))
    }
}
impl State {
    pub fn source(&self, e: &Edge) -> Option<(Item, Place)> {
        match &self.units[e.src].1.body {
            Body::Transport { load, .. } => load
                .as_ref()
                .filter(|l| l.stopped == 8)
                .map(|l| (l.item, Place::Belt)),
            Body::Facility { device, .. } => match device {
                Facility::Box(b) => b
                    .slots
                    .iter()
                    .enumerate()
                    .find_map(|(i, s)| s.map(|(x, _)| (x, Place::Box(i)))),
                Facility::Machine(m) => m.output.map(|(x, _)| (x, Place::Output)),
                Facility::Core(ports) => ports[e.outlet]
                    .filter(|x| self.warehouse[*x as usize] > 0)
                    .map(|x| (x, Place::Warehouse)),
                Facility::Pickup(port) => port
                    .filter(|x| self.warehouse[*x as usize] > 0)
                    .map(|x| (x, Place::Warehouse)),
            },
        }
    }
    pub fn destination(&self, u: usize, x: Item) -> Option<Place> {
        match &self.units[u].1.body {
            Body::Transport { load, device } => {
                if load.is_some() {
                    return None;
                }
                if let Transport::Gate(g) = device
                    && !g.accepts(x)
                {
                    return None;
                }
                Some(Place::Belt)
            }
            Body::Facility { device, .. } => match device {
                Facility::Box(b) => b
                    .slots
                    .iter()
                    .position(|s| s.is_none_or(|(item, n)| item == x && n < 50))
                    .map(Place::Box),
                Facility::Machine(m) => {
                    if let Some((i, (_, n))) = m
                        .stock
                        .iter()
                        .enumerate()
                        .find_map(|(i, s)| s.filter(|(y, _)| *y == x).map(|p| (i, p)))
                    {
                        (n < 50).then_some(Place::Stock(i))
                    } else {
                        m.stock.iter().position(Option::is_none).map(Place::Stock)
                    }
                }
                Facility::Pickup(_) => None,
                Facility::Core(_) => {
                    (self.warehouse[x as usize] < WAREHOUSE_CAP).then_some(Place::Warehouse)
                }
            },
        }
    }
    pub fn deposit(&mut self, u: usize, dst: Place, item: Item, from: Option<Cell>) {
        if matches!(dst, Place::Warehouse) {
            self.warehouse[item as usize] += 1;
            return;
        }
        match (dst, &mut self.units[u].1.body) {
            (Place::Belt, Body::Transport { load, device }) => {
                assert!(load.is_none());
                *load = Some(Load {
                    item,
                    stopped: 0,
                    from,
                });
                if let Transport::Gate(g) = device {
                    g.received()
                }
            }
            (
                Place::Box(i),
                Body::Facility {
                    device: Facility::Box(b),
                    ..
                },
            ) => add(&mut b.slots[i], item, 1),
            (
                Place::Stock(i),
                Body::Facility {
                    device: Facility::Machine(m),
                    ..
                },
            ) => add(&mut m.stock[i], item, 1),
            _ => unreachable!("destination must have been selected for this unit"),
        }
    }
    fn withdraw(&mut self, u: usize, src: Place, item: Item) {
        if matches!(src, Place::Warehouse) {
            let stored = &mut self.warehouse[item as usize];
            *stored = stored.checked_sub(1).expect("仓库里有这件货才会被取走");
            return;
        }
        match (src, &mut self.units[u].1.body) {
            (Place::Belt, Body::Transport { load, .. }) => *load = None,
            (
                Place::Box(i),
                Body::Facility {
                    device: Facility::Box(b),
                    ..
                },
            ) => take(&mut b.slots[i], 1),
            (
                Place::Output,
                Body::Facility {
                    device: Facility::Machine(m),
                    ..
                },
            ) => take(&mut m.output, 1),
            _ => unreachable!("source must have been selected for this unit"),
        }
    }
    pub fn move_one(&mut self, e: &Edge) -> bool {
        let c = &e.channel;
        let Some((item, src)) = self.source(e) else {
            return false;
        };
        let Some(dst) = self.destination(e.dst, item) else {
            return false;
        };
        if let Body::Transport { load: Some(l), .. } = &self.units[e.src].1.body
            && let Some(from) = &l.from
            && dst.cell(&c.1).as_ref() == Some(from)
        {
            return false;
        }
        self.withdraw(e.src, src, item);
        self.deposit(e.dst, dst, item, src.cell(&c.0));
        match &mut self.units[e.src].1.body {
            Body::Transport {
                device: Transport::Split(last),
                ..
            } => *last = Some(*c),
            Body::Transport {
                device: Transport::Plain | Transport::Gate(_),
                ..
            } => {}
            Body::Facility { moved, .. } => {
                if !e.to_merger {
                    moved.retain(|ch| ch != c);
                    moved.push(*c);
                }
            }
        }
        if let Some(i) = e.input {
            self.units[e.dst].1.last_index = i
        }
        true
    }
    // Belt-to-belt moves never change polling state. A newly deposited load
    // starts at zero, so the only edge a success can enable is the predecessor
    // of its vacated cell. Each original load can move at most once.
    fn move_belt(&mut self, e: &Edge) -> bool {
        let Body::Transport { load: Some(l), .. } = &self.units[e.src].1.body else {
            return false;
        };
        if l.stopped != 8 || l.from == Some(Cell(e.channel.1, Slot::Grid(0))) {
            return false;
        }
        let item = l.item;
        let Body::Transport { load, .. } = &mut self.units[e.dst].1.body else {
            unreachable!("belt")
        };
        if load.is_some() {
            return false;
        }
        *load = Some(Load {
            item,
            stopped: 0,
            from: Some(Cell(e.channel.0, Slot::Grid(0))),
        });
        let Body::Transport { load, .. } = &mut self.units[e.src].1.body else {
            unreachable!("belt")
        };
        *load = None;
        true
    }
    pub(super) fn fill_upstream(&mut self, t: &StepPlan, mut hole: usize) {
        while let Some(i) = t.predecessor[hole] {
            let e = &t.belts[i];
            if !self.move_belt(e) {
                break;
            }
            hole = e.src;
        }
    }
    pub(super) fn settle(&mut self, t: &StepPlan) {
        if t.linear_belts {
            for e in &t.belts {
                if self.move_belt(e) {
                    self.fill_upstream(t, e.src);
                }
            }
        } else {
            // Historical replay also accepts over-port networks with competing
            // belt edges. Their winners are defined by the original pass order.
            loop {
                let mut moved = false;
                for e in &t.belts {
                    moved |= self.move_belt(e);
                }
                if !moved {
                    break;
                }
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::topology::{History, Tables};
    use serde_json::json;

    #[test]
    fn belt_closure_matches_history_order_passes() {
        let mut seed = 345987u64;
        let mut next = || {
            seed ^= seed << 13;
            seed ^= seed >> 7;
            seed ^= seed << 17;
            seed
        };
        for shape in 0..6 {
            let n = 64;
            let mut events: Vec<_> = (0..n).map(|u| Event::Build(u, Kind::传送带)).collect();
            let mut edges: Vec<_> = (1..n).map(|u| Channel(u - 1, u)).collect();
            if shape % 3 == 1 {
                edges.push(Channel(n - 1, 0));
            }
            if shape % 3 == 2 {
                edges.extend([Channel(0, 2), Channel(4, 1)]);
            }
            if shape >= 3 {
                edges.reverse();
            }
            events.extend(edges.into_iter().map(Event::Connect));
            let h = History::read(&events).unwrap();
            let tables = Tables::build(&h, |_, _| None, |_| Ok(())).unwrap();
            let keep = CounterPolicy {
                count: Counter::保留,
                quotas: Counter::保留,
            };
            let p = Parameters {
                powered: vec![],
                ports: vec![],
                transfer_after: vec![],
                on_change: keep,
                on_offline: keep,
            };
            let plan = StepPlan::new(&tables, &p);
            let empty = State::load(&json!({}), &tables).unwrap();
            for trial in 0..128 {
                let mut a = empty.clone();
                for (u, unit) in &mut a.units {
                    let Body::Transport { load, .. } = &mut unit.body else {
                        unreachable!()
                    };
                    if trial == 0 && *u != n - 1 || trial > 0 && next() % 4 != 0 {
                        *load = Some(Load {
                            item: ITEMS[*u as usize % ITEMS.len()],
                            stopped: if trial > 0 && next() % 4 == 0 { 7 } else { 8 },
                            from: (trial > 0 && next() % 5 == 0)
                                .then_some(Cell((*u + 1) % n, Slot::Grid(0))),
                        });
                    }
                }
                let mut b = a.clone();
                a.settle(&plan);
                loop {
                    let mut moved = false;
                    for e in &plan.belts {
                        moved |= b.move_one(e);
                    }
                    if !moved {
                        break;
                    }
                }
                assert!(a == b, "shape={shape} trial={trial}");
            }
        }
    }
}
