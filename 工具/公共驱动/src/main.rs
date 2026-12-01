//! 把翻译好的摆法清单装进规则模拟器真跑：合法、有电、端口接通、产率、堵满后放开能否恢复、离线任意重建先后。
//! 用法：ip-check <清单.json> <输出.json> <补给物品,...> <成品> <每 tick 目标分子> <分母>
use endfield_sim::probe::{ProbeReport, ProbeSpec, probe_cycle};
use endfield_sim::site::PlacementKind;
use endfield_sim::{Action, Id, Item, LegalBase, sketch};
use serde_json::{Value, json};
use std::fs;
mod checks;
const STOCK: usize = 2000;
const CAP: usize = 80_000;
const MAX_STEPS: u64 = 4_000_000;
mod dwell;
fn item(s: &str) -> Item {
    serde_json::from_value(json!(s)).unwrap_or_else(|_| panic!("不认识的物品 {s}"))
}

fn warehouse(base: &LegalBase, x: Item) -> usize {
    base.warehouse(x)
}

/// Restore a minimum stock for each listed item in command-line order.
/// Items already at or above the minimum are left alone.
///
/// Return the number of pieces taken from the external supply. A repeated
/// item adds nothing on its second occurrence because the first occurrence
/// brought it up to the minimum already.
fn top_up(base: &mut LegalBase, feed: &[Item]) -> usize {
    let mut used = 0;
    for &x in feed {
        let n = warehouse(base, x);
        if n < STOCK {
            base.apply(&Action::Store(x, STOCK - n)).expect("补原料");
            used += STOCK - n;
        }
    }
    used
}

struct Target {
    num: u64,
    den: u64,
}
#[rustfmt::skip] // Preserve the source location of the legacy probe failure.
fn probe(base: &LegalBase, spec: &ProbeSpec, product: Item, t: &Target) -> (Value, Option<LegalBase>) {
    match probe_cycle(base, spec, MAX_STEPS).expect("探针") {
        ProbeReport::Cycled {
            entry_step,
            period_steps,
            cycle_deliveries,
            cycle_base,
        } => {
            let d = cycle_deliveries
                .iter()
                .find(|(x, _)| *x == product)
                .map_or(0, |(_, n)| *n);
            let ok = d * 8 * t.den >= t.num * period_steps;
            (
                json!({
                    "进入循环步": entry_step,
                    "周期步数": period_steps,
                    "周期交付": d,
                    "每tick产量": d as f64 * 8.0 / period_steps as f64,
                    "达标": ok,
                }),
                Some(cycle_base),
            )
        }
        ProbeReport::Unsettled {
            steps_run,
            total_deliveries,
            drifting_warehouse_items,
            ..
        } => (
            json!({
                "未检出循环": steps_run,
                "累计交付": format!("{total_deliveries:?}"),
                "漂移": format!("{drifting_warehouse_items:?}"),
            }),
            None,
        ),
    }
}

/// 堵住 steps 步（每步照样补原料），返回堵住期间交付件数、最后 2000 步原料消耗，以及放开前的基地。
fn hold(base: &mut LegalBase, feed: &[Item], product: Item, steps: usize) -> Value {
    let start = warehouse(base, product);
    let mut feed_tail = 0;
    for s in 0..steps {
        base.step();
        let used = top_up(base, feed);
        if s + 2000 >= steps {
            feed_tail += used;
        }
    }
    json!({
        "堵住步数": steps,
        "堵住期间成品入仓": warehouse(base, product) as i64 - start as i64,
        "堵住最后2000步原料出库": feed_tail,
    })
}
#[rustfmt::skip] // Preserve source locations of legacy CLI errors.
fn main() {
    let a: Vec<String> = std::env::args().skip(1).collect();
    let [path, out, feed, product, num, den] = a.as_slice() else {
        panic!("用法 ip-check <清单> <输出> <补给,..> <成品> <分子> <分母>");
    };
    let feed: Vec<Item> = feed.split(',').map(item).collect();
    let product = item(product);
    let t = Target {
        num: num.parse().unwrap(),
        den: den.parse().unwrap(),
    };
    let v: Value = serde_json::from_str(&fs::read_to_string(path).unwrap()).unwrap();
    let mut report = serde_json::Map::new();

    let sk = match sketch::assemble(&v) {
        Ok(s) => s,
        Err(e) => {
            report.insert("组装".into(), json!(format!("失败：{e}")));
            fs::write(out, serde_json::to_string_pretty(&report).unwrap()).unwrap();
            return;
        }
    };
    report.insert("组装".into(), json!("通过（LegalBase：历史合规、端口数合、走得通）"));

    // 有电与端口接通
    let mut unpowered = Vec::new();
    let mut ports = Vec::new();
    let mut boxes: Vec<Id> = Vec::new();
    for p in &sk.placements {
        let needs = matches!(p.kind, PlacementKind::制造(..) | PlacementKind::协议储存箱(_));
        if !needs {
            continue;
        }
        if matches!(p.kind, PlacementKind::协议储存箱(_)) {
            boxes.push(p.id);
        }
        if !sk.site.powered().contains(&p.id) {
            unpowered.push(p.id);
        }
        let c = sk.site.port_contacts(p.id).unwrap();
        let ins = c.iter().filter(|(q, ch)| !q.output && ch.is_some()).count();
        let outs = c.iter().filter(|(q, ch)| q.output && ch.is_some()).count();
        ports.push(json!([p.id, format!("{:?}", p.kind), ins, outs]));
    }
    report.insert("缺电单位".into(), json!(unpowered));
    report.insert("需电单位 [号, 种类, 接通进口数, 接通出口数]".into(), json!(ports));
    report.insert("最大空矩形（只看本模块占格）".into(), json!(format!("{:?}", sk.site.max_empty_rect())));

    let mut base = sk.base.clone();
    top_up(&mut base, &feed);
    let spec = ProbeSpec::new(feed.clone(), vec![product]).unwrap();
    let (first, cyc) = probe(&base, &spec, product, &t);
    eprintln!("首测 {first}");
    report.insert("开局后零干预".into(), first);
    let Some(cyc) = cyc else {
        fs::write(out, serde_json::to_string_pretty(&report).unwrap()).unwrap();
        return;
    };
    if !checks::run(checks::Inputs { sketch: &sk, start: &cyc, feed: &feed, product, spec: &spec, target: &t, boxes: &boxes }, &mut report) {
    // Serial replay after a speculative panic. Keep the legacy diagnostic locations.
    let mut jams = Vec::new();
    for steps in [4_000usize, 40_000] {
        // 仓库满：成品存到 80000，储存箱传不进去
        let mut b = cyc.clone();
        let n = warehouse(&b, product);
        b.apply(&Action::Store(product, CAP - n)).unwrap();
        let held = hold(&mut b, &feed, product, steps);
        b.apply(&Action::Retrieve(product, CAP)).unwrap();
        let (after, _) = probe(&b, &spec, product, &t);
        eprintln!("仓满 {steps} {held} {after}");
        jams.push(json!({"堵法": "仓库满", "堵住": held, "放开后": after}));
        // 储存箱切仓储模式
        let mut b = cyc.clone();
        for &id in &boxes {
            b.apply(&Action::Storage(id, true)).unwrap();
        }
        let held = hold(&mut b, &feed, product, steps);
        for &id in &boxes {
            b.apply(&Action::Storage(id, false)).unwrap();
        }
        let (after, _) = probe(&b, &spec, product, &t);
        eprintln!("仓储模式 {steps} {held} {after}");
        jams.push(json!({"堵法": "储存箱仓储模式", "堵住": held, "放开后": after}));
    }
    report.insert("堵满后放开".into(), json!(jams));

    // 离线后任意先后重建
    let mut seed: u64 = 20261201;
    let mut offline = Vec::new();
    for k in 0..6 {
        let mut order = sk.order.clone();
        if k == 1 {
            order.reverse();
        } else if k > 1 {
            for i in (1..order.len()).rev() {
                seed = seed.wrapping_mul(6364136223846793005).wrapping_add(1442695040888963407);
                let j = (seed >> 33) as usize % (i + 1);
                order.swap(i, j);
            }
        }
        let events = sk.site.history(&order, &Default::default()).unwrap();
        let mut b = cyc.clone();
        let r = b.apply(&Action::Offline(events));
        let res = match r {
            Err(e) => json!({"离线重建": format!("失败：{e}")}),
            Ok(()) => probe(&b, &spec, product, &t).0,
        };
        eprintln!("离线 {k} {res}");
        let label = ["原序", "倒序", "随机", "随机", "随机", "随机"][k];
        offline.push(json!({"先后": label, "结果": res}));
    }
    report.insert("离线重建".into(), json!(offline)); }
    fs::write(out, serde_json::to_string_pretty(&report).unwrap()).unwrap();
}
