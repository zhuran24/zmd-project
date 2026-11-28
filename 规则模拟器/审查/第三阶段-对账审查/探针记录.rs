use super::*;
use crate::Channel;
use Item::*;
use Kind::*;
use std::collections::BTreeMap;

fn work() -> PathBuf {
    PathBuf::from(std::env::var_os("AUDIT_WORK").unwrap())
}

include!("跨布局.rs");

// Material flows through both arms of the diamond before the machine.
// A second core outlet can feed another ingredient into the same machine.
fn network(machine: Kind, feeds: &[Item], sink_box: bool, split: bool) -> Res<LegalBase> {
    let mut events = vec![];
    let mut powered = vec![2];
    let mut boxes = vec![];
    let mut edges = vec![(0, 1), (2, 3)];
    let mut units = vec![(0, 协议核心), (1, 物品准入口), (2, machine), (3, 传送带)];
    let mut ports = vec![(Channel(0, 1), 0)];
    if split {
        units.extend([(4, 分流器), (5, 传送带), (6, 传送带), (7, 汇流器)]);
        edges.extend([(1, 4), (4, 5), (4, 6), (5, 7), (6, 7), (7, 2)]);
    } else {
        edges.push((1, 2));
    }
    if sink_box {
        units.push((8, 协议储存箱));
        edges.push((3, 8));
        powered.push(8);
        boxes.push((8, 1));
    } else {
        edges.push((3, 0));
    }
    if feeds.len() == 2 {
        units.push((9, 传送带));
        edges.extend([(0, 9), (9, 2)]);
        ports.push((Channel(0, 9), 1));
    }
    for (u, k) in units {
        events.push(Event::Build(u, k));
    }
    for (a, b) in edges {
        events.push(Event::Connect(Channel(a, b)));
    }
    let mut base = cases::base(&events, powered, ports, boxes, json!({}))?;
    for (i, &x) in feeds.iter().enumerate() {
        base.apply(&Action::Store(x, 73))?;
        base.apply(&Action::Target(0, i, Some(x)))?;
    }
    Ok(base)
}

fn record(name: &str, base: &LegalBase, spec: &ProbeSpec, budget: u64) -> Res<()> {
    let mut initial = segment(base);
    initial.as_object_mut().unwrap().remove("期望");
    let mut track = initial.clone();
    let mut observe = initial.clone();
    observe["操作"] = json!([["入库", 源矿, 0]]);
    let mut segments = vec![observe];
    let mut previous = base.snapshot();
    let mut lines = vec![previous.clone()];
    let mut classes = BTreeMap::new();
    let mut counts = [0u64; 2];
    let result = run_probe(base, spec, budget, |cmd, cursor| {
        let before = cursor.snapshot();
        if before != previous {
            segments.push(std::mem::replace(&mut track, initial.clone()));
            track["状态"] = before;
        }
        let op = match cmd {
            Command::Step => json!(["走", 1]),
            Command::Store(x, n) => json!(["入库", x, n]),
            Command::Retrieve(x, n) => json!(["出库", x, n]),
        };
        track["操作"].as_array_mut().unwrap().push(op);
        cmd.execute(cursor)?;
        previous = cursor.snapshot();
        // Compare every post-command state with one representative of EVERY
        // prior equivalence class on this trajectory, including cursor jumps.
        let key = previous.to_string();
        for (k, s) in &classes {
            let equal = *s == cursor.0.state;
            assert_eq!(equal, k == &key);
            counts[usize::from(equal)] += 1;
        }
        classes.entry(key).or_insert_with(|| cursor.0.state.clone());
        lines.push(previous.clone());
        Ok(())
    })?;
    segments.push(track);
    let report = report_json(&result, base);
    assert_eq!(report_json(&probe_cycle(base, spec, budget)?, base), report);
    assert_eq!(initial["状态"], base.snapshot());
    let dump = |suffix: &str, data: Value| {
        fs::write(
            work().join(format!("{name}.{suffix}.json")),
            data.to_string(),
        )
        .unwrap()
    };
    dump("v1", json!({"版本":1,"段":segments}));
    dump("rows", json!(lines));
    dump(
        "meta",
        json!({"raw":spec.replenish(),"outputs":spec.collect(),
        "budget":budget,"report":report,"eq":counts}),
    );
    Ok(())
}

#[test]
fn new_networks() -> Res<()> {
    let recipes: &[(Kind, &[Item], Item)] = &[
        (塑形机, &[钢块], 钢质瓶),
        (配件机, &[钢块], 钢制零件),
        (种植机, &[砂叶种子], 砂叶),
        (研磨机, &[源石粉末, 砂叶粉末], 致密源石粉末),
        (封装机, &[钢制零件, 致密源石粉末], 高容谷地电池),
        (灌装机, &[钢质瓶, 细磨荞花粉末], 精选荞愈胶囊),
    ];
    for (i, &(machine, feeds, output)) in recipes.iter().enumerate() {
        let spec = ProbeSpec::new(feeds.to_vec(), vec![output])?;
        for variant in 0..2 {
            let mut base = network(machine, feeds, variant == 1, variant == 0)?;
            base.apply(&Action::Store(output, 9 + i))?;
            if variant == 1 {
                base.apply(&Action::SetGate(1, Some(feeds[0]), None, Some(2)))?;
            }
            record(&format!("{machine:?}-{variant}"), &base, &spec, 30000)?;
        }
    }
    let mut long = network(配件机, &[钢块], false, true)?;
    long.apply(&Action::SetGate(1, Some(钢块), Some(89), Some(3)))?;
    let spec = ProbeSpec::new(vec![钢块], vec![钢制零件])?;
    record("封口前", &long, &spec, 155)?;
    record("封口后", &long, &spec, 12000)?;
    let mut box_base = network(采种机, &[荞花], true, false)?;
    box_base.apply(&Action::Put(8, 荞花, 17))?;
    record(
        "采种回流",
        &box_base,
        &ProbeSpec::new(vec![荞花], vec![荞花种子])?,
        30000,
    )?;
    // Explicit time horizon with simultaneous replenishment, positive delivery
    // and the unlisted material arriving at the warehouse via wireless.
    box_base.apply(&Action::Put(8, 砂叶, 5))?;
    record(
        "无线混料",
        &box_base,
        &ProbeSpec::new(vec![荞花], vec![荞花种子])?,
        101,
    )?;
    Ok(())
}
