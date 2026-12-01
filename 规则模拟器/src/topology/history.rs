use super::*;

// A nonzero witness count describes exactly the current suffix satisfying
// History::since. Several terminal units may witness the same endpoint.
#[derive(Default)]
pub(super) struct Since<K>(BTreeMap<K, (usize, usize)>);
impl<K: Ord> Since<K> {
    fn add(&mut self, key: K, time: usize) {
        self.0.entry(key).or_insert((0, time)).0 += 1;
    }
    fn remove(&mut self, key: &K) {
        let (count, _) = self.0.get_mut(key).unwrap();
        *count -= 1;
        if *count == 0 {
            self.0.remove(key);
        }
    }
    pub(super) fn start(&self, key: &K) -> Option<usize> {
        self.0.get(key).map(|v| v.1)
    }
}

struct Node {
    kind: Kind,
    built_at: usize,
    incoming: BTreeSet<Id>,
    outgoing: BTreeSet<Id>,
    facility_count: usize,
    facility_since: usize,
}
impl Node {
    fn endpoint(&self, id: Id) -> Option<Id> {
        if self.facility_count == 0 || !self.kind.transport() {
            return None;
        }
        if self.kind == Kind::分流器 {
            return Some(id);
        }
        (self.outgoing.len() == 1).then(|| *self.outgoing.first().unwrap())
    }
}
struct Reader {
    nodes: BTreeMap<Id, Node>,
    edges: BTreeMap<Channel, usize>,
    core: Option<Id>,
    ports_ok: bool,
    groups: Since<Group>,
    endpoints: Since<Id>,
}
impl Reader {
    fn apply(&mut self, event: &Event, time: usize) -> Res<()> {
        match *event {
            Event::Build(id, kind) => {
                if self.nodes.contains_key(&id) || (kind == Kind::协议核心 && self.core.is_some())
                {
                    return Err("编号已占用或协议核心重复".into());
                }
                if kind == Kind::协议核心 {
                    self.core = Some(id);
                }
                self.nodes.insert(
                    id,
                    Node {
                        kind,
                        built_at: time,
                        incoming: Default::default(),
                        outgoing: Default::default(),
                        facility_count: 0,
                        facility_since: 0,
                    },
                );
            }
            Event::Connect(c @ Channel(a, b)) => {
                let src = self.nodes.get(&a).ok_or("起点不存在")?;
                let dst = self.nodes.get(&b).ok_or("终点不存在")?;
                if a == b
                    || !(src.kind.transport() || dst.kind.transport())
                    || self.edges.contains_key(&c)
                {
                    return Err("通道不可接通".into());
                }
                let (ka, kb) = (src.kind, dst.kind);
                self.ports_ok &=
                    src.outgoing.len() < ka.ports().1 && dst.incoming.len() < kb.ports().0;
                self.edges.insert(c, time);
                if let Some(group) = group(c, ka, kb) {
                    self.groups.add(group, time);
                }
                let src = self.nodes.get_mut(&a).unwrap();
                let before = src.endpoint(a);
                src.outgoing.insert(b);
                if !kb.transport() {
                    if src.facility_count == 0 {
                        src.facility_since = time;
                    }
                    src.facility_count += 1;
                }
                let after = src.endpoint(a);
                if before != after {
                    if let Some(end) = after {
                        self.endpoints.add(end, time);
                    }
                    if let Some(end) = before {
                        self.endpoints.remove(&end);
                    }
                }
                self.nodes.get_mut(&b).unwrap().incoming.insert(a);
            }
            Event::Reconnect(c) => {
                *self.edges.get_mut(&c).ok_or("重接的通道不存在")? = time;
            }
            Event::Remove(id) => {
                let node = self.nodes.remove(&id).ok_or("拆除的单位不存在")?;
                if self.core == Some(id) {
                    self.core = None;
                }
                // Removing a unit is one event. Install all new witnesses before
                // dropping old ones to preserve a continuously present endpoint.
                let mut lost = Vec::from_iter(node.endpoint(id));
                for a in node.incoming {
                    let src = self.nodes.get_mut(&a).unwrap();
                    lost.extend(src.endpoint(a));
                    src.outgoing.remove(&id);
                    if !node.kind.transport() {
                        src.facility_count -= 1;
                    }
                    if let Some(end) = src.endpoint(a) {
                        self.endpoints.add(end, time);
                    }
                    let c = Channel(a, id);
                    if let Some(g) = group(c, src.kind, node.kind) {
                        self.groups.remove(&g);
                    }
                    self.edges.remove(&c);
                }
                for b in node.outgoing {
                    let dst = self.nodes.get_mut(&b).unwrap();
                    dst.incoming.remove(&id);
                    let c = Channel(id, b);
                    if let Some(g) = group(c, node.kind, dst.kind) {
                        self.groups.remove(&g);
                    }
                    self.edges.remove(&c);
                }
                for end in lost {
                    self.endpoints.remove(&end);
                }
            }
        }
        Ok(())
    }
}

pub(crate) struct History {
    pub(super) layout: Layout,
    pub(super) groups: Since<Group>,
    pub(super) endpoints: Since<Id>,
    pub(super) split_since: BTreeMap<Id, usize>,
    pub(super) ports_ok: bool,
    pub(super) routes: Routes,
}
impl History {
    pub fn read(events: &[Event]) -> Res<Self> {
        let mut r = Reader {
            nodes: Default::default(),
            edges: Default::default(),
            core: None,
            ports_ok: true,
            groups: Since(BTreeMap::new()),
            endpoints: Since(BTreeMap::new()),
        };
        for (i, event) in events.iter().enumerate() {
            r.apply(event, i + 1)
                .map_err(|s| format!("历史第 {} 件事 {s}", i + 1))?;
        }
        let mut built: Vec<_> = r.nodes.iter().map(|(&id, n)| (id, n.kind)).collect();
        built.sort_unstable_by_key(|(id, _)| r.nodes[id].built_at);
        let mut ordered: Vec<_> = r.edges.into_iter().collect();
        ordered.sort_unstable_by_key(|p| p.1);
        let channels = ordered.into_iter().map(|p| p.0).collect();
        let layout = Layout::new(built, channels);
        let split_since = r
            .nodes
            .iter()
            .filter(|(_, n)| n.kind == Kind::分流器 && n.facility_count > 0)
            .map(|(&id, n)| (id, n.facility_since))
            .collect();
        let routes = Routes::new(&layout);
        Ok(Self {
            layout,
            groups: r.groups,
            endpoints: r.endpoints,
            split_since,
            ports_ok: r.ports_ok,
            routes,
        })
    }
    pub fn now(&self) -> &Layout {
        &self.layout
    }
    pub fn check_legal(&self) -> Res<BTreeSet<Id>> {
        self.ports_ok
            .then(|| self.routes.bridges(&self.layout))
            .flatten()
            .ok_or_else(|| "正式基地的历史端口数不合或现布局走不通".into())
    }
}
