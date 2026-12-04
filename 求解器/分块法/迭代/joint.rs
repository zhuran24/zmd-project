//! 物理施工清单的双品探针。公共 ip-check 仍逐个成品运行。
use endfield_sim::{
    Action, Item, LegalBase, Res,
    probe::{ProbeReport, ProbeSpec, meets_problem_target, probe_cycle},
    sketch,
};
use serde_json::{Value, json};
use std::{env, fs};

const ORES: [Item; 2] = [Item::蓝铁矿, Item::源矿];
const GOODS: [Item; 2] = [Item::高容谷地电池, Item::精选荞愈胶囊];
const CAP: usize = 80_000;

fn refill(base: &mut LegalBase, item: Item) -> Res<()> {
    let missing = CAP - base.warehouse(item);
    if missing > 0 {
        base.apply(&Action::Store(item, missing))?;
    }
    Ok(())
}

fn probe(base: &LegalBase) -> Res<(Value, Option<LegalBase>)> {
    match probe_cycle(base, &ProbeSpec::problem(), 160_000)? {
        ProbeReport::Cycled {
            entry_step,
            period_steps,
            cycle_deliveries,
            cycle_base,
        } => {
            let counts = GOODS.map(|item| cycle_deliveries.iter().find(|r| r.0 == item).unwrap().1);
            let pass = meets_problem_target(period_steps, counts[0], counts[1]);
            Ok((
                json!({"入环步": entry_step,"周期": period_steps,"交付": counts,"通过": pass}),
                Some(cycle_base),
            ))
        }
        ProbeReport::Unsettled {
            steps_run,
            total_deliveries,
            ..
        } => Ok((
            json!({"未入环":steps_run,"累计":total_deliveries,"通过":false}),
            None,
        )),
    }
}

fn verify(doc: &Value) -> Res<Value> {
    let sk = sketch::assemble(doc)?;
    let mut start = sk.base.clone();
    for item in [
        Item::蓝铁矿,
        Item::源矿,
        Item::砂叶,
        Item::砂叶种子,
        Item::荞花,
        Item::荞花种子,
    ] {
        refill(&mut start, item)?;
    }
    let (first, steady) = probe(&start)?;
    let mut report = json!({"首测":first,"通过":false});
    let Some(steady) = steady else {
        return Ok(report);
    };
    if first["通过"] != true {
        return Ok(report);
    }
    let mut pass = true;
    let mut jams = Vec::new();
    for blocked in [[true, true], [true, false], [false, true]] {
        let mut base = steady.clone();
        for (i, item) in GOODS.into_iter().enumerate() {
            if blocked[i] {
                refill(&mut base, item)?;
            }
        }
        for step in 1..=40_000 {
            base.step();
            for item in ORES {
                refill(&mut base, item)?;
            }
            for (i, item) in GOODS.into_iter().enumerate() {
                let n = base.warehouse(item);
                if !blocked[i] && n > 0 {
                    base.apply(&Action::Retrieve(item, n))?;
                }
            }
            if step == 4_000 || step == 40_000 {
                let mut released = base.clone();
                for (i, item) in GOODS.into_iter().enumerate() {
                    if blocked[i] {
                        released.apply(&Action::Retrieve(item, CAP))?;
                    }
                }
                let (after, _) = probe(&released)?;
                pass &= after["通过"] == true;
                jams.push(json!({"堵仓":blocked,"步":step,"放开后":after}));
            }
        }
    }
    let mut offline = Vec::new();
    let mut seed = 20261201u64;
    for k in 0..6 {
        let mut order = sk.order.clone();
        if k == 1 {
            order.reverse();
        }
        if k > 1 {
            for i in (1..order.len()).rev() {
                seed = seed
                    .wrapping_mul(6364136223846793005)
                    .wrapping_add(1442695040888963407);
                order.swap(i, (seed >> 33) as usize % (i + 1));
            }
        }
        let mut rebuilt = steady.clone();
        rebuilt.apply(&Action::Offline(
            sk.site.history(&order, &Default::default())?,
        ))?;
        let (res, _) = probe(&rebuilt)?;
        pass &= res["通过"] == true;
        offline.push(res);
    }
    report["堵放"] = json!(jams);
    report["重建"] = json!(offline);
    report["通过"] = json!(pass);
    Ok(report)
}

fn main() -> Result<(), Box<dyn std::error::Error>> {
    let args: Vec<_> = env::args_os().skip(1).collect();
    if args.len() != 2 {
        return Err("用法：双品探针 清单 输出".into());
    }
    let doc = serde_json::from_slice(&fs::read(&args[0])?)?;
    fs::write(&args[1], serde_json::to_vec_pretty(&verify(&doc)?)?)?;
    Ok(())
}
