use super::*;
use std::{cmp::Reverse, collections::BinaryHeap};

pub(super) struct Routes {
    pub(super) component: BTreeMap<Id, Option<Id>>,
    upstream: BTreeMap<Id, Vec<Id>>,
    terminals: Vec<Id>,
}
impl Routes {
    pub(super) fn new(l: &Layout) -> Self {
        // Follow the first outgoing belt in channel order. Memoizing None
        // before descending also collapses a closed belt loop to None.
        let mut component = BTreeMap::new();
        let mut path = Vec::new();
        for &(u, _) in &l.built {
            let mut at = u;
            let end = loop {
                if let Some(&end) = component.get(&at) {
                    break end;
                }
                component.insert(at, None);
                path.push(at);
                if l.kind(&at) == Kind::传送带
                    && let Some(c) = l
                        .outgoing(&at)
                        .iter()
                        .find(|c| l.kind(&c.1) == Kind::传送带)
                {
                    at = c.1;
                } else {
                    break l.kind(&at).transport().then_some(at);
                }
            };
            for id in path.drain(..) {
                component.insert(id, end);
            }
        }
        let mut upstream: BTreeMap<_, Vec<_>> = BTreeMap::new();
        let mut terminals = vec![];
        for &(u, k) in &l.built {
            let out = l.outgoing(&u);
            if component[&u] == Some(u)
                && out.iter().any(|c| !l.kind(&c.1).transport())
                && (k == Kind::分流器 || out.iter().all(|c| !l.kind(&c.1).transport()))
            {
                terminals.push(u);
            } else {
                for c in out {
                    if let Some(next) = component[&c.1] {
                        upstream.entry(next).or_default().push(u);
                    }
                }
            }
        }
        Self {
            component,
            upstream,
            terminals,
        }
    }
    fn parents(&self, id: &Id) -> &[Id] {
        self.upstream.get(id).map_or(&[], Vec::as_slice)
    }
    pub(super) fn bridges(&self, l: &Layout) -> Option<BTreeSet<Id>> {
        let mut reaches_terminal = BTreeSet::new();
        let mut pending = self.terminals.clone();
        while let Some(u) = pending.pop() {
            if reaches_terminal.insert(u) {
                pending.extend(self.parents(&u));
            }
        }
        let mut bridges = BTreeSet::new();
        for &(u, k) in &l.built {
            if !k.transport() || (l.incoming(&u).is_empty() && l.outgoing(&u).is_empty()) {
                continue;
            }
            if self.component[&u].is_some_and(|e| reaches_terminal.contains(&e)) {
                continue;
            }
            if k != Kind::桥接器格 {
                return None;
            }
            bridges.insert(u);
        }
        if !bridges.is_empty()
            && !l
                .reachable_from(l.built.iter().filter(|p| !p.1.transport()).map(|p| p.0))
                .is_disjoint(&bridges)
        {
            return None;
        }
        Some(bridges)
    }
    // Lexicographic multi-source shortest paths. Following an edge preserves
    // endpoint time and adds one to length. A shortest witness is simple, so
    // it always fits the original number-of-units + 1 path fuel.
    pub(super) fn ranks(&self, h: &History) -> BTreeMap<Id, usize> {
        let l = h.now();
        let mut pending = BinaryHeap::new();
        for &e in &self.terminals {
            let time = if l.kind(&e) == Kind::分流器 {
                h.split_since.get(&e).copied()
            } else if let [c] = l.outgoing(&e) {
                h.endpoints.start(&c.1)
            } else {
                None
            };
            if let Some(t) = time {
                pending.push(Reverse((t, 1, e)));
            }
        }
        let mut ranks = BTreeMap::new();
        while let Some(Reverse((time, n, e))) = pending.pop() {
            if let std::collections::btree_map::Entry::Vacant(slot) = ranks.entry(e) {
                slot.insert(n);
                pending.extend(self.parents(&e).iter().map(|&u| Reverse((time, n + 1, u))));
            }
        }
        ranks
    }
}
