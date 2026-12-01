//! 仅作单轨迹探针，不作布局合格证明。调用方给出已调试的正式基地。
//! 每步按耗补给并取走全部指定产物。满仓停收再恢复及离线重排由调用方另行考察。
use crate::{Action, Item, LegalBase, Res, model::ITEMS};

/// Both lists are kept in item order and contain each item at most once.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct ProbeSpec {
    replenish: Vec<Item>,
    collect: Vec<Item>,
}
impl ProbeSpec {
    pub fn new(mut replenish: Vec<Item>, mut collect: Vec<Item>) -> Res<Self> {
        replenish.sort();
        replenish.dedup();
        collect.sort();
        collect.dedup();
        if let Some(item) = replenish.iter().find(|x| collect.contains(x)) {
            return Err(format!("{item:?} 同时列入补给与收计"));
        }
        Ok(Self { replenish, collect })
    }

    pub fn problem() -> Self {
        use Item::*;
        Self::new(vec![源矿, 蓝铁矿], vec![高容谷地电池, 精选荞愈胶囊])
            .expect("题面原料与产物无交集")
    }

    pub fn replenish(&self) -> &[Item] {
        &self.replenish
    }
    pub fn collect(&self) -> &[Item] {
        &self.collect
    }
}

/// Does one period meet both problem delivery rates? The period must be positive:
/// a cycle always has one, so zero is a caller error and stops here instead of
/// reading as "below target".
pub fn meets_problem_target(period_steps: u64, battery: u64, capsule: u64) -> bool {
    assert!(period_steps > 0, "周期须为正");
    let steps = u128::from(period_steps);
    u128::from(battery) * 40 >= 3 * steps && u128::from(capsule) * 160 >= 11 * steps
}

/// 仅作单轨迹探针，不作布局合格证明。交付表按物品枚举顺序列出所有指定产物，包括交付量为零的项。
pub enum ProbeReport {
    /// The first state of the cycle and deliveries over one whole period from it.
    Cycled {
        entry_step: u64,
        period_steps: u64,
        cycle_deliveries: Vec<(Item, u64)>,
        cycle_base: LegalBase,
    },
    /// Brent did not detect a cycle within the search budget. This can reflect
    /// warehouse drift or a short budget (detection can take about 3·(μ + λ) steps).
    Unsettled {
        steps_run: u64,
        total_deliveries: Vec<(Item, u64)>,
        drifting_warehouse_items: Vec<(Item, usize, usize)>,
        end_base: LegalBase,
    },
}

// These are all the operations a probe can issue. The acceptance replay records
// this same stream, including the separate cursors used to locate the entry.
enum Command {
    Step,
    Store(Item, usize),
    Retrieve(Item, usize),
}
impl Command {
    fn execute(self, base: &mut LegalBase) -> Res<()> {
        match self {
            Self::Step => {
                base.step();
                Ok(())
            }
            Self::Store(x, n) => base.apply(&Action::Store(x, n)),
            Self::Retrieve(x, n) => base.apply(&Action::Retrieve(x, n)),
        }
    }
}

/// 仅作单轨迹探针，不作布局合格证明。
/// Follow the zero-intervention trajectory starting at an already prepared base.
/// Only Brent's search is limited by `max_steps`. Once found, the cycle is
/// located using sparse checkpoints from the same trajectory.
pub fn probe_cycle(base: &LegalBase, spec: &ProbeSpec, max_steps: u64) -> Res<ProbeReport> {
    search::<false>(base, spec, max_steps, Command::execute)
}

// The Lean exporter observes the original complete cursor walk. It compares
// its report to the public checkpointed search on the same initial state.
#[cfg(test)]
fn run_probe(
    base: &LegalBase,
    spec: &ProbeSpec,
    max_steps: u64,
    execute: impl FnMut(Command, &mut LegalBase) -> Res<()>,
) -> Res<ProbeReport> {
    search::<true>(base, spec, max_steps, execute)
}

fn search<const REPLAY: bool>(
    base: &LegalBase,
    spec: &ProbeSpec,
    max_steps: u64,
    mut execute: impl FnMut(Command, &mut LegalBase) -> Res<()>,
) -> Res<ProbeReport> {
    let outlets: usize = base
        .0
        .tables
        .layout
        .built
        .iter()
        .map(|(_, k)| k.outlets())
        .sum();
    let minimum = outlets.max(52);
    let initial_stock = base.0.state.warehouse;
    for &x in &spec.replenish {
        let n = initial_stock[x as usize];
        if n < minimum {
            return Err(format!("{x:?} 起点库存 {n} 低于 {minimum}"));
        }
    }
    let mut start = base.clone();
    for &x in &spec.collect {
        let n = initial_stock[x as usize];
        if n > 0 {
            execute(Command::Retrieve(x, n), &mut start)?;
        }
    }
    let mut advance = |base: &mut LegalBase, mut totals: Option<&mut [(Item, u64)]>| -> Res<()> {
        execute(Command::Step, base)?;
        for &x in &spec.replenish {
            let initial = initial_stock[x as usize];
            let current = base.0.state.warehouse[x as usize];
            if current < initial {
                execute(Command::Store(x, initial - current), base)?;
            }
        }
        for (i, &y) in spec.collect.iter().enumerate() {
            let n = base.0.state.warehouse[y as usize];
            if n > 0 {
                execute(Command::Retrieve(y, n), base)?;
                if let Some(counts) = totals.as_deref_mut() {
                    let count = &mut counts[i].1;
                    *count = count
                        .checked_add(u64::try_from(n).map_err(|e| e.to_string())?)
                        .ok_or("交付件数超过 u64")?;
                }
            }
        }
        Ok(())
    };

    let zero_counts = || spec.collect.iter().map(|&y| (y, 0)).collect::<Vec<_>>();
    let mut total = zero_counts();
    let mut anchor_total = total.clone();
    let mut checkpoints = Checkpoints::new();
    let mut hare = start.clone();
    // All cursors have the same fixed layout and parameters. Only the canonical
    // resident State varies, and its equality is exactly snapshot equality here.
    let mut tortoise = start.0.state.clone();
    let mut power = 1u128;
    let mut lam = 0;
    for searched in 1..=max_steps {
        advance(&mut hare, Some(&mut total))?;
        lam += 1;
        if tortoise == hare.0.state {
            #[cfg(test)]
            if REPLAY {
                return measure_cycle(start, lam, searched, zero_counts(), advance);
            }
            // The search just traversed a whole period. Its aggregate delivery
            // is invariant under rotation to the earliest cycle entry.
            for ((_, n), (_, before)) in total.iter_mut().zip(anchor_total) {
                *n -= before;
            }
            let (entry_step, cycle_base) =
                checkpoints.entry(start, lam, searched, |b| advance(b, None))?;
            return Ok(ProbeReport::Cycled {
                entry_step,
                period_steps: lam,
                cycle_deliveries: total,
                cycle_base,
            });
        }
        if !REPLAY {
            checkpoints.observe(searched, &hare);
        }
        if u128::from(lam) == power {
            if !REPLAY {
                anchor_total.clone_from(&total);
            }
            tortoise = hare.0.state.clone();
            power *= 2;
            lam = 0;
        }
    }
    let drifting_warehouse_items = ITEMS
        .into_iter()
        .filter_map(|x| {
            let a = start.0.state.warehouse[x as usize];
            let b = hare.0.state.warehouse[x as usize];
            (a != b).then_some((x, a, b))
        })
        .collect();
    Ok(ProbeReport::Unsettled {
        steps_run: max_steps,
        total_deliveries: total,
        drifting_warehouse_items,
        end_base: hare,
    })
}

// Checkpoints are at stride, 2*stride, ... (the caller holds step zero).
// Thin them in place when full. Search budgets can be arbitrarily large.
struct Checkpoints {
    stride: u64,
    states: Vec<LegalBase>,
}
impl Checkpoints {
    fn new() -> Self {
        Self {
            stride: 32,
            states: Vec::new(),
        }
    }
    fn observe(&mut self, t: u64, base: &LegalBase) {
        if !t.is_multiple_of(self.stride) {
            return;
        }
        self.states.push(base.clone());
        if self.states.len() == 32 {
            let mut keep = true;
            self.states.retain(|_| {
                keep = !keep;
                keep
            });
            self.stride *= 2;
        }
    }
    fn entry(
        &self,
        start: LegalBase,
        period: u64,
        searched: u64,
        mut advance: impl FnMut(&mut LegalBase) -> Res<()>,
    ) -> Res<(u64, LegalBase)> {
        let sample = |index: u64| {
            if index == 0 {
                &start
            } else {
                &self.states[index as usize - 1]
            }
        };
        let mut restore = |t: u64| -> Res<LegalBase> {
            // The collision step itself was never stored.
            let k = (t / self.stride).min(self.states.len() as u64);
            let mut cursor = sample(k).clone();
            for _ in k * self.stride..t {
                advance(&mut cursor)?;
            }
            Ok(cursor)
        };
        // S[t] == S[t+period] is false strictly before the entry and true
        // thereafter. The last Brent anchor is a known upper bound.
        let mut lo = 0;
        let mut hi = (searched - period) / self.stride + 1;
        while hi - lo > 1 {
            let mid = lo + (hi - lo) / 2;
            let paired = restore(mid * self.stride + period)?;
            if sample(mid).0.state == paired.0.state {
                hi = mid;
            } else {
                lo = mid;
            }
        }
        let mut t = lo * self.stride;
        let mut fast = restore(t + period)?;
        let mut slow = sample(lo).clone();
        while slow.0.state != fast.0.state {
            assert!(t < searched - period, "入口步数超过找周期时走过的步数");
            advance(&mut slow)?;
            advance(&mut fast)?;
            t += 1;
        }
        Ok((t, slow))
    }
}

// Phase two has no search budget. Locate the earliest matching pair, then
// count only the deliveries made while traversing the period from that state.
// The trajectory is deterministic, so the entry lies within the steps phase one
// already walked and one more period returns to it; both are checked.
#[cfg(test)]
fn measure_cycle(
    start: LegalBase,
    period_steps: u64,
    searched: u64,
    mut cycle_deliveries: Vec<(Item, u64)>,
    mut advance: impl FnMut(&mut LegalBase, Option<&mut [(Item, u64)]>) -> Res<()>,
) -> Res<ProbeReport> {
    let mut slow = start.clone();
    let mut fast = start;
    for _ in 0..period_steps {
        advance(&mut fast, None)?;
    }
    let mut entry_step = 0;
    while slow.0.state != fast.0.state {
        assert!(entry_step < searched, "入口步数超过找周期时走过的步数");
        advance(&mut slow, None)?;
        advance(&mut fast, None)?;
        entry_step += 1;
    }

    // Both cursors now hold the entry state. Keep slow for the caller.
    for _ in 0..period_steps {
        advance(&mut fast, Some(&mut cycle_deliveries))?;
    }
    assert!(slow.0.state == fast.0.state, "走完一个周期没有回到入口状态");
    Ok(ProbeReport::Cycled {
        entry_step,
        period_steps,
        cycle_deliveries,
        cycle_base: slow,
    })
}

#[cfg(test)]
#[path = "../验收/probe_replay.rs"]
mod replay;
