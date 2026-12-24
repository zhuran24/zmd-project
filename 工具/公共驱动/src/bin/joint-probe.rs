//! 双成品同时收货与三类堵仓（双满/单电池满/单胶囊满）恢复探针。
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
            let counts = GOODS.map(|item| {
                cycle_deliveries
                    .iter()
                    .find(|r| r.0 == item)
                    .map_or(0, |r| r.1)
            });
            let pass = meets_problem_target(period_steps, counts[0], counts[1]);
            Ok((
                json!({
                    "入环步": entry_step,
                    "周期": period_steps,
                    "交付": counts,
                    "通过": pass
                }),
                Some(cycle_base),
            ))
        }
        ProbeReport::Unsettled {
            steps_run,
            total_deliveries,
            ..
        } => Ok((
            json!({
                "未入环": steps_run,
                "累计": total_deliveries
            }),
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
    let mut report = json!({"首测": first, "堵仓": []});
    let Some(steady) = steady else {
        return Ok(report);
    };
    if first.get("通过") != Some(&json!(true)) {
        report["通过"] = json!(false);
        return Ok(report);
    }
    let mut pass = true;
    let mut undecided = false;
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
                        let cur = released.warehouse(item);
                        if cur > 0 {
                            released.apply(&Action::Retrieve(item, cur))?;
                        }
                    }
                }
                let (after, cyc) = probe(&released)?;
                if cyc.is_none() {
                    undecided = true;
                } else {
                    pass &= after.get("通过") == Some(&json!(true));
                }
                jams.push(json!({"堵仓": blocked, "步": step, "放开后": after}));
            }
        }
    }
    report["堵仓"] = json!(jams);
    if !undecided {
        report["通过"] = json!(pass);
    }
    Ok(report)
}

fn main() {
    let args: Vec<String> = env::args().skip(1).collect();
    let [src, dst] = args.as_slice() else {
        eprintln!("用法: joint-probe <清单.json> <报告.json>");
        std::process::exit(2);
    };
    let doc: Value =
        serde_json::from_str(&fs::read_to_string(src).expect("读清单")).expect("解析JSON");
    let out = match verify(&doc) {
        Ok(v) => v,
        Err(e) => json!({"错误": e, "通过": false}),
    };
    fs::write(
        dst,
        serde_json::to_string_pretty(&out).unwrap()
            + "
",
    )
    .expect("写报告");
}
