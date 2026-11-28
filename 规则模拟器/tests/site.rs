use endfield_sim::{
    Action, Channel, Counter, CounterPolicy, Event, Id, Item, Kind, LegalBase, Parameters,
    oracle::OracleRunner,
    site::{
        CorePortOrder, Dir::*, GridPos, MachineKind, Parallel::*, Placement, PlacementKind,
        PlacementKind::*, Site,
    },
};
use serde_json::json;

fn p(id: Id, x: u8, y: u8, kind: PlacementKind) -> Placement {
    Placement {
        id,
        pos: GridPos::new(x, y).unwrap(),
        kind,
    }
}

#[test]
fn footprints_and_occupied_ids() {
    assert!(GridPos::new(70, 0).is_err());
    assert!(GridPos::new(0, 70).is_err());
    for (k, w, h) in [
        (协议核心(左右), 9, 9),
        (供电桩, 2, 2),
        (物品准入口(下), 1, 1),
        (协议储存箱(右), 3, 3),
        (制造(MachineKind::精炼炉, 下), 3, 3),
        (制造(MachineKind::种植机, 左), 5, 5),
        (制造(MachineKind::封装机, 上), 6, 4),
        (制造(MachineKind::研磨机, 右), 4, 6),
    ] {
        assert!(Site::new(vec![p(0, 70 - w, 70 - h, k)]).is_ok());
        if w > 1 {
            assert!(Site::new(vec![p(0, 71 - w, 70 - h, k)]).is_err());
        }
        if h > 1 {
            assert!(Site::new(vec![p(0, 70 - w, 71 - h, k)]).is_err());
        }
    }
    for (first, second) in [
        (p(0, 10, 10, 供电桩), p(1, 11, 11, 协议储存箱(上))),
        (p(0, 10, 10, 供电桩), p(0, 20, 20, 分流器(左))),
        (p(4, 10, 10, 桥接器(左)), p(7, 15, 15, 供电桩)),
        (p(4, 10, 10, 桥接器(左)), p(2, 15, 15, 桥接器(上))),
        (p(4, 10, 10, 协议核心(上下)), p(7, 30, 30, 协议核心(左右))),
        // From-empty construction cannot overlay either a straight or a turning belt.
        (p(4, 10, 10, 传送带(左, 右)), p(7, 10, 10, 物品准入口(右))),
        (p(4, 10, 10, 传送带(左, 下)), p(7, 10, 10, 物品准入口(下))),
    ] {
        assert!(Site::new(vec![first, second]).is_err());
        assert!(Site::new(vec![second, first]).is_err());
    }
    assert!(Site::new(vec![p(0, 0, 0, 传送带(下, 下))]).is_err());
    assert!(Site::new(vec![p(4, 10, 10, 桥接器(左)), p(8, 11, 10, 供电桩)]).is_ok());
    assert!(Site::new(vec![p(Id::MAX - 3, 0, 0, 桥接器(右))]).is_ok());
    assert!(Site::new(vec![p(Id::MAX - 2, 0, 0, 桥接器(右))]).is_err());
}

#[test]
fn footprint_intersects_inclusive_power_rectangle() {
    // (10,10) powers [5..=16] on both axes. Include single-corner intersections.
    let site = Site::new(vec![
        p(12, 16, 16, 协议储存箱(左)),
        p(3, 3, 3, 制造(MachineKind::精炼炉, 左)),
        p(9, 2, 9, 协议储存箱(左)),
        p(6, 17, 6, 制造(MachineKind::研磨机, 上)),
        p(11, 10, 10, 供电桩),
        p(1, 8, 8, 物品准入口(右)),
        p(2, 0, 0, 仓库取货口(下)),
    ])
    .unwrap();
    assert_eq!(site.powered(), &[3, 12]);
}

#[test]
fn general_and_formal_warehouse_edges() {
    let core = p(1, 30, 30, 协议核心(上下));
    assert!(Site::new(vec![]).unwrap().check_problem().is_err());
    assert!(Site::new(vec![core]).unwrap().check_problem().is_ok());
    for (d, x, y, formal) in [
        (上, 67, 69, true),
        (右, 0, 67, true),
        (下, 67, 0, false),
        (左, 69, 67, false),
    ] {
        assert!(Site::new(vec![p(2, 5, 5, 仓库取货口(d))]).is_err());
        let site = Site::new(vec![core, p(2, x, y, 仓库取货口(d))]).unwrap();
        assert_eq!(site.check_problem().is_ok(), formal);
    }
}

#[test]
fn core_ranks_change_events_only() {
    let site = Site::new(vec![
        p(9, 30, 30, 协议核心(上下)),
        p(7, 31, 29, 传送带(下, 左)),
        p(3, 37, 39, 传送带(上, 右)),
        p(5, 29, 32, 传送带(下, 右)),
    ])
    .unwrap();
    let ports = [(Channel(9, 3), 5), (Channel(9, 7), 0)];
    let default = CorePortOrder::default();
    let mut rows = Vec::new();
    for d in [左, 下, 右, 上] {
        for n in (1..=7).rev() {
            if matches!(d, 左 | 右) || matches!(n, 1 | 4 | 7) {
                rows.push(((d, n), if d == 下 { 0 } else { 100 }));
            }
        }
    }
    let custom = CorePortOrder::from_rows(上下, &rows).unwrap();
    let order = [7, 3, 5, 9];
    let a = site.history(&order, &default).unwrap();
    let b = site.history(&order, &custom).unwrap();
    let input = Event::Connect(Channel(5, 9));
    let first = Event::Connect(Channel(9, 7));
    let second = Event::Connect(Channel(9, 3));
    assert_eq!(&a[4..], &[input.clone(), first.clone(), second.clone()]);
    assert_eq!(&b[4..], &[input, second, first]);
    assert_eq!(site.ports(), &ports);
    assert_ne!(site.history(&[9, 5, 3, 7], &custom).unwrap(), b);
    assert_eq!(site.history(&order, &default).unwrap(), a);
    assert_eq!(site.ports(), &ports);
}

#[test]
fn horizontal_core_outlet_numbers() {
    let mut pieces = vec![p(10, 20, 20, 协议核心(左右))];
    for (id, x, y, input) in [
        (1, 29, 21, 左),
        (2, 29, 24, 左),
        (3, 29, 27, 左),
        (4, 19, 21, 右),
        (5, 19, 24, 右),
        (6, 19, 27, 右),
    ] {
        pieces.push(p(id, x, y, 传送带(input, 下)));
    }
    let site = Site::new(pieces).unwrap();
    let expected: Vec<_> = (0..6).map(|n| (Channel(10, n as Id + 1), n)).collect();
    assert_eq!(site.ports(), expected);
}

#[test]
fn core_order_must_match_the_site() {
    let mut rows = Vec::new();
    for d in [上, 右, 下, 左] {
        for n in 1..=7 {
            if matches!(d, 左 | 右) || matches!(n, 1 | 4 | 7) {
                rows.push(((d, n), n));
            }
        }
    }
    let ranks = CorePortOrder::from_rows(上下, &rows).unwrap();
    let other = Site::new(vec![p(1, 0, 0, 协议核心(左右))]).unwrap();
    assert!(other.history(&[1], &ranks).is_err());
    assert!(Site::new(vec![]).unwrap().history(&[], &ranks).is_err());
}

#[test]
fn permutations_use_placement_ids_including_pylons() {
    let site = Site::new(vec![p(4, 0, 0, 桥接器(左)), p(12, 5, 5, 供电桩)]).unwrap();
    for ids in [vec![4], vec![12, 12], vec![4, 5], vec![4, 12, 4]] {
        assert!(site.history(&ids, &CorePortOrder::default()).is_err());
        assert!(site.check_blueprints(&[ids]).is_err());
    }
    assert_eq!(
        site.history(&[12, 4], &CorePortOrder::default()).unwrap(),
        (4..8)
            .map(|n| Event::Build(n, Kind::桥接器格))
            .collect::<Vec<_>>()
    );
    assert!(site.check_blueprints(&[vec![12], vec![], vec![4]]).is_ok());
    assert!(site.check_blueprints(&[vec![12, 4], vec![12]]).is_err());
    let empty = Site::new(vec![]).unwrap();
    assert!(
        empty
            .history(&[], &CorePortOrder::default())
            .unwrap()
            .is_empty()
    );
    assert!(empty.check_blueprints(&[]).is_ok());
}

#[test]
fn blueprint_uses_whole_rectangles_and_batch_local_order() {
    for (x, y, ok) in [(49, 49, true), (50, 49, false), (49, 50, false)] {
        let site = Site::new(vec![p(0, 1, 1, 传送带(左, 右)), p(1, x, y, 供电桩)]).unwrap();
        assert_eq!(site.check_blueprints(&[vec![1, 0]]).is_ok(), ok);
        assert!(site.check_blueprints(&[vec![0, 1]]).is_err());
        assert!(site.check_blueprints(&[vec![0], vec![1]]).is_ok());
    }
}

#[test]
fn gate_support_at_observed_ports_and_empty_sides() {
    // Screen positions, with the equipment anchored at (20,20). Direction on
    // the gate itself is immaterial; a neighboring port only has to face the cell.
    for (k, positions) in [
        (
            协议储存箱(下),
            vec![(21, 23, true), (21, 19, true), (23, 21, false)],
        ),
        (分流器(上), vec![(20, 21, true), (20, 19, true)]),
        (汇流器(下), vec![(20, 21, true), (20, 19, true)]),
        (桥接器(上), vec![(20, 21, true), (21, 20, true)]),
        (物品准入口(下), vec![(20, 19, true), (20, 21, true)]),
        (
            制造(MachineKind::精炼炉, 下),
            vec![(21, 23, true), (20, 19, true), (19, 21, false)],
        ),
        (
            协议核心(上下),
            vec![(21, 19, true), (19, 21, true), (20, 19, false)],
        ),
        (供电桩, vec![(20, 19, false)]),
    ] {
        for (x, y, ok) in positions {
            let gate_dir = if matches!(k, 物品准入口(_)) {
                下
            } else {
                右
            };
            let site = Site::new(vec![p(1, 20, 20, k), p(9, x, y, 物品准入口(gate_dir))]).unwrap();
            assert_eq!(
                site.check_blueprints(&[vec![9, 1]]).is_ok(),
                ok,
                "{k:?} ({x},{y})"
            );
        }
    }
    let site = Site::new(vec![
        p(1, 0, 20, 仓库取货口(右)),
        p(2, 1, 21, 物品准入口(上)),
    ])
    .unwrap();
    assert!(site.check_blueprints(&[vec![1], vec![2]]).is_ok());
    assert!(
        Site::new(vec![p(1, 20, 20, 物品准入口(上))])
            .unwrap()
            .check_blueprints(&[vec![1]])
            .is_err()
    );
}

#[test]
fn gate_can_use_earlier_and_same_batch_including_later_belts() {
    let gate = p(3, 13, 11, 物品准入口(右));
    let belts = [
        p(4, 14, 11, 传送带(左, 右)),
        p(5, 15, 11, 传送带(左, 右)),
        p(6, 16, 11, 传送带(左, 右)),
    ];
    let site = Site::new(vec![gate, belts[0], belts[1], belts[2]]).unwrap();
    assert!(site.check_blueprints(&[vec![3, 4, 5, 6]]).is_ok());
    assert!(site.check_blueprints(&[vec![4, 5, 6], vec![3]]).is_ok());
    assert!(site.check_blueprints(&[vec![3], vec![4, 5, 6]]).is_err());
    assert!(site.check_blueprints(&[vec![4, 3, 5, 6]]).is_err());
    let site = Site::new(vec![
        p(2, 10, 10, 协议储存箱(右)),
        gate,
        belts[0],
        belts[1],
        belts[2],
    ])
    .unwrap();
    assert!(site.check_blueprints(&[vec![2, 3, 4, 5, 6]]).is_ok());
}

#[test]
fn gate_at_last_straight_belt_cell_in_final_blueprint() {
    // The observed placement landed on the last belt cell. The from-empty
    // blueprint contains the gate there and the previous belt one cell away.
    for (x, y, d) in [(21, 20, 右), (20, 21, 下)] {
        let site = Site::new(vec![
            p(1, 20, 20, 传送带(d.opposite(), d)),
            p(2, x, y, 物品准入口(d)),
        ])
        .unwrap();
        assert!(site.check_blueprints(&[vec![2, 1]]).is_ok());
        assert!(site.check_blueprints(&[vec![1], vec![2]]).is_ok());
    }
}

fn gate_params() -> Parameters {
    let keep = CounterPolicy {
        count: Counter::保留,
        quotas: Counter::保留,
    };
    Parameters {
        powered: vec![],
        ports: vec![],
        transfer_after: vec![],
        on_change: keep,
        on_offline: keep,
    }
}

#[test]
fn gate_rate_limit_load_update_and_rollback() {
    let h: Vec<_> = (0..51).map(|u| Event::Build(u, Kind::物品准入口)).collect();
    let gates = |n| {
        (0..n)
            .map(|u| json!([u,{"放行":"源矿","每5tick上限":0}]))
            .collect::<Vec<_>>()
    };
    assert!(LegalBase::new(&h, gate_params(), &json!({"准入口":gates(51)})).is_err());
    let mut base = LegalBase::new(&h, gate_params(), &json!({"准入口":gates(50)})).unwrap();
    let set = |u, rate| Action::SetGate(u, Some(Item::蓝铁矿), Some(20), rate);
    base.apply(&set(0, Some(5))).unwrap(); // Update an already limited gate at capacity.
    base.apply(&set(50, None)).unwrap(); // Total-only setting takes no rate slot.
    let before = base.snapshot();
    assert!(base.apply(&set(50, Some(1))).is_err());
    assert_eq!(base.snapshot(), before);
    assert_eq!(base.history(), h);
    base.apply(&set(0, None)).unwrap();
    base.apply(&set(50, Some(0))).unwrap();

    let doc = json!({"版本":1,"段":[{"历史":(0..51).map(|u|json!(["建成",u,"物品准入口"])).collect::<Vec<_>>(),
        "供电":[],"端口":[],"未定":{"离线后的计数":["保留","保留"],"改设定后的计数":["保留","保留"],
        "输入判定都没货时":"每步判两次","传输排在几组之后":[]},"状态":{"准入口":gates(51)},
        "操作":[["设准入口",50,"蓝铁矿",null,2],["走",1]]}]});
    let mut lines = Vec::new();
    OracleRunner::run(&doc.to_string(), &mut lines).unwrap();
    assert_eq!(lines.split(|&b| b == b'\n').count() - 1, 2);
}

#[test]
fn gate_rate_limit_after_offline_reorder() {
    let mut events: Vec<_> = (0..51)
        .map(|id| Event::Build(id, Kind::物品准入口))
        .collect();
    let mut base = LegalBase::new(&events, gate_params(), &json!({})).unwrap();
    let limit = |id| Action::SetGate(id, Some(Item::蓝铁矿), None, Some(1));
    for id in 0..50 {
        base.apply(&limit(id)).unwrap();
    }
    events.reverse();
    base.apply(&Action::Offline(events.clone())).unwrap();
    let before = base.snapshot();
    assert!(base.apply(&limit(50)).is_err());
    assert_eq!(base.snapshot(), before);
    assert_eq!(base.history(), events);
}
