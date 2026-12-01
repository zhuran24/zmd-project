//! 历史、拓扑与级别、历史.立表。两类组分别进入各自的轮询阶段。
use crate::{Res, model::*};
use std::collections::{BTreeMap, BTreeSet};

#[derive(Clone)]
pub(crate) struct Layout {
    pub built: Vec<(Id, Kind)>,
    pub channels: Vec<Channel>,
    kinds: BTreeMap<Id, Kind>,
    incoming: BTreeMap<Id, Vec<Channel>>,
    outgoing: BTreeMap<Id, Vec<Channel>>,
}
#[derive(Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Debug)]
pub(crate) enum ElementGroup {
    Split(Id),
    Into(Id),
}
#[derive(Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Debug)]
pub(crate) enum ExitGroup {
    Outputs(Id),
    Merger(Channel),
}
#[derive(Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Debug)]
enum Group {
    Element(ElementGroup),
    Exit(ExitGroup),
}

mod history;
mod routes;
pub(crate) use history::History;
use routes::Routes;

impl Layout {
    fn new(built: Vec<(Id, Kind)>, channels: Vec<Channel>) -> Self {
        let mut incoming: BTreeMap<_, Vec<_>> = BTreeMap::new();
        let mut outgoing: BTreeMap<_, Vec<_>> = BTreeMap::new();
        for &c in &channels {
            incoming.entry(c.1).or_default().push(c);
            outgoing.entry(c.0).or_default().push(c);
        }
        Self {
            kinds: built.iter().copied().collect(),
            built,
            channels,
            incoming,
            outgoing,
        }
    }
    fn lookup(&self, u: &Id) -> Option<Kind> {
        self.kinds.get(u).copied()
    }
    pub fn kind(&self, u: &Id) -> Kind {
        self.kinds[u]
    }
    pub fn incoming(&self, u: &Id) -> &[Channel] {
        self.incoming.get(u).map_or(&[], Vec::as_slice)
    }
    pub fn outgoing(&self, u: &Id) -> &[Channel] {
        self.outgoing.get(u).map_or(&[], Vec::as_slice)
    }
    pub fn component(&self, mut fuel: usize, u: &Id) -> Option<Id> {
        let mut at = u;
        while fuel > 0 {
            let k = self.kind(at);
            if !k.transport() {
                return None;
            }
            if k == Kind::传送带
                && let Some(c) = self
                    .outgoing(at)
                    .into_iter()
                    .find(|c| self.kind(&c.1) == Kind::传送带)
            {
                at = &c.1;
                fuel -= 1;
            } else {
                return Some(*at);
            }
        }
        None
    }
    pub fn downstream(&self, e: &Id) -> Vec<Id> {
        self.outgoing(e)
            .iter()
            .filter_map(|c| self.component(self.built.len() + 1, &c.1))
            .collect()
    }
    pub fn same_network(&self, b: &Self) -> bool {
        self.built.len() == b.built.len()
            && self.built.iter().all(|unit| b.built.contains(unit))
            && self.channels.len() == b.channels.len()
            && self.channels.iter().all(|c| b.channels.contains(c))
    }
    pub fn reachable_from(&self, sources: impl Iterator<Item = Id>) -> BTreeSet<Id> {
        let mut pending: Vec<_> = sources.collect();
        let mut reached = BTreeSet::new();
        while let Some(u) = pending.pop() {
            if reached.insert(u) {
                pending.extend(self.outgoing(&u).iter().map(|c| c.1));
            }
        }
        reached
    }
}
fn group(c: Channel, a: Kind, b: Kind) -> Option<Group> {
    if a == Kind::分流器 {
        Some(Group::Element(ElementGroup::Split(c.0)))
    } else if a == Kind::传送带 && b == Kind::传送带 {
        None
    } else if a.transport() {
        Some(Group::Element(ElementGroup::Into(c.1)))
    } else if b == Kind::汇流器 {
        Some(Group::Exit(ExitGroup::Merger(c)))
    } else {
        Some(Group::Exit(ExitGroup::Outputs(c.0)))
    }
}
type Channels<G> = Vec<(G, Vec<Channel>)>;
#[derive(Clone)]
pub(crate) struct Tables {
    pub layout: Layout,
    pub belts: Vec<Channel>,
    pub elements: Channels<ElementGroup>,
    pub facilities: Vec<(Id, Channels<ExitGroup>)>,
    pub inputs: BTreeMap<Id, Vec<Channel>>,
}
impl Tables {
    pub fn build(
        h: &History,
        missing: impl Fn(&Layout, &Id) -> Option<usize>,
        unranked: impl Fn(&[Channel]) -> Res<()>,
    ) -> Res<Self> {
        let l = h.now();
        let mut groups: Channels<Group> = vec![];
        let mut group_index = BTreeMap::new();
        let mut inputs: BTreeMap<Id, Vec<Channel>> =
            l.built.iter().map(|p| (p.0, vec![])).collect();
        let mut belts = vec![];
        for &c in &l.channels {
            let (a, b) = (l.kind(&c.0), l.kind(&c.1));
            let g = group(c, a, b);
            if (b == Kind::汇流器 && a != Kind::分流器)
                || matches!(g, Some(Group::Element(ElementGroup::Into(_))))
            {
                inputs.get_mut(&c.1).unwrap().push(c);
            }
            if let Some(g) = g {
                let i = *group_index.entry(g).or_insert_with(|| {
                    groups.push((g, vec![]));
                    groups.len() - 1
                });
                groups[i].1.push(c);
            } else {
                belts.push(c);
            }
        }
        let ranks = h.routes.ranks(h);
        let rank = |e: Id| ranks.get(&e).copied().or_else(|| missing(l, &e));
        let mut ranked = Vec::new();
        for (g, cs) in groups {
            let n = match g {
                Group::Element(_) => {
                    rank(cs[0].0).filter(|n| cs[1..].iter().all(|c| rank(c.0) == Some(*n)))
                }
                Group::Exit(_) => cs
                    .iter()
                    .try_fold(0, |n, c| Some(n.max(rank(h.routes.component[&c.1]?)?))),
            };
            match n {
                Some(n) => ranked.push(((n, h.groups.start(&g).unwrap()), g, cs)),
                None => unranked(&cs)?,
            }
        }
        ranked.sort_by_key(|p| p.0);
        let mut elements = vec![];
        let mut facilities: Vec<(_, Channels<ExitGroup>)> = l
            .built
            .iter()
            .filter(|(_, k)| !k.transport())
            .map(|(u, _)| (*u, vec![]))
            .collect();
        let facility_index: BTreeMap<_, _> = facilities
            .iter()
            .enumerate()
            .map(|(i, p)| (p.0, i))
            .collect();
        for (_, g, cs) in ranked {
            match g {
                Group::Element(eg) => elements.push((eg, cs)),
                Group::Exit(fg) => {
                    let src = match &fg {
                        ExitGroup::Outputs(u) => u,
                        ExitGroup::Merger(c) => &c.0,
                    };
                    facilities[facility_index[src]].1.push((fg, cs));
                }
            }
        }
        Ok(Self {
            layout: l.clone(),
            belts,
            elements,
            facilities,
            inputs,
        })
    }
}

impl Parameters {
    pub(crate) fn check(&self, l: &Layout) -> Res<()> {
        if !self.powered.windows(2).all(|p| p[0] < p[1])
            || !self.powered.iter().all(|u| l.lookup(u).is_some())
        {
            return Err("供电含未知、重复或乱序单位".into());
        }
        let boxes = l
            .built
            .iter()
            .filter(|(_, k)| *k == Kind::协议储存箱)
            .map(|(u, _)| u)
            .collect::<BTreeSet<_>>();
        if !boxes
            .into_iter()
            .eq(self.transfer_after.iter().map(|p| &p.0))
        {
            return Err("须按序列全箱的传输位置".into());
        }
        let outlets: BTreeSet<_> = l
            .channels
            .iter()
            .filter(|c| l.kind(&c.0).outlets() > 0)
            .collect();
        if !outlets.into_iter().eq(self.ports.iter().map(|(c, _)| c)) {
            return Err("须按序列全取货通道".into());
        }
        if self.ports.iter().any(|(c, i)| *i >= l.kind(&c.0).outlets()) {
            return Err("取货口号越界".into());
        }
        Ok(())
    }
}

#[cfg(test)]
mod reference;
#[cfg(test)]
mod tests;
