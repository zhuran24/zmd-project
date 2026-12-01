use crate::{
    model::*,
    state::*,
    step_plan::{Edge, StepPlan},
    topology::ExitGroup,
};

#[derive(Clone, Copy)]
pub(crate) struct Selection {
    pub first: Option<Channel>,
    pub chosen: Option<Channel>,
}
pub(crate) trait MergerRule {
    fn accepts(&self, c: &Channel, initial: &Selection, current: &Selection) -> bool;
}
pub(crate) struct Twice;
impl MergerRule for Twice {
    fn accepts(&self, c: &Channel, _: &Selection, current: &Selection) -> bool {
        current.chosen == Some(*c)
    }
}

// Working buffers are outside State, so snapshots and cycle equality contain
// only rule state. Capacity survives subsequent steps and offline reorders.
#[derive(Default, Clone)]
pub(crate) struct Scratch {
    initial: Vec<Selection>,
    current: Vec<Selection>,
    exits: Vec<Edge>,
}
fn rotated(edges: &[Edge], offset: usize) -> impl Iterator<Item = &Edge> + Clone {
    let (a, b) = edges.split_at(offset);
    b.iter().chain(a)
}
impl State {
    fn selections(&self, t: &StepPlan, out: &mut Vec<Selection>) {
        out.clear();
        for (u, edges) in &t.mergers {
            let offset = if edges.is_empty() {
                0
            } else {
                self.units[*u].1.last_index + 1
            };
            let mut order = rotated(edges, offset);
            let first = order.clone().next().map(|e| e.channel);
            let chosen = order.find(|e| self.source(e).is_some()).map(|e| e.channel);
            out.push(Selection { first, chosen });
        }
    }
    #[inline]
    fn judge(&mut self, t: &StepPlan, c: &Edge, accept: &impl Fn(&Edge, usize) -> bool) {
        if c.merger.is_some_and(|i| !accept(c, i)) {
            return;
        }
        if self.move_one(c) {
            if t.linear_belts {
                self.fill_upstream(t, c.src);
            } else {
                self.settle(t);
            }
        }
    }
    fn elements(&mut self, t: &StepPlan, accept: &impl Fn(&Edge, usize) -> bool) {
        for g in &t.elements {
            if let [c] = g.edges.as_slice() {
                self.judge(t, c, accept);
                continue;
            }
            let unit = &self.units[g.unit].1;
            let last = if g.split {
                let Body::Transport {
                    device: Transport::Split(last),
                    ..
                } = &unit.body
                else {
                    unreachable!("split group")
                };
                *last
            } else {
                t.inputs[g.unit].get(unit.last_index).copied()
            };
            let offset = last
                .and_then(|c| g.edges.iter().position(|e| e.channel == c))
                .map_or(1, |i| i + 1);
            for c in rotated(&g.edges, offset) {
                self.judge(t, c, accept);
            }
        }
    }
    fn facility_groups(
        &mut self,
        t: &StepPlan,
        u: usize,
        groups: &[(ExitGroup, Vec<Edge>)],
        order: &mut Vec<Edge>,
        accept: &impl Fn(&Edge, usize) -> bool,
    ) {
        for (g, cs) in groups {
            match g {
                ExitGroup::Merger(_) => self.judge(t, &cs[0], accept),
                ExitGroup::Outputs(_) if cs.len() == 1 => {
                    // The destination is a transport cell. After the first
                    // success the fresh load cannot leave in this phase, even
                    // if a loaded snapshot repeats this channel in moved.
                    self.judge(t, &cs[0], accept);
                }
                ExitGroup::Outputs(_) => {
                    let Body::Facility { device, moved } = &self.units[u].1.body else {
                        unreachable!("exit group")
                    };
                    order.clear();
                    order.extend(cs.iter().filter(|c| !moved.contains(&c.channel)).copied());
                    if matches!(device, Facility::Machine(_))
                        && order.first().is_some_and(|c| c.channel == cs[0].channel)
                    {
                        order.rotate_left(1);
                    }
                    order.extend(
                        moved
                            .iter()
                            .filter_map(|c| cs.iter().find(|e| e.channel == *c))
                            .copied(),
                    );
                    for c in order.iter() {
                        self.judge(t, c, accept);
                    }
                }
            }
        }
    }
    fn transfer(&mut self, u: usize, powered: bool) {
        let Body::Facility {
            device: Facility::Box(b),
            ..
        } = &mut self.units[u].1.body
        else {
            unreachable!("transfer for a box")
        };
        if b.storage || !b.enabled || !powered || b.cooldown != 0 {
            return;
        }
        for s in &mut b.slots {
            if let Some((x, n)) = *s {
                let stored = &mut self.warehouse[x as usize];
                let room = WAREHOUSE_CAP
                    .checked_sub(*stored)
                    .expect("仓库件数不超过上限");
                let amount = n.min(room);
                *stored += amount;
                take(s, amount);
            }
        }
        b.cooldown = 40;
    }
    pub fn step(&mut self, t: &StepPlan, scratch: &mut Scratch, rule: &impl MergerRule) {
        self.settle(t);
        let Scratch {
            initial,
            current,
            exits,
        } = scratch;
        self.selections(t, initial);
        self.elements(t, &|c, i| {
            rule.accepts(&c.channel, &initial[i], &initial[i])
        });
        self.selections(t, current);
        let accept = |c: &Edge, i: usize| rule.accepts(&c.channel, &initial[i], &current[i]);
        for f in &t.facilities {
            if let Some(k) = f.transfer {
                let (before, after) = f.groups.split_at(k);
                self.facility_groups(t, f.unit, before, exits, &accept);
                self.transfer(f.unit, t.powered[f.unit]);
                self.facility_groups(t, f.unit, after, exits, &accept);
            } else {
                self.facility_groups(t, f.unit, &f.groups, exits, &accept);
            }
        }
        // Finish and start touch only the machine's own stock and batch.
        for &u in &t.machines {
            let Body::Facility {
                device: Facility::Machine(m),
                ..
            } = &mut self.units[u].1.body
            else {
                unreachable!("machine")
            };
            m.finish(t.powered[u]);
            m.start(t.powered[u]);
        }
        for (i, (_, unit)) in self.units.iter_mut().enumerate() {
            match &mut unit.body {
                Body::Transport { load, device } => {
                    if let Some(l) = load {
                        l.stopped = (l.stopped + 1).min(8);
                    }
                    if let Transport::Gate(g) = device {
                        for n in &mut g.quotas {
                            *n = n.saturating_sub(1);
                        }
                        g.quotas.retain(|n| *n != 0);
                        g.phase = (g.phase + 1) % 4;
                    }
                }
                Body::Facility {
                    device: Facility::Box(b),
                    ..
                } if t.powered[i] && b.enabled && !b.storage => {
                    b.cooldown = b.cooldown.saturating_sub(1);
                }
                Body::Facility {
                    device: Facility::Machine(m),
                    ..
                } if t.powered[i] && m.enabled => {
                    if let Batch::Running(_, n) = &mut m.batch {
                        *n = n.saturating_sub(1);
                    }
                }
                _ => {}
            }
        }
    }
}
