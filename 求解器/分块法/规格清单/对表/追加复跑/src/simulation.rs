use crate::{save, spec::Net};
use endfield_sim::{
    Action, Channel, Counter, CounterPolicy, Event, Id, Item, Kind, LegalBase, Parameters, Res,
    probe::{ProbeReport, ProbeSpec, probe_cycle},
};
use serde_json::{Value, json};
use std::collections::{BTreeMap, VecDeque};

const ORES: [Item; 2] = [Item::源矿, Item::蓝铁矿];
const PRODUCTS: [Item; 2] = [Item::高容谷地电池, Item::精选荞愈胶囊];
const CAP: usize = 80_000;
const HOLD: u64 = 40_000;
const TAIL_WINDOW: u64 = 1_600;
const HOLD_WINDOW: u64 = 160;
const OFFLINE_WINDOW: u64 = 160;
const PROBE_BUDGET: u64 = 80_000;

struct Fixture {
    base: LegalBase,
    units: Vec<(Id, Kind)>,
    belts: Vec<(Id, Id, Id)>,
}

fn history(units: &[(Id, Kind)], belts: &[(Id, Id, Id)]) -> Vec<Event> {
    let mut events = Vec::with_capacity(units.len() + 3 * belts.len());
    events.extend(units.iter().map(|&(id, kind)| Event::Build(id, kind)));
    for &(src, belt, dst) in belts {
        events.extend([
            Event::Build(belt, Kind::传送带),
            Event::Connect(Channel(src, belt)),
            Event::Connect(Channel(belt, dst)),
        ]);
    }
    events
}

fn build(net: &Net) -> Res<Fixture> {
    let ids: BTreeMap<_, _> = net
        .units
        .keys()
        .enumerate()
        .map(|(i, name)| (name, i as Id + 1))
        .collect();
    let units: Vec<_> = net
        .units
        .iter()
        .map(|(name, &kind)| (ids[name], kind))
        .collect();
    let mut ports = Vec::new();
    let mut outlets = BTreeMap::<_, VecDeque<_>>::new();
    for (name, port, item) in &net.ore_opening {
        outlets.entry((name, *item)).or_default().push_back(*port);
    }
    let mut belts = Vec::new();
    for (a, b, item, _) in &net.links {
        let id = (units.len() + belts.len() + 1) as Id;
        let src = *ids.get(a).ok_or_else(|| format!("未知起点 {a}"))?;
        let dst = *ids.get(b).ok_or_else(|| format!("未知终点 {b}"))?;
        if net.units[a].outlets() != 0 {
            let port = outlets
                .get_mut(&(a, *item))
                .and_then(VecDeque::pop_front)
                .ok_or_else(|| format!("{a} 缺少 {item:?} 取货端口"))?;
            ports.push((Channel(src, id), port));
        }
        belts.push((src, id, dst));
    }
    if outlets.values().any(|q| !q.is_empty()) {
        return Err("存在未接的取货端口".into());
    }
    ports.sort();
    let keep = CounterPolicy {
        count: Counter::保留,
        quotas: Counter::保留,
    };
    let mut base = LegalBase::new(
        &history(&units, &belts),
        Parameters {
            ports,
            powered: units
                .iter()
                .filter(|(_, k)| k.stock_slots() > 0 || *k == Kind::协议储存箱)
                .map(|(id, _)| *id)
                .collect(),
            transfer_after: units
                .iter()
                .filter(|(_, k)| *k == Kind::协议储存箱)
                .map(|(id, _)| (*id, 0))
                .collect(),
            on_change: keep,
            on_offline: keep,
        },
        &json!({}),
    )?;
    for (name, port, item) in &net.ore_opening {
        base.apply(&Action::Target(ids[name], *port, Some(*item)))?;
    }
    for (name, item, n) in &net.seed_opening {
        base.apply(&Action::Put(ids[name], *item, *n))?;
    }
    // The warehouse starts with the six stocks prescribed in the problem.
    // Only the mineral ports are active; no warehouse seed or crop is used.
    for item in ORES
        .into_iter()
        .chain([Item::荞花, Item::砂叶, Item::荞花种子, Item::砂叶种子])
    {
        base.apply(&Action::Store(item, CAP))?;
    }
    Ok(Fixture { base, units, belts })
}

fn step(base: &mut LegalBase, open: [bool; 2]) -> Res<[u64; 2]> {
    base.step();
    for item in ORES {
        let used = CAP - base.warehouse(item);
        if used > 0 {
            base.apply(&Action::Store(item, used))?;
        }
    }
    let mut got = [0; 2];
    for (i, item) in PRODUCTS.into_iter().enumerate() {
        if open[i] {
            let n = base.warehouse(item);
            if n > 0 {
                base.apply(&Action::Retrieve(item, n))?;
            }
            got[i] = n as u64;
        }
    }
    Ok(got)
}

fn rates(net: &Net, steps: u64, got: [u64; 2], open: [bool; 2]) -> Value {
    let unit = net.rate_unit as u128;
    let exact = [0, 1].map(|i| {
        let target = if open[i] {
            net.targets[&PRODUCTS[i]] as u128
        } else {
            0
        };
        u128::from(got[i]) * 8 * unit == u128::from(steps) * target
    });
    json!({
        "步数":steps, "交付":got, "每tick交付":got.map(|n| n as f64 * 8.0 / steps as f64),
        "按开放仓逐项等于目标":exact, "通过": exact == [true,true],
    })
}

fn probe(base: &LegalBase, net: &Net, open: [bool; 2]) -> Res<(Value, Option<LegalBase>)> {
    let items = PRODUCTS
        .into_iter()
        .zip(open)
        .filter_map(|(item, yes)| yes.then_some(item))
        .collect();
    let spec = ProbeSpec::new(ORES.to_vec(), items)?;
    match probe_cycle(base, &spec, PROBE_BUDGET)? {
        ProbeReport::Cycled {
            entry_step,
            period_steps,
            cycle_deliveries,
            cycle_base,
        } => {
            let mut got = [0; 2];
            for (item, count) in cycle_deliveries {
                got[usize::from(item == PRODUCTS[1])] = count;
            }
            let mut row = rates(net, period_steps, got, open);
            row["入环步"] = json!(entry_step);
            Ok((row, Some(cycle_base)))
        }
        ProbeReport::Unsettled {
            steps_run,
            total_deliveries,
            drifting_warehouse_items,
            ..
        } => Ok((
            json!({"通过":false,"未检出循环":steps_run,
                "累计交付":total_deliveries,"仓库漂移":drifting_warehouse_items}),
            None,
        )),
    }
}

fn jams(initial: &LegalBase, net: &Net) -> Res<Vec<Value>> {
    let mut cases = Vec::new();
    for (name, open) in [
        ("双仓满", [false, false]),
        ("仅电池仓满", [false, true]),
        ("仅胶囊仓满", [true, false]),
    ] {
        eprintln!("{} {name}", net.mode);
        let mut base = initial.clone();
        for (i, item) in PRODUCTS.into_iter().enumerate() {
            if !open[i] {
                let room = CAP - base.warehouse(item);
                base.apply(&Action::Store(item, room))?;
            }
        }
        let mut tail = [0; 2];
        let mut window = [0; 2];
        let mut minimum = [u64::MAX; 2];
        let mut maximum = [0; 2];
        let mut full_throughout = true;
        for s in 0..HOLD {
            let got = step(&mut base, open)?;
            for i in 0..2 {
                window[i] += got[i];
                if (s + 1) % HOLD_WINDOW == 0 {
                    minimum[i] = minimum[i].min(window[i]);
                    maximum[i] = maximum[i].max(window[i]);
                    window[i] = 0;
                }
                if s >= HOLD - TAIL_WINDOW {
                    tail[i] += got[i];
                }
                if !open[i] {
                    full_throughout &= base.warehouse(PRODUCTS[i]) == CAP;
                }
            }
        }
        let (held, _) = probe(&base, net, open)?;
        let end = PRODUCTS.map(|i| base.warehouse(i));
        for (i, item) in PRODUCTS.into_iter().enumerate() {
            if !open[i] {
                base.apply(&Action::Retrieve(item, CAP))?;
            }
        }
        let (after, _) = probe(&base, net, [true, true])?;
        let tail = rates(net, TAIL_WINDOW, tail, open);
        let full_windows_pass = rates(net, HOLD_WINDOW, minimum, open)["通过"] == true
            && rates(net, HOLD_WINDOW, maximum, open)["通过"] == true;
        let pass = full_throughout
            && held["通过"] == true
            && held["入环步"] == 0
            && full_windows_pass
            && tail["通过"] == true
            && after["通过"] == true;
        cases.push(
            json!({"堵法":name,"堵步数":HOLD,"堵仓全程满":full_throughout,"堵末仓量":end,
            "全程窗口":{"每窗步数":HOLD_WINDOW,"窗数":HOLD/HOLD_WINDOW,
                "各项最少交付":minimum,"各项最多交付":maximum,"通过":full_windows_pass},
            "堵末窗口":tail,"堵末起探循环":held,"放开后":after,"通过":pass}),
        );
    }
    Ok(cases)
}

fn shuffle<T>(rows: &mut [T], state: &mut u64) {
    for i in (1..rows.len()).rev() {
        *state = state
            .wrapping_mul(6364136223846793005)
            .wrapping_add(1442695040888963407);
        rows.swap(i, (*state >> 33) as usize % (i + 1));
    }
}

fn offline(initial: &LegalBase, f: &Fixture, net: &Net) -> Res<Vec<Value>> {
    let mut baseline = initial.clone();
    let mut reference = Vec::new();
    let mut normal = [0; 2];
    for _ in 0..OFFLINE_WINDOW {
        let got = step(&mut baseline, [true, true])?;
        normal = [0, 1].map(|i| normal[i] + got[i]);
        reference.push(normal);
    }
    let mut cases = Vec::new();
    for (i, name) in ["原序", "倒序", "随机1", "随机2", "随机3", "随机4"]
        .into_iter()
        .enumerate()
    {
        let mut units = f.units.clone();
        let mut belts = f.belts.clone();
        if i == 1 {
            units.reverse();
            belts.reverse();
        }
        let mut seed = 20261202 + i as u64;
        if i > 1 {
            shuffle(&mut units, &mut seed);
            shuffle(&mut belts, &mut seed);
        }
        let mut rebuilt = initial.clone();
        let events = history(&units, &belts);
        let changed = rebuilt.history() != events;
        let result = rebuilt.apply(&Action::Offline(events));
        if let Err(error) = result {
            cases.push(json!({"次序":name,"失败":error,"通过":false}));
            continue;
        }
        let same_state = initial.same_runtime_state(&rebuilt, &[]);
        let (steady, _) = probe(&rebuilt, net, [true, true])?;
        let mut total = [0; 2];
        let mut max_gap = [0; 2];
        for expected in &reference {
            let got = step(&mut rebuilt, [true, true])?;
            for i in 0..2 {
                total[i] += got[i];
                max_gap[i] = max_gap[i].max(expected[i].saturating_sub(total[i]));
            }
        }
        let pass = same_state && steady["通过"] == true && max_gap == [0, 0];
        cases.push(
            json!({"次序":name,"历史确有改变":changed,"重建即时状态保留":same_state,
            "首窗步数":OFFLINE_WINDOW,"首窗交付":total,"原序对应窗口交付":normal,
            "首窗总量逐项不低于原序":([0,1].map(|i|total[i] >= normal[i])),
            "首窗内相对原序累计最大短缺":max_gap,"首窗无逐步累计落后":max_gap == [0,0],
            "重建后":steady,"通过":pass}),
        );
    }
    Ok(cases)
}

fn measure_belts(initial: &LegalBase, net: &Net, period: u64) -> Res<Value> {
    let mut base = initial.clone();
    let mut counts = vec![0u64; net.links.len()];
    for _ in 0..period {
        step(&mut base, [true, true])?;
        let snapshot = base.snapshot();
        for row in snapshot["已停"].as_array().into_iter().flatten() {
            // Every new arrival ends the simulator step with age 1.
            let id = row[0][0].as_u64().unwrap() as usize;
            if row[1] == 1 && id > net.units.len() {
                counts[id - net.units.len() - 1] += 1;
            }
        }
    }
    let rows: Vec<_> = net
        .links
        .iter()
        .zip(counts)
        .map(|((src, dst, item, rate), count)| {
            let same =
                u128::from(count) * 8 * net.rate_unit as u128 == u128::from(period) * *rate as u128;
            json!([src, dst, item, rate, count, same])
        })
        .collect();
    let returns = base.same_runtime_state(initial, &[]);
    let pass = returns && rows.iter().all(|row| row[5] == true);
    Ok(json!({"整周期步数":period, "速率单位":net.rate_unit,
        "明细列":["起点","终点","物品","规格带速","实测入带件数","相等"],
        "明细":rows, "首尾同态":returns, "通过":pass}))
}

pub fn run(net: &Net, output: &str) -> Res<()> {
    let f = build(net)?;
    eprintln!("{} 冷启动", net.mode);
    let (start, initial) = probe(&f.base, net, [true, true])?;
    let mut report = json!({"收口":net.mode,"组装":"通过","成品顺序":PRODUCTS,"每tick步数":8,
        "开局快照":f.base.snapshot(),"首测":start,"通过":false});
    save(output, &report)?;
    if let Some(initial) = initial {
        let period = report["首测"]["步数"].as_u64().unwrap();
        report["稳态逐带计数"] = measure_belts(&initial, net, period)?;
        report["长堵"] = json!(jams(&initial, net)?);
        save(output, &report)?;
        eprintln!("{} 离线重建", net.mode);
        report["离线重建"] = json!(offline(&initial, &f, net)?);
        report["通过"] = json!(
            report["首测"]["通过"] == true
                && report["稳态逐带计数"]["通过"] == true
                && ["长堵", "离线重建"].iter().all(|k| report[k]
                    .as_array()
                    .unwrap()
                    .iter()
                    .all(|r| r["通过"] == true))
        );
        save(output, &report)?;
    }
    Ok(())
}

// The three added scenarios use the original fixture, the same legal simulator
// and the same warehouse operations as the delivered acceptance program.
pub fn run_extra(net: &Net, output: &str) -> Res<()> {
    let f = build(net)?;
    let (start, initial) = probe(&f.base, net, [true, true])?;
    let initial = initial.ok_or("冷启动未入环")?;
    let mut short = initial.clone();
    advance(&mut short, 7, [true, true])?;
    fill(&mut short, 0)?;
    fill(&mut short, 1)?;
    let (during_short, short_full) = advance(&mut short, 53, [false, false])?;
    release(&mut short, 0)?;
    release(&mut short, 1)?;
    let short_after = after_release(&short, net)?;

    let mut natural = initial.clone();
    advance(&mut natural, 31, [true, true])?;
    let mut full_at = [None, None];
    let mut after_first_full = [0, 0];
    for s in 1..=1_250_000 {
        step(&mut natural, [false, false])?;
        for i in 0..2 {
            let stock = natural.warehouse(PRODUCTS[i]);
            if stock == CAP && full_at[i].is_none() {
                full_at[i] = Some(s);
                if full_at[1 - i].is_none() {
                    after_first_full = PRODUCTS.map(|item| natural.warehouse(item));
                }
            }
        }
        if full_at.iter().all(Option::is_some) {
            break;
        }
    }
    let natural_pass = full_at.iter().all(Option::is_some);
    let natural_row = if natural_pass {
        let (_, both_full) = advance(&mut natural, 173, [false, false])?;
        let before_release = PRODUCTS.map(|item| natural.warehouse(item));
        release(&mut natural, 1)?;
        let (one_open, battery_stayed_full) = advance(&mut natural, 497, [false, true])?;
        let (capsule_only_steady, _) = probe(&natural, net, [false, true])?;
        release(&mut natural, 0)?;
        let after = after_release(&natural, net)?;
        json!({"起始相位":31,"自然到满步数":full_at,"首次满仓时仓量":after_first_full,
            "双满保持步数":173,"双满保持":both_full,"首次放开前仓量":before_release,
            "先放开":"胶囊","单开步数":497,"单开交付":one_open,
            "电池仓保持满":battery_stayed_full,"若继续仅放开胶囊":capsule_only_steady,
            "双开后":after,"通过":both_full && battery_stayed_full
                && capsule_only_steady["通过"] == true && after["稳态"]["通过"] == true})
    } else {
        json!({"起始相位":31,"自然到满步数":full_at,"探测上限":1_250_000,
            "末仓量":PRODUCTS.map(|item| natural.warehouse(item)),"通过":false})
    };

    let mut phased = initial.clone();
    advance(&mut phased, 73, [true, true])?;
    let mut u = f.units.clone();
    let mut b = f.belts.clone();
    u.reverse();
    shuffle(&mut b, &mut 104729u64);
    let events = history(&u, &b);
    let changed = phased.history() != events;
    let mut rebuilt = phased.clone();
    rebuilt.apply(&Action::Offline(events))?;
    let same = phased.same_runtime_state(&rebuilt, &[]);
    let (offline_steady, _) = probe(&rebuilt, net, [true, true])?;
    let mut expected = [0u64; 2];
    let mut got = expected;
    let mut gap = expected;
    let mut first_gap = [None; 2];
    for s in 1..=160 {
        let a = step(&mut phased, [true, true])?;
        let b = step(&mut rebuilt, [true, true])?;
        for i in 0..2 {
            expected[i] += a[i];
            got[i] += b[i];
            let short = expected[i].saturating_sub(got[i]);
            gap[i] = gap[i].max(short);
            if short > 0 && first_gap[i].is_none() {
                first_gap[i] = Some(s);
            }
        }
    }
    let offline_row = json!({"相位":73,"历史确有改变":changed,
        "重建顺序":"非带单位倒序，传送带随机序（种子104729）",
        "即时状态保留":same,"首窗步数":160,"原序首窗交付":expected,
        "重建首窗交付":got,"首窗最大累计短缺":gap,"首次落后步":first_gap,
        "稳态":offline_steady,"产率和即时状态通过":changed && same && offline_steady["通过"] == true,
        "按原首窗标准通过":changed && same && offline_steady["通过"] == true && gap == [0,0]});

    save(output, &json!({"收口":net.mode,"冷启动":start,
        "错相双短堵":{"起始相位":7,"堵步数":53,"堵期交付":during_short,
            "两仓保持满":short_full,"放开后":short_after,
            "通过":short_full && short_after["稳态"]["通过"] == true},
        "自然满仓错开放":{"结果":natural_row},
        "非入口相位重建":offline_row}))
}

fn fill(base: &mut LegalBase, index: usize) -> Res<()> {
    let item = PRODUCTS[index];
    base.apply(&Action::Store(item, CAP - base.warehouse(item)))
}

fn release(base: &mut LegalBase, index: usize) -> Res<()> {
    let item = PRODUCTS[index];
    base.apply(&Action::Retrieve(item, base.warehouse(item)))
}

fn advance(base: &mut LegalBase, steps: u64, open: [bool; 2]) -> Res<([u64; 2], bool)> {
    let mut counts = [0; 2];
    let mut full = true;
    for _ in 0..steps {
        let got = step(base, open)?;
        for i in 0..2 {
            counts[i] += got[i];
            full &= open[i] || base.warehouse(PRODUCTS[i]) == CAP;
        }
    }
    Ok((counts, full))
}

fn after_release(base: &LegalBase, net: &Net) -> Res<Value> {
    let (steady, _) = probe(base, net, [true, true])?;
    let (first, _) = advance(&mut base.clone(), 160, [true, true])?;
    Ok(json!({"首个160步交付":first,"稳态":steady}))
}
