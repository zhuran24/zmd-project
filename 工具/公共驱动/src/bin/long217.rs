use endfield_sim::{
    Action::{self, Store},
    Item, LegalBase,
    probe::{ProbeReport, ProbeSpec, probe_cycle},
};
use logic_fixture::{CAP, ORES, PRODUCTS, logical, step};
use serde_json::{Value, json};
use std::{collections::VecDeque, env, fs, time::Instant};
#[rustfmt::skip] // Keep the frozen source coordinates in panic diagnostics.
fn cycle(base: &LegalBase, spec: &ProbeSpec) -> (Value, LegalBase) {
    let ProbeReport::Cycled { entry_step, period_steps, cycle_deliveries, cycle_base } =
        probe_cycle(base, spec, 60_000).unwrap()
    else { panic!("cycle not found"); };
    (json!([entry_step, period_steps, cycle_deliveries]), cycle_base)
}
#[rustfmt::skip] // The frozen CLI reports these input checks by file, line, and column.
fn main() {
    let args: Vec<_> = env::args().collect();
    let t = Instant::now();
    let doc = serde_json::from_slice(&fs::read(&args[1]).unwrap()).unwrap();
    let mut f = logical(&doc);
    for item in [Item::源矿, Item::蓝铁矿, Item::荞花, Item::砂叶, Item::荞花种子, Item::砂叶种子] {
        f.base.apply(&Store(item, CAP - f.base.warehouse(item))).unwrap();
    }
    f.base.apply(&Action::Switch(f.terminals.clone(), false)).unwrap();
    for _ in 0..1000 { step(&mut f.base); }
    f.base.apply(&Action::Switch(f.terminals, true)).unwrap();
    let spec = ProbeSpec::new(ORES.to_vec(), PRODUCTS.to_vec()).unwrap();
    let (normal, mut b) = cycle(&f.base, &spec);
    eprintln!("setup_warm_probe_s {:.9} {normal}", t.elapsed().as_secs_f64());
    let full = fill(&mut b, !f.product_pickups);
    let (full_state, quiet_elapsed, quiet_state) = quiet_window(&mut b, full);
    let recovery_start = Instant::now();
    let (recovery, recovered) = cycle(&b, &spec);
    eprintln!("recovery_s {:.9}", recovery_start.elapsed().as_secs_f64());
    println!("{}", json!({
        "normal":normal, "first_full":full, "after_full_quiet_window_end":quiet_elapsed,
        "full_snapshot":full_state, "quiet_snapshot":quiet_state,
        "recovery":recovery, "recovered_snapshot":recovered.snapshot()
    }));
    eprintln!("work_s {:.9}", t.elapsed().as_secs_f64());
}
fn quiet_window(b: &mut LegalBase, full: [usize; 2]) -> (Value, usize, Value) {
    assert!(full.iter().all(|&n| n > 0));
    let full_state = b.snapshot();
    let (quiet, mut quiet_elapsed) = (Instant::now(), 0);
    loop {
        let before = b.clone();
        let mut same_cargo_and_batch = true;
        for _ in 0..40 {
            step(b);
            same_cargo_and_batch = same_cargo_and_batch && b.same_cargo_and_batches(&before);
        }
        quiet_elapsed += 40;
        if same_cargo_and_batch && b.same_runtime_state(&before, &[]) {
            break;
        }
        assert!(quiet_elapsed <= 200_000);
    }
    eprintln!(
        "quiet_s {:.9} step {quiet_elapsed}",
        quiet.elapsed().as_secs_f64()
    );
    (full_state, quiet_elapsed, b.snapshot())
}

const LIMIT: usize = 20_000_000;
const PROGRESS_EVERY: usize = 200_000;
const SAMPLE_EVERY: usize = 40;
const SAMPLES: usize = 16;

fn fill(base: &mut LegalBase, project: bool) -> [usize; 2] {
    let clock = Instant::now();
    let mut full = [0, 0];
    let mut growing = PRODUCTS.to_vec();
    let mut samples: VecDeque<(usize, LegalBase)> = VecDeque::with_capacity(SAMPLES);
    let mut n = 0;
    if project {
        samples.push_back((0, base.clone()));
    }

    while n < LIMIT {
        step(base);
        n += 1;
        let mut at_boundary = false;
        for (i, x) in PRODUCTS.into_iter().enumerate() {
            if full[i] == 0 && base.warehouse(x) == CAP {
                full[i] = n;
                at_boundary = true;
                eprintln!("full_{i}_s {:.9} step {n}", clock.elapsed().as_secs_f64());
            }
        }
        if full.iter().all(|&n| n != 0) {
            break;
        }
        if n.is_multiple_of(PROGRESS_EVERY) {
            eprintln!("progress_s {:.9} step {n}", clock.elapsed().as_secs_f64());
        }
        if !project {
            continue;
        }
        if at_boundary {
            growing.retain(|&x| base.warehouse(x) != CAP);
            samples.clear();
        }
        if !n.is_multiple_of(SAMPLE_EVERY) {
            continue;
        }

        // The ignored products have no pickup targets, so their stock only
        // increases. Staying strictly below CAP at the end of a repeated
        // period also keeps every transfer within capacity during that period.
        if let Some((at, anchor)) = samples
            .iter()
            .rev()
            .find(|(_, candidate)| base.same_runtime_state(candidate, &growing))
        {
            let period = n - at;
            let mut periods = (LIMIT - n) / period;
            let mut changes = Vec::with_capacity(growing.len());
            for &x in &growing {
                let stock = base.warehouse(x);
                let change = stock - anchor.warehouse(x);
                #[allow(clippy::manual_checked_ops)] // A zero change has no capacity bound.
                if change != 0 {
                    periods = periods.min((CAP - 1 - stock) / change);
                }
                changes.push((x, change));
            }
            if periods != 0 {
                for (x, change) in changes {
                    base.apply(&Action::Store(x, periods * change)).unwrap();
                }
                let jumped = n + periods * period;
                for checkpoint in (n / PROGRESS_EVERY + 1)..=(jumped / PROGRESS_EVERY) {
                    let milestone = checkpoint * PROGRESS_EVERY;
                    eprintln!(
                        "progress_s {:.9} step {milestone}",
                        clock.elapsed().as_secs_f64()
                    );
                }
                n = jumped;
                samples.clear();
            }
        }
        if samples.len() == SAMPLES {
            samples.pop_front();
        }
        samples.push_back((n, base.clone()));
    }
    full
}
