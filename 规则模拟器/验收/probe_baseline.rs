//! Release-only baseline. Construct a legal inner network directly from events.
//! Each of 52 outlets feeds four working machines and a wireless storage box.
use endfield_sim::{
    Channel, Counter, CounterPolicy, Event, Id, Item, Kind, LegalBase, Parameters, Res,
    probe::{ProbeReport, ProbeSpec, probe_cycle},
};
use serde_json::json;
use std::time::Instant;

const LANES: usize = 52;
const STEPS: u64 = 10_000;

fn build() -> Res<LegalBase> {
    use Kind::*;
    let mut events = vec![Event::Build(0, 协议核心)];
    let mut powered = vec![];
    let mut ports = vec![];
    let mut targets = vec![];
    let mut boxes = vec![];
    let mut next: Id = 1;
    let mut machines = 0;
    let mut transports = 0;
    for lane in 0..LANES {
        let (source, outlet) = if lane < 6 {
            (0, lane)
        } else {
            let id = next;
            next += 1;
            events.push(Event::Build(id, 仓库取货口));
            (id, 0)
        };
        targets.push(json!([[source, outlet], Item::蓝铁矿]));
        ports.push((Channel(source, next), outlet));
        let mut previous = source;
        // The first span has two belt cells, so repeated settling also runs under load.
        for kind in [
            传送带,
            传送带,
            精炼炉,
            传送带,
            粉碎机,
            传送带,
            精炼炉,
            传送带,
            粉碎机,
            传送带,
            协议储存箱,
        ] {
            events.push(Event::Build(next, kind));
            events.push(Event::Connect(Channel(previous, next)));
            match kind {
                传送带 => transports += 1,
                协议储存箱 => {
                    boxes.push((next, 0));
                    powered.push(next);
                }
                精炼炉 | 粉碎机 => {
                    machines += 1;
                    powered.push(next);
                }
                _ => unreachable!("unexpected fixture unit"),
            }
            previous = next;
            next += 1;
        }
    }
    assert_eq!(
        (machines, transports, ports.len(), boxes.len()),
        (208, 312, 52, 52)
    );
    let policy = CounterPolicy {
        count: Counter::保留,
        quotas: Counter::保留,
    };
    let params = Parameters {
        powered,
        ports,
        transfer_after: boxes,
        on_change: policy,
        on_offline: policy,
    };
    // Blue powder accumulates throughout the measurement and prevents early detection.
    LegalBase::new(
        &events,
        params,
        &json!({
            "仓库": [[Item::源矿, 80000], [Item::蓝铁矿, 80000]], "取货指向": targets,
        }),
    )
}

#[test]
#[ignore = "explicit full-factory release timing"]
fn full_factory() -> Res<()> {
    if cfg!(debug_assertions) {
        return Err("请在 release 下测量".into());
    }
    let base = build()?;
    let mut bare = base.clone();
    let start = Instant::now();
    for _ in 0..STEPS {
        bare.step();
    }
    let step_time = start.elapsed();
    std::hint::black_box(&bare);
    let spec = ProbeSpec::problem();
    let start = Instant::now();
    let report = probe_cycle(&base, &spec, STEPS)?;
    let probe_time = start.elapsed();
    let ProbeReport::Unsettled {
        steps_run,
        drifting_warehouse_items,
        ..
    } = report
    else {
        panic!("baseline must traverse the whole budget");
    };
    assert_eq!(steps_run, STEPS);
    let [(Item::蓝铁粉末, 0, powder)] = drifting_warehouse_items.as_slice() else {
        panic!("unexpected warehouse drift: {drifting_warehouse_items:?}");
    };
    assert!(*powder > 60_000 && *powder < 80_000);
    println!(
        "208 台制造单位，312 格传送带，52 个出矿口（46 个仓库取货口和核心 6 口），52 个无线箱"
    );
    println!(
        "release 平均步时 {:.3} µs（{STEPS} 步共 {:.6} s），探针 {steps_run} 步 {:.6} s，蓝铁粉末净增 {powder}",
        step_time.as_secs_f64() * 1e6 / STEPS as f64,
        step_time.as_secs_f64(),
        probe_time.as_secs_f64()
    );
    Ok(())
}
