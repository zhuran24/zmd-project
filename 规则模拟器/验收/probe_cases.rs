use super::*;
use crate::{
    Channel, Id,
    site::{
        CorePortOrder, Dir::*, GridPos, MachineKind, Parallel, Placement, PlacementKind as K, Site,
    },
};
use Item::*;

pub(super) fn base(
    events: &[Event],
    powered: Vec<Id>,
    ports: Vec<(Channel, usize)>,
    boxes: Vec<(Id, usize)>,
    state: Value,
) -> Res<LegalBase> {
    let keep = CounterPolicy {
        count: Counter::保留,
        quotas: Counter::保留,
    };
    let clear = CounterPolicy {
        count: Counter::清空,
        quotas: Counter::清空,
    };
    LegalBase::new(
        events,
        Parameters {
            powered,
            ports,
            transfer_after: boxes,
            on_change: keep,
            on_offline: clear,
        },
        &state,
    )
}

// A left-edge pickup, one input belt/gate, a powered crusher, one belt and a core.
fn line(inlet: K) -> Res<Site> {
    let mut placements = vec![];
    for (id, x, y, kind) in [
        (1, 0, 10, K::仓库取货口(右)),
        (2, 1, 11, inlet),
        (3, 2, 10, K::制造(MachineKind::粉碎机, 右)),
        (4, 5, 11, K::传送带(左, 右)),
        (5, 6, 10, K::协议核心(Parallel::上下)),
        (6, 3, 6, K::供电桩),
    ] {
        placements.push(Placement {
            id,
            pos: GridPos::new(x, y)?,
            kind,
        });
    }
    Site::new(placements)
}

fn line_base(site: &Site, state: Value) -> Res<LegalBase> {
    site.check_problem()?;
    base(
        &site.history(&[1, 2, 3, 4, 5, 6], &CorePortOrder::default())?,
        site.powered().to_vec(),
        site.ports().to_vec(),
        vec![],
        state,
    )
}

pub(super) fn generate(suite: &mut Suite) -> Res<()> {
    let standard = ProbeSpec::new(vec![源矿], vec![源石粉末])?;
    let both_products = ProbeSpec::new(vec![源矿], vec![高容谷地电池, 源石粉末])?;
    let hold = ProbeSpec::new(vec![], vec![])?;
    let site = line(K::传送带(左, 右))?;
    let initial = json!({"仓库":[[源矿,52]],"取货指向":[[[1,0],源矿]]});
    let raw = line_base(&site, initial.clone())?;
    let ProbeReport::Cycled { cycle_base, .. } =
        suite.run("粉碎冷启", &raw, &standard, 2048, true)?
    else {
        unreachable!()
    };
    suite.run("粉碎循环起点", &cycle_base, &standard, 2048, true)?;
    let mut full = raw.clone();
    full.apply(&Action::Store(源矿, 79948))?;
    suite.run("满原料", &full, &standard, 2048, true)?;
    let mut residue = raw.clone();
    residue.apply(&Action::Store(源石粉末, 80000))?;
    residue.apply(&Action::Store(高容谷地电池, 8))?;
    suite.run("两种残留", &residue, &both_products, 2048, true)?;
    suite.run("零预算清残留", &residue, &both_products, 0, false)?;
    suite.run("零预算无动作", &raw, &standard, 0, false)?;
    suite.run(
        "漏收粉末",
        &raw,
        &ProbeSpec::new(vec![源矿], vec![高容谷地电池])?,
        128,
        false,
    )?;
    suite.run(
        "有限库存被消耗",
        &raw,
        &ProbeSpec::new(vec![], vec![源石粉末])?,
        128,
        false,
    )?;
    suite.run("一减一增", &raw, &hold, 128, false)?;
    let mut returned = raw.clone();
    returned.apply(&Action::Store(源石粉末, 52))?;
    suite.run(
        "补给净回流",
        &returned,
        &ProbeSpec::new(vec![源矿, 源石粉末], vec![])?,
        128,
        false,
    )?;
    let mut stopped = raw.clone();
    stopped.apply(&Action::Switch(vec![3], false))?;
    suite.run("机器关停", &stopped, &standard, 4096, true)?;
    let mut loaded = raw.clone();
    loaded.apply(&Action::Put(3, 源矿, 7))?;
    suite.run("预装原料", &loaded, &standard, 2048, true)?;
    let gated = line(K::物品准入口(右))?;
    let mut gate = line_base(&gated, initial)?;
    gate.apply(&Action::SetGate(2, Some(源矿), None, Some(1)))?;
    suite.run("限速一件", &gate, &standard, 2048, true)?;
    gate.apply(&Action::SetGate(2, Some(源矿), Some(5), Some(5)))?;
    let ProbeReport::Cycled { cycle_base, .. } =
        suite.run("累计封口", &gate, &standard, 2048, true)?
    else {
        unreachable!()
    };
    // The caller clones the returned state, generates a new permutation on
    // the same Site, performs the offline action, and starts an independent probe.
    let mut rebuilt = cycle_base.clone();
    let new = gated.history(&[6, 5, 4, 3, 2, 1], &CorePortOrder::default())?;
    assert_ne!(new, rebuilt.history());
    rebuilt.apply(&Action::Offline(new))?;
    assert_ne!(rebuilt.snapshot(), cycle_base.snapshot()); // offline clears gate counters
    let mut offline = segment(&cycle_base);
    offline["操作"] = json!([["离线", segment(&rebuilt)["历史"]]]);
    offline["期望"] = json!([rebuilt.snapshot()]);
    suite.write("重排操作", &json!({"版本":1,"段":[offline]}));
    suite.run("离线后再探", &rebuilt, &standard, 2048, true)?;

    let gate = base(
        &[Event::Build(1, Kind::物品准入口)],
        vec![],
        vec![],
        vec![],
        json!({}),
    )?;
    suite.run("预算不足已重现", &gate, &hold, 6, false)?;
    suite.run("孤立准入口", &gate, &hold, 16, true)?;
    suite.run(
        "空基地",
        &base(&[], vec![], vec![], vec![], json!({}))?,
        &hold,
        4,
        true,
    )?;
    let mut many = vec![Event::Build(0, Kind::协议核心)];
    many.extend((1..=47).map(|u| Event::Build(u, Kind::仓库取货口)));
    let threshold = base(&many, vec![], vec![], vec![], json!({"仓库":[[源矿,53]]}))?;
    suite.run("五十三口恰足", &threshold, &standard, 4, true)?;

    // Two synchronous conversions share a warehouse. Each has its own feed
    // and return channel, so two stores and two retrieves can occur in one step.
    let two = [
        Kind::协议核心,
        Kind::传送带,
        Kind::粉碎机,
        Kind::传送带,
        Kind::传送带,
        Kind::精炼炉,
        Kind::传送带,
    ];
    let mut events: Vec<_> = two
        .into_iter()
        .enumerate()
        .map(|(i, k)| Event::Build(i as Id, k))
        .collect();
    events.extend(
        [
            (0, 1),
            (1, 2),
            (2, 3),
            (3, 0),
            (0, 4),
            (4, 5),
            (5, 6),
            (6, 0),
        ]
        .map(|(a, b)| Event::Connect(Channel(a, b))),
    );
    let dual = base(
        &events,
        vec![2, 5],
        vec![(Channel(0, 1), 0), (Channel(0, 4), 1)],
        vec![],
        json!({"仓库":[[源矿,52],[蓝铁矿,60]],"取货指向":[[[0,0],源矿],[[0,1],蓝铁矿]]}),
    )?;
    let both = ProbeSpec::new(vec![蓝铁矿, 源矿, 源矿], vec![蓝铁块, 源石粉末, 源石粉末])?;
    suite.run("双线同步", &dual, &both, 2048, true)?;
    suite.run(
        "补收与漂移并存",
        &dual,
        &ProbeSpec::new(vec![源矿], vec![蓝铁块])?,
        128,
        false,
    )?;

    let mut store = base(
        &[Event::Build(1, Kind::协议储存箱)],
        vec![1],
        vec![],
        vec![(1, 0)],
        json!({"仓库":[[源矿,52],[蓝铁矿,52]],
               "货":[[[1,["格",0]],[[高容谷地电池,18]]],[[1,["格",1]],[[精选荞愈胶囊,17]]]]}),
    )?;
    suite.run("无线箱首次交付", &store, &ProbeSpec::problem(), 200, true)?;
    store.apply(&Action::Storage(1, true))?;
    suite.run("箱仓储模式", &store, &ProbeSpec::problem(), 4, true)?;

    // A box returns more ore than the outlet took. Subsequent steps may
    // consume the surplus before the first Store becomes necessary again.
    let mut h = raw.history().to_vec();
    h.push(Event::Build(7, Kind::协议储存箱));
    let mut with_box = base(
        &h,
        vec![3, 7],
        raw.0.params.ports.clone(),
        vec![(7, 0)],
        raw.snapshot(),
    )?;
    with_box.apply(&Action::Put(7, 源矿, 6))?;
    suite.run("原料先回流再耗尽", &with_box, &standard, 2048, true)?;
    Ok(())
}
