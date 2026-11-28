//! Record every operation executed by Brent, including both location cursors.
//! A cursor jump starts a new v1 segment with the actual source snapshot.
use super::*;
use crate::{Counter, CounterPolicy, Event, Kind, Parameters, site_input::columns, state::State};
use serde_json::{Value, json};
use std::{fs, path::PathBuf};

#[path = "probe_cases.rs"]
mod cases;

fn segment(base: &LegalBase) -> Value {
    let p = &base.0.params;
    let mut row = columns(base.history().to_vec(), &p.powered, &p.ports);
    row["未定"] = json!({
        "改设定后的计数":[p.on_change.count,p.on_change.quotas],
        "离线后的计数":[p.on_offline.count,p.on_offline.quotas],
        "传输排在几组之后": p.transfer_after, "输入判定都没货时":"每步判两次",
    });
    row["状态"] = base.snapshot();
    row["操作"] = json!([]);
    row["期望"] = json!([]);
    row
}

fn report_json(report: &ProbeReport, original: &LegalBase) -> Value {
    match report {
        ProbeReport::Cycled {
            entry_step,
            period_steps,
            cycle_deliveries,
            cycle_base,
        } => {
            assert_eq!(cycle_base.history(), original.history());
            json!({"cycle":[entry_step,period_steps], "deliveries":cycle_deliveries,
                   "state":cycle_base.snapshot()})
        }
        ProbeReport::Unsettled {
            steps_run,
            total_deliveries,
            drifting_warehouse_items,
            end_base,
        } => {
            assert_eq!(end_base.history(), original.history());
            json!({"steps":steps_run, "deliveries":total_deliveries,
                   "drift":drifting_warehouse_items, "state":end_base.snapshot()})
        }
    }
}

struct Suite {
    dir: PathBuf,
    manifest: Vec<Value>,
    seed: u64,
    comparisons: [usize; 2],
}

impl Suite {
    fn write(&self, name: &str, data: &Value) {
        fs::write(self.dir.join(format!("{name}.json")), data.to_string()).unwrap();
    }

    fn random(&mut self) -> usize {
        self.seed ^= self.seed << 13;
        self.seed ^= self.seed >> 7;
        self.seed ^= self.seed << 17;
        self.seed as usize
    }

    fn check_equality(&mut self, base: &LegalBase) -> Res<()> {
        let mut cursor = base.clone();
        let mut samples = vec![];
        for _ in 0..32 {
            for _ in 0..self.random() % 8 {
                cursor.step();
            }
            let snapshot = cursor.snapshot();
            let reloaded = State::load(&snapshot, &base.0.tables)?;
            assert!(reloaded == cursor.0.state);
            self.comparisons[1] += 1;
            samples.push((reloaded, snapshot));
        }
        for _ in 0..128 {
            let (a, x) = &samples[self.random() % samples.len()];
            let (b, y) = &samples[self.random() % samples.len()];
            assert_eq!(a == b, x == y);
            self.comparisons[usize::from(x == y)] += 1;
        }
        Ok(())
    }

    fn run(
        &mut self,
        name: &str,
        base: &LegalBase,
        spec: &ProbeSpec,
        budget: u64,
        expect_cycle: bool,
    ) -> Res<ProbeReport> {
        self.check_equality(base)?;
        let initial = segment(base);
        let mut rows = vec![initial.clone()];
        let mut last = base.snapshot();
        let report = run_probe(base, spec, budget, |command, cursor| {
            let before = cursor.snapshot();
            if before != last {
                let mut next = initial.clone();
                next["状态"] = before;
                rows.push(next);
            }
            let op = match command {
                Command::Step => json!(["走", 1]),
                Command::Store(x, n) => json!(["入库", x, n]),
                Command::Retrieve(x, n) => json!(["出库", x, n]),
            };
            command.execute(cursor)?;
            last = cursor.snapshot();
            let row = rows.last_mut().unwrap();
            row["操作"].as_array_mut().unwrap().push(op);
            row["期望"].as_array_mut().unwrap().push(last.clone());
            Ok(())
        })?;
        let result = report_json(&report, base);
        assert_eq!(result.get("cycle").is_some(), expect_cycle, "{name}");
        let public = probe_cycle(base, spec, budget)?;
        assert_eq!(result, report_json(&public, base), "{name}");
        assert_eq!(initial, segment(base), "caller state changed: {name}");
        // v1 has no implicit step-zero output. Observe that state in a separate
        // segment so Python can seed its seen table from live Lean output, even
        // for an empty trace or a trajectory with no initial residues.
        let mut observe = initial;
        observe["操作"] = json!([["入库", Item::源矿, 0]]);
        observe["期望"] = json!([base.snapshot()]);
        rows.insert(0, observe);
        self.write(name, &json!({"版本":1, "段":rows}));
        self.manifest
            .push(json!({"name":name, "replenish":spec.replenish(),
            "collect":spec.collect(), "budget":budget, "report":result}));
        Ok(report)
    }
}

#[test]
#[ignore = "验收/probe_diff.py 生成 v1 指令并从 Lean 输出对账"]
fn export() -> Res<()> {
    let dir = PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("验收/随机输入/第三阶段/探针");
    fs::create_dir_all(&dir).unwrap();
    let mut suite = Suite {
        dir,
        manifest: vec![],
        seed: 0xc20261128,
        comparisons: [0, 0],
    };
    cases::generate(&mut suite)?;
    assert!(suite.comparisons.iter().all(|&n| n > 0));
    let [unequal, equal] = suite.comparisons;
    println!("随机走步状态比较：相等 {equal} 次，不等 {unequal} 次，0 分歧");
    suite.write("清单", &json!(suite.manifest));
    Ok(())
}

#[test]
fn specification_and_targets() -> Res<()> {
    use Item::*;
    let spec = ProbeSpec::new(
        vec![蓝铁矿, 源矿, 蓝铁矿],
        vec![精选荞愈胶囊, 高容谷地电池, 精选荞愈胶囊],
    )?;
    assert_eq!(spec, ProbeSpec::problem());
    assert_eq!(spec.replenish(), &[源矿, 蓝铁矿]);
    assert_eq!(spec.collect(), &[高容谷地电池, 精选荞愈胶囊]);
    assert!(ProbeSpec::new(vec![源矿], vec![蓝铁矿, 源矿]).is_err());
    for (period, battery, capsule, expected) in [
        (480, 36, 33, true),
        (481, 36, 33, false),
        (481, 36, 99, false),
        (481, 99, 33, false),
        (240, 18, 16, false),
        (240, 18, 17, true),
        (240, 17, 17, false),
        (u64::MAX, u64::MAX, u64::MAX, true),
        (u64::MAX, u64::MAX, 0, false),
    ] {
        assert_eq!(meets_problem_target(period, battery, capsule), expected);
    }
    Ok(())
}

#[test]
#[should_panic(expected = "周期须为正")]
fn zero_period_is_a_caller_error() {
    meets_problem_target(0, u64::MAX, u64::MAX);
}

#[test]
fn stock_errors_and_exact_brent_budget() -> Res<()> {
    use Item::*;
    let spec = ProbeSpec::new(vec![源矿], vec![源石粉末])?;
    let mut many = vec![Event::Build(0, Kind::协议核心)];
    many.extend((1..=47).map(|id| Event::Build(id, Kind::仓库取货口)));
    for (events, n, minimum) in [(&[][..], 51, 52), (&many[..], 52, 53)] {
        let b = cases::base(
            events,
            vec![],
            vec![],
            vec![],
            json!({"仓库":[[源矿,n],[源石粉末,2]]}),
        )?;
        let before = b.snapshot();
        let Err(err) = probe_cycle(&b, &spec, 0) else {
            panic!("insufficient stock")
        };
        assert!(err.contains(&minimum.to_string()));
        assert_eq!(b.snapshot(), before);
    }
    let one_missing = cases::base(
        &[],
        vec![],
        vec![],
        vec![],
        json!({"仓库":[[源矿,52],[高容谷地电池,1]]}),
    )?;
    let Err(err) = probe_cycle(&one_missing, &ProbeSpec::problem(), 20) else {
        panic!("missing second raw material");
    };
    assert!(err.contains("蓝铁矿"));
    let b = cases::base(
        &[Event::Build(0, Kind::物品准入口)],
        vec![],
        vec![],
        vec![],
        json!({}),
    )?;
    let spec = ProbeSpec::new(vec![], vec![])?;
    for budget in 0..7 {
        assert!(
            matches!(probe_cycle(&b,&spec,budget)?,ProbeReport::Unsettled {steps_run,..} if steps_run == budget)
        );
    }
    assert!(matches!(
        probe_cycle(&b, &spec, 7)?,
        ProbeReport::Cycled {
            entry_step: 0,
            period_steps: 4,
            ..
        }
    ));
    Ok(())
}
