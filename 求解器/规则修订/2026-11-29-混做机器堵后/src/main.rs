use Dir::*;
use PlacementKind::*;
use endfield_sim::{Action::*, Item::*, site::*, *};
use serde_json::{Value as V, json};
use std::{collections::BTreeSet, fs};
type Pt = (i16, i16);
fn dir(a: Pt, b: Pt) -> Dir {
    match (b.0 - a.0, b.1 - a.1) {
        (0, -1) => 上,
        (1, 0) => 右,
        (0, 1) => 下,
        (-1, 0) => 左,
        _ => panic!("nonadjacent"),
    }
}
#[derive(Default)]
struct Plan {
    pieces: Vec<Placement>,
    names: Vec<String>,
}
impl Plan {
    fn add(&mut self, id: u64, (x, y): Pt, kind: PlacementKind, name: &str) {
        self.pieces.push(Placement {
            id,
            pos: GridPos::new(x.try_into().unwrap(), y.try_into().unwrap()).unwrap(),
            kind,
        });
        self.names.push(name.into());
    }
    // Endpoints belong to the attached devices. Install only interior belt cells.
    fn path(&mut self, name: &str, waypoints: &[Pt]) {
        let mut cells = vec![waypoints[0]];
        for &end in &waypoints[1..] {
            let mut p = *cells.last().unwrap();
            assert!(p.0 == end.0 || p.1 == end.1);
            while p != end {
                p = (p.0 + (end.0 - p.0).signum(), p.1 + (end.1 - p.1).signum());
                cells.push(p);
            }
        }
        for w in cells.windows(3) {
            self.add(
                100 + self.pieces.len() as u64,
                w[1],
                传送带(dir(w[1], w[0]), dir(w[1], w[2])),
                name,
            );
        }
    }
}
fn build(merge: bool) -> (LegalBase, String) {
    let mut p = Plan::default();
    for (id, pos, k, name) in [
        (1, (20, 20), 制造(MachineKind::采种机, 右), "C"),
        (2, (25, 13), 制造(MachineKind::种植机, 上), "PX"),
        (3, (25, 27), 制造(MachineKind::种植机, 下), "PY"),
        (4, (28, 10), 协议储存箱(右), "BX"),
        (5, (28, 32), 协议储存箱(右), "BY"),
        (6, (25, 11), 分流器(下), "SX"),
        (7, (25, 33), 分流器(上), "SY"),
        (8, (25, 20), 物品准入口(右), "X1"),
        (9, (25, 21), 物品准入口(右), "X2"),
        (10, (25, 23), 物品准入口(右), "Y2"),
        (11, (25, 24), 物品准入口(右), "Y1"),
        (12, (21, 17), 供电桩, "桩C"),
        (13, (25, 9), 供电桩, "桩X"),
        (14, (25, 34), 供电桩, "桩Y"),
        (15, (0, 0), 协议核心(Parallel::上下), "独立核心"),
    ] {
        p.add(id, pos, k, name);
    }
    if merge {
        p.add(16, (19, 22), 汇流器(右), "M");
    }
    for (name, y, x, end) in [
        ("X1", 20, 26, 17),
        ("X2", 21, 27, 17),
        ("Y2", 23, 27, 27),
        ("Y1", 24, 26, 27),
    ] {
        p.path(name, &[(25, y), (x, y), (x, end)]);
    }
    for (name, y, edge) in [("X", 11, 13), ("Y", 33, 31)] {
        p.path(&format!("P{name}→S{name}"), &[(25, edge), (25, y)]);
        p.path(&format!("S{name}→B{name}"), &[(25, y), (28, y)]);
    }
    for (name, y, end) in [("砂叶回流", 11, 20), ("荞花回流", 33, 24)] {
        let mut path = vec![(25, y), (19, y), (19, if merge { 22 } else { end })];
        if !merge {
            path.push((20, end));
        }
        p.path(name, &path);
    }
    let mut table =
        String::from("|施工序|编号|用途|左上角 (x,y)|摆件（朝向）|\n|---:|---:|---|---|---|\n");
    let ids = p.pieces.iter().map(|s| s.id).collect::<Vec<_>>();
    for (i, s) in p.pieces.iter().enumerate() {
        table += &format!(
            "|{}|{}|{}|({},{})|{:?}|\n",
            i + 1,
            s.id,
            p.names[i],
            s.pos.i(),
            s.pos.j(),
            s.kind
        );
    }
    let site = Site::new(p.pieces).unwrap();
    site.check_problem().unwrap();
    assert_eq!(site.powered(), &[1, 2, 3, 4, 5]);
    let history = site.history(&ids, &Default::default()).unwrap();
    let pol = CounterPolicy {
        count: Counter::保留,
        quotas: Counter::保留,
    };
    let mut b = LegalBase::new(
        &history,
        Parameters {
            powered: site.powered().to_vec(),
            ports: site.ports().to_vec(),
            transfer_after: vec![(4, 0), (5, 0)],
            on_change: pol,
            on_offline: pol,
        },
        &json!({}),
    )
    .unwrap();
    for (id, item) in [(8, 砂叶种子), (9, 砂叶种子), (10, 荞花种子), (11, 荞花种子)]
    {
        b.apply(&SetGate(id, Some(item), None, None)).unwrap();
    }
    for (id, item) in [(2, 砂叶种子), (3, 荞花种子)] {
        b.apply(&Put(id, item, 40)).unwrap();
    }
    (b, table)
}
fn rows<'a>(v: &'a V, k: &str) -> impl Iterator<Item = &'a V> {
    v[k].as_array().into_iter().flatten()
}
fn warehouse(v: &V) -> [u64; 2] {
    ["砂叶", "荞花"].map(|x| {
        rows(v, "仓库")
            .find(|r| r[0] == x)
            .map_or(0, |r| r[1].as_u64().unwrap())
    })
}
fn stock(v: &V, id: u64) -> (&str, u64) {
    for r in rows(v, "货") {
        if r[0][0] == id && r[0][1].get(0) == Some(&json!("存货")) {
            return (r[1][0][0].as_str().unwrap(), r[1][0][1].as_u64().unwrap());
        }
    }
    ("空", 0)
}
fn window(b: &mut LegalBase) -> V {
    let start = warehouse(&b.snapshot());
    let (mut lo, mut hi) = (u64::MAX, 0);
    let mut names = BTreeSet::new();
    for _ in 0..1600 {
        b.step();
        let s = b.snapshot();
        let (name, n) = stock(&s, 1);
        names.insert(name.to_string());
        lo = lo.min(n);
        hi = hi.max(n);
    }
    let end = warehouse(&b.snapshot());
    json!([end[0] - start[0], end[1] - start[1], names, lo, hi])
}
fn without_phase(mut v: V) -> V {
    for r in v["准入口"].as_array_mut().unwrap() {
        r[1].as_object_mut().unwrap().remove("拍");
    }
    v
}
fn run(merge: bool, key: &str) {
    let (mut base, table) = build(merge);
    fs::write(format!("摆件{key}.md"), table).unwrap();
    assert_eq!(stock(&base.snapshot(), 2), ("砂叶种子", 40));
    assert_eq!(stock(&base.snapshot(), 3), ("荞花种子", 40));
    let mut paired = [false; 2];
    for _ in 0..1600 {
        base.step();
        let snapshot = base.snapshot();
        for (side, gates) in [[8, 9], [10, 11]].into_iter().enumerate() {
            paired[side] |= gates
                .iter()
                .all(|gate| rows(&snapshot, "已停").any(|r| r[0][0] == *gate && r[1] == 1));
        }
    }
    assert_eq!(paired, [true, true]);
    let steady = window(&mut base);
    let mut experiments = vec![];
    for ids in [&[4, 5][..], &[5][..], &[4][..]] {
        let mut b = base.clone();
        let before = warehouse(&b.snapshot());
        for &id in ids {
            b.apply(&Storage(id, true)).unwrap();
            b.apply(&Put(id, if id == 4 { 砂叶 } else { 荞花 }, 300))
                .unwrap();
            assert_eq!(
                rows(&b.snapshot(), "货")
                    .filter(|r| r[0][0] == id && r[1][0][1] == 50)
                    .count(),
                6
            );
        }
        let mut prev = without_phase(b.snapshot());
        let mut stable = 0;
        let mut n = 0;
        let mut recent = std::collections::VecDeque::new();
        loop {
            n += 1;
            b.step();
            let v = b.snapshot();
            let projected = without_phase(v.clone());
            if prev == projected {
                stable += 1
            } else {
                stable = 0;
            }
            prev = projected;
            recent.push_back(v);
            if recent.len() > 5 {
                recent.pop_front();
            }
            if ids.len() == 2 && stable >= 400 {
                assert_eq!(recent.front(), recent.back());
                break;
            }
            if ids.len() == 1 && n == 6400 {
                break;
            }
            assert!(n < 20000);
        }
        let jam = b.snapshot();
        let wh = warehouse(&jam);
        for &id in ids {
            b.apply(&Storage(id, false)).unwrap();
        }
        let windows = (0..6).map(|_| window(&mut b)).collect::<Vec<_>>();
        experiments.push(json!({"steps":n,"stable_no_phase":stable,"jam":jam,"jam_output":[wh[0]-before[0],wh[1]-before[1]],"windows":windows,"end":b.snapshot()}));
    }
    fs::write(
        format!("读数{key}.json"),
        serde_json::to_string(&json!({"steady":steady,"tests":experiments})).unwrap(),
    )
    .unwrap();
}
fn main() {
    run(false, "甲");
    run(true, "乙");
}
