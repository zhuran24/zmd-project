//! Static field geometry. The only inputs to the step model are ordinary events,
//! powered unit ids and outlet numbers.
mod empty_rect;
mod geometry;
pub use empty_rect::EmptyRect;
pub use geometry::{CorePortOrder, Dir, GridPos, MachineKind, Parallel, Placement, PlacementKind};
use geometry::{Port, SIDE};

use crate::{Channel, Event, Id, Kind, Res};
use std::collections::{BTreeMap, BTreeSet};

struct Piece {
    placement: Placement,
    ports: Vec<Port>,
    units: Vec<(Id, Kind)>,
}

impl Piece {
    fn is_belt(&self) -> bool {
        matches!(self.placement.kind, PlacementKind::传送带(..))
    }
    fn transport(&self) -> bool {
        self.units.iter().any(|(_, kind)| kind.transport())
    }

    // Rectangles are disjoint and a given edge has at most one port of each polarity.
    fn contact<'a>(&self, port: Port, others: &[&'a Self]) -> Option<(&'a Self, Channel)> {
        let mut found = None;
        for &other in others {
            if self.placement.id == other.placement.id || !(self.transport() || other.transport()) {
                continue;
            }
            for &peer in &other.ports {
                if let Some(channel) = port.channel(peer) {
                    assert!(found.is_none(), "合法场地的一个端口只能有一个正对端口");
                    found = Some((other, channel));
                }
            }
        }
        found
    }

    // Only the old field participates. A gap has no old end channel.
    fn reconnect(&self, built: &[&Self], downstream: bool) -> Option<Channel> {
        // A belt has exactly two ports, input then output.
        let side = usize::from(downstream);
        let (mut belt, _) = self.contact(self.ports[side], built)?;
        if !belt.is_belt() {
            return None;
        }
        for _ in 0..built.len() {
            let (next, ch) = belt.contact(belt.ports[side], built)?;
            if !next.is_belt() {
                return Some(ch);
            }
            belt = next;
        }
        unreachable!("带链起于正对新摆件的端口，每格带只有一进一出，不能绕回已走的带")
    }
}

/// A checked collection of placements.
pub struct Site {
    pieces: BTreeMap<Id, Piece>,
    core: Option<Parallel>,
    powered: Vec<Id>,
    outlets: Vec<(Channel, usize)>,
}

impl Site {
    pub fn new(placements: Vec<Placement>) -> Res<Self> {
        let checked = placements
            .into_iter()
            .map(|p| Ok((p, p.kind.last_id(p.id)?)))
            .collect::<Res<Vec<_>>>()?;
        Self::build(checked)
    }

    // Each placement carries its checked inclusive last id, including pylons.
    pub(crate) fn build(placements: Vec<(Placement, Id)>) -> Res<Self> {
        use PlacementKind::*;
        let mut cells = BTreeSet::new();
        let mut ids = BTreeSet::new();
        let mut core = None;
        let mut pieces = BTreeMap::new();
        for (p, last) in placements {
            assert!(
                p.kind.last_id(p.id) == Ok(last),
                "调用的人要先用 last_id 查过号段"
            );
            let (w, h) = p.kind.size();
            let (x, y) = (p.pos.i(), p.pos.j());
            if x + w > SIDE || y + h > SIDE {
                return Err(format!("摆件 {} 的矩形越界", p.id));
            }
            if matches!(p.kind, 传送带(a, b) if a == b) {
                return Err(format!("传送带 {} 的进出同边", p.id));
            }
            if let 仓库取货口(d) = p.kind {
                let touches = match d {
                    Dir::上 => y + h == SIDE,
                    Dir::右 => x == 0,
                    Dir::下 => y == 0,
                    Dir::左 => x + w == SIDE,
                };
                if !touches {
                    return Err(format!("仓库取货口 {} 未贴边", p.id));
                }
            }
            if let 协议核心(axis) = p.kind
                && core.replace(axis).is_some()
            {
                return Err("协议核心超过一个".into());
            }
            let units = p.kind.unit_kind().map_or_else(Vec::new, |kind| {
                (p.id..=last).map(|id| (id, kind)).collect()
            });
            let ports = p.ports();
            for id in p.id..=last {
                if !ids.insert(id) {
                    return Err(format!("编号 {id} 重用"));
                }
            }
            for i in x..x + w {
                for j in y..y + h {
                    if !cells.insert((i, j)) {
                        return Err(format!("占格 ({i},{j}) 重叠"));
                    }
                }
            }
            pieces.insert(
                p.id,
                Piece {
                    placement: p,
                    ports,
                    units,
                },
            );
        }

        let all: Vec<_> = pieces.values().collect();
        let mut powered = Vec::new();
        let mut outlets = Vec::new();
        for &piece in &all {
            let p = piece.placement;
            if matches!(p.kind, 制造(..) | 协议储存箱(_)) {
                let (w, h) = p.kind.size();
                let (x, y) = (i16::from(p.pos.i()), i16::from(p.pos.j()));
                let in_range = all.iter().any(|q| {
                    let pos = q.placement.pos;
                    let (i, j) = (i16::from(pos.i()), i16::from(pos.j()));
                    q.placement.kind == 供电桩
                        && x <= i + 6
                        && x + i16::from(w) > i - 5
                        && y <= j + 6
                        && y + i16::from(h) > j - 5
                });
                if in_range {
                    powered.push(piece.units[0].0);
                }
            }
            for &port in &piece.ports {
                if let Some(n) = port.outlet_number(p.kind)
                    && let Some((_, ch)) = piece.contact(port, &all)
                {
                    outlets.push((ch, n));
                }
            }
        }
        outlets.sort_by_key(|&(ch, _)| ch);
        Ok(Self {
            pieces,
            core,
            powered,
            outlets,
        })
    }

    pub fn powered(&self) -> &[Id] {
        &self.powered
    }
    pub fn ports(&self) -> &[(Channel, usize)] {
        &self.outlets
    }

    fn check_order(&self, ids: impl Iterator<Item = Id>) -> Res<()> {
        let mut seen = BTreeSet::new();
        for id in ids {
            if !self.pieces.contains_key(&id) {
                return Err(format!("未知的摆件号 {id}"));
            }
            if !seen.insert(id) {
                return Err(format!("重复的摆件号 {id}"));
            }
        }
        if seen.len() != self.pieces.len() {
            return Err("施工先后缺少摆件".into());
        }
        Ok(())
    }

    /// Generate events from an empty field in this exact permutation.
    pub fn history(&self, order: &[Id], core_order: &CorePortOrder) -> Res<Vec<Event>> {
        self.check_order(order.iter().copied())?;
        core_order.check(self.core)?;
        let mut events = Vec::new();
        let mut built = Vec::new();
        for id in order {
            let piece = &self.pieces[id];
            events.extend(piece.units.iter().map(|&(u, k)| Event::Build(u, k)));
            let mut ports: Vec<_> = piece.ports.iter().collect();
            if matches!(piece.placement.kind, PlacementKind::协议核心(_)) {
                ports.sort_by_key(|p| (p.output, core_order.rank(p), p.dir, p.offset));
            }
            for port in ports {
                if let Some((_, ch)) = piece.contact(*port, &built) {
                    events.push(Event::Connect(ch));
                }
            }
            if piece.is_belt() {
                for downstream in [false, true] {
                    if let Some(ch) = piece.reconnect(&built, downstream) {
                        events.push(Event::Reconnect(ch));
                    }
                }
            }
            built.push(piece);
        }
        Ok(events)
    }

    pub fn check_problem(&self) -> Res<()> {
        if self.core.is_none() {
            return Err("正式场地需要一个协议核心".into());
        }
        // build already checked the edge opposite the outlet touches the boundary.
        for p in self.pieces.values() {
            if matches!(
                p.placement.kind,
                PlacementKind::仓库取货口(Dir::下 | Dir::左)
            ) {
                return Err(format!(
                    "正式场地取货口 {} 只可贴左或下边界",
                    p.placement.id
                ));
            }
        }
        Ok(())
    }

    pub fn check_blueprints(&self, batches: &[Vec<Id>]) -> Res<()> {
        self.check_order(batches.iter().flatten().copied())?;
        let mut available = Vec::new();
        for batch in batches {
            let mut belt_seen = false;
            let (mut left, mut top, mut right, mut bottom) = (SIDE, SIDE, 0, 0);
            for id in batch {
                let p = &self.pieces[id];
                if p.is_belt() {
                    belt_seen = true;
                } else if belt_seen {
                    return Err(format!("蓝图中的非带摆件 {id} 排在带后"));
                }
                let pos = p.placement.pos;
                let (w, h) = p.placement.kind.size();
                left = left.min(pos.i());
                top = top.min(pos.j());
                right = right.max(pos.i() + w);
                bottom = bottom.max(pos.j() + h);
                if right - left > 50 || bottom - top > 50 {
                    return Err("蓝图外接框超过 50×50".into());
                }
                available.push(p);
            }
            for id in batch {
                let p = self.pieces[id].placement;
                if matches!(p.kind, PlacementKind::物品准入口(_))
                    && !available.iter().any(|q| {
                        q.placement.id != p.id
                            && q.ports
                                .iter()
                                .any(|port| port.cell.neighbor(port.dir) == Some(p.pos))
                    })
                {
                    return Err(format!("蓝图中的准入口 {id} 没有正对该格的端口"));
                }
            }
        }
        Ok(())
    }
}
