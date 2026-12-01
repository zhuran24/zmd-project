use crate::{CAP, Id, Item, LegalBase, ProbeSpec, Target, dwell::Dwell, probe, sketch::Sketch};
use endfield_sim::Action;
use serde_json::{Map, Value, json};
use std::panic::{AssertUnwindSafe, catch_unwind, set_hook, take_hook};
use std::sync::{
    OnceLock,
    atomic::{AtomicUsize, Ordering},
};
use std::thread;

pub(crate) const HOLD_STEPS: [usize; 2] = [4_000, 40_000];

struct Inputs<'a> {
    sketch: &'a Sketch,
    start: &'a LegalBase,
    feed: &'a [Item],
    product: Item,
    spec: &'a ProbeSpec,
    target: &'a Target,
    boxes: &'a [Id],
}

struct HoldReport {
    held: Value,
    after: Value,
}

enum Check {
    Offline(Value),
    Warehouse([HoldReport; 2]),
    Storage([HoldReport; 2]),
}

fn hold_checks(input: &Inputs<'_>, warehouse_full: bool) -> [HoldReport; 2] {
    let mut base = input.start.clone();
    if warehouse_full {
        let n = base.warehouse(input.product);
        base.apply(&Action::Store(input.product, CAP - n)).unwrap();
    } else {
        for &id in input.boxes {
            base.apply(&Action::Storage(id, true)).unwrap();
        }
    }

    let start_stock = base.warehouse(input.product);
    let mut dwell = Dwell::new(&base);
    HOLD_STEPS.map(|steps| {
        let held = dwell.readout(&mut base, input.feed, input.product, start_stock, steps);
        let mut released = base.clone();
        if warehouse_full {
            released
                .apply(&Action::Retrieve(input.product, CAP))
                .unwrap();
        } else {
            for &id in input.boxes {
                released.apply(&Action::Storage(id, false)).unwrap();
            }
        }
        let (after, _) = probe(&released, input.spec, input.product, input.target);
        HoldReport { held, after }
    })
}

fn offline_orders(order: &[Id]) -> [Vec<Id>; 6] {
    let mut seed = 20261201u64;
    std::array::from_fn(|k| {
        let mut order = order.to_vec();
        if k == 1 {
            order.reverse();
        } else if k > 1 {
            for i in (1..order.len()).rev() {
                seed = seed
                    .wrapping_mul(6364136223846793005)
                    .wrapping_add(1442695040888963407);
                let j = (seed >> 33) as usize % (i + 1);
                order.swap(i, j);
            }
        }
        order
    })
}

fn offline(input: &Inputs<'_>, order: &[Id]) -> Value {
    let events = input
        .sketch
        .site
        .history(order, &Default::default())
        .unwrap();
    if input.start.offline_is_noop(&events) {
        return probe(input.start, input.spec, input.product, input.target).0;
    }
    let mut base = input.start.clone();
    match base.apply(&Action::Offline(events)) {
        Err(e) => json!({"离线重建": format!("失败：{e}")}),
        Ok(()) => probe(&base, input.spec, input.product, input.target).0,
    }
}

/// Each check owns its cursor. The caller thread also works on the queue.
fn run_jobs<const N: usize, T: Send + Sync>(work: impl Fn(usize) -> T + Sync) -> [T; N] {
    let workers = thread::available_parallelism().map_or(1, |n| n.get().min(4));
    let next = AtomicUsize::new(0);
    let results: [OnceLock<T>; N] = std::array::from_fn(|_| OnceLock::new());
    let worker = || {
        loop {
            let index = next.fetch_add(1, Ordering::Relaxed);
            let Some(slot) = results.get(index) else {
                break;
            };
            slot.get_or_init(|| work(index));
        }
    };
    thread::scope(|scope| {
        for _ in 1..workers {
            scope.spawn(&worker);
        }
        worker();
    });
    results.map(|slot| slot.into_inner().expect("finished check"))
}

pub(crate) fn run(
    sketch: &Sketch,
    start: &LegalBase,
    feed: &[Item],
    product: Item,
    spec: &ProbeSpec,
    target: &Target,
    boxes: &[Id],
    report: &mut Map<String, Value>,
) -> bool {
    let input = Inputs {
        sketch,
        start,
        feed,
        product,
        spec,
        target,
        boxes,
    };

    // A speculative failure must be replayed on the main thread, in the original
    // order. Hold all diagnostics until every check finishes. The CLI owns all
    // threads here, so we can silence the panic hook until the workers have joined.
    let hook = take_hook();
    set_hook(Box::new(|_| {}));
    let checked = catch_unwind(AssertUnwindSafe(|| {
        let orders = offline_orders(&sketch.order);
        run_jobs::<8, _>(|i| match i {
            // The five rebuilds tend to dominate the large layouts.
            0..=4 => Check::Offline(offline(&input, &orders[i + 1])),
            5 => Check::Warehouse(hold_checks(&input, true)),
            6 => Check::Storage(hold_checks(&input, false)),
            7 => Check::Offline(offline(&input, &orders[0])),
            _ => unreachable!(),
        })
    }));
    set_hook(hook);
    let Ok(
        [
            o1,
            o2,
            o3,
            o4,
            o5,
            Check::Warehouse(warehouse),
            Check::Storage(storage),
            o0,
        ],
    ) = checked
    else {
        return false;
    };

    let mut jams = Vec::with_capacity(4);
    for (i, (warehouse, storage)) in warehouse.into_iter().zip(storage).enumerate() {
        let steps = HOLD_STEPS[i];
        eprintln!("仓满 {steps} {} {}", warehouse.held, warehouse.after);
        jams.push(json!({"堵法": "仓库满", "堵住": warehouse.held, "放开后": warehouse.after}));
        eprintln!("仓储模式 {steps} {} {}", storage.held, storage.after);
        jams.push(json!({"堵法": "储存箱仓储模式", "堵住": storage.held, "放开后": storage.after}));
    }
    report.insert("堵满后放开".into(), json!(jams));

    let labels = ["原序", "倒序", "随机", "随机", "随机", "随机"];
    let offline = [o0, o1, o2, o3, o4, o5]
        .into_iter()
        .zip(labels)
        .enumerate()
        .map(|(k, (check, label))| {
            let Check::Offline(res) = check else {
                unreachable!()
            };
            eprintln!("离线 {k} {res}");
            json!({"先后": label, "结果": res})
        })
        .collect::<Vec<_>>();
    report.insert("离线重建".into(), json!(offline));
    true
}
