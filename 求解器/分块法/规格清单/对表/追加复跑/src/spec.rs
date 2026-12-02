use endfield_sim::{Item, Kind, Res};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use std::collections::{BTreeMap, VecDeque};

// Read the item list and recipes from the same source used by the official simulator.
// The simulator's public Kind API supplies the actual port limits separately.
#[path = "../../../../../../规则模拟器/src/json.rs"]
#[allow(dead_code)]
pub(crate) mod catalog_json;
#[path = "../../../../../../规则模拟器/src/model.rs"]
#[allow(dead_code)]
mod model;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Table {
    #[serde(rename = "说明")]
    _documentation: Value,
    #[serde(rename = "格式版本")]
    version: usize,
    #[serde(rename = "速率单位")]
    unit: usize,
    #[serde(rename = "目标")]
    targets: BTreeMap<Item, usize>,
    #[serde(rename = "制造台数")]
    machine_total: usize,
    #[serde(rename = "制造规格")]
    machines: Vec<Machine>,
    #[serde(rename = "矿源")]
    mines: Vec<(Kind, Item, usize, usize)>,
    #[serde(rename = "分流器")]
    splits: Vec<Split>,
    #[serde(rename = "指定线路")]
    fixed: Vec<(Item, usize, String, String)>,
    #[serde(rename = "成品收口")]
    sinks: BTreeMap<String, Vec<Sink>>,
}

type Flow = (Item, usize, Vec<usize>);
type Load = (Item, usize);
type Sink = (String, Kind, Vec<(String, Item, usize, usize)>);
type Port = (Item, usize);
type Pool = BTreeMap<Port, VecDeque<String>>;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Machine {
    #[serde(rename = "编号")]
    name: String,
    #[serde(rename = "机型")]
    kind: Kind,
    #[serde(rename = "配方")]
    product: Item,
    #[serde(rename = "台数")]
    count: usize,
    #[serde(rename = "负荷")]
    load: usize,
    #[serde(rename = "进货")]
    input: Vec<Flow>,
    #[serde(rename = "出货")]
    output: Vec<Flow>,
    #[serde(rename = "投种")]
    seed: Option<Load>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Split {
    #[serde(rename = "编号")]
    name: String,
    #[serde(rename = "台数")]
    count: usize,
    #[serde(rename = "进货")]
    input: Vec<Flow>,
    #[serde(rename = "出货")]
    output: Vec<Flow>,
}

#[derive(Deserialize)]
struct Recipe {
    #[serde(rename = "单位")]
    kind: Kind,
    #[serde(rename = "原料")]
    input: Vec<Load>,
    #[serde(rename = "产物")]
    output: Load,
    #[serde(rename = "时长")]
    ticks: usize,
}

#[derive(Default, Serialize, Deserialize)]
pub struct Net {
    pub mode: String,
    pub rate_unit: usize,
    pub targets: BTreeMap<Item, usize>,
    pub units: BTreeMap<String, Kind>,
    // Each tuple is one one-cell belt, with its item and average flow for audit.
    pub links: Vec<(String, String, Item, usize)>,
    pub ore_opening: Vec<(String, usize, Item)>,
    pub seed_opening: Vec<(String, Item, usize)>,
}

fn require(condition: bool, error: impl FnOnce() -> String) -> Res<()> {
    if condition { Ok(()) } else { Err(error()) }
}

fn limits(name: &str, kind: Kind, input: usize, output: usize) -> Res<()> {
    let (max_in, max_out) = kind.ports();
    require(input <= max_in && output <= max_out, || {
        format!("{name} 进/出带数 {input}/{output}，端口只有 {max_in}/{max_out}")
    })
}

fn validate_flows(name: &str, flows: &[Flow], unit: usize) -> Res<BTreeMap<Item, usize>> {
    let mut by_item = BTreeMap::new();
    for (item, rate, lanes) in flows {
        require(
            !lanes.is_empty() && lanes.iter().all(|r| (1..=unit).contains(r)),
            || format!("{name} {item:?} 带速超范围或没有带"),
        )?;
        require(lanes.iter().sum::<usize>() == *rate, || {
            format!("{name} {item:?} 带速之和不符")
        })?;
        require(by_item.insert(*item, *rate).is_none(), || {
            format!("{name} {item:?} 重复")
        })?;
    }
    Ok(by_item)
}

fn validate_machine(m: &Machine, recipes: &[Recipe], unit: usize) -> Res<()> {
    require(m.count > 0 && (1..=unit).contains(&m.load), || {
        format!("{} 台数或负荷有误", m.name)
    })?;
    let recipe = recipes
        .iter()
        .find(|r| {
            r.kind == m.kind
                && r.output.0 == m.product
                && r.input.len() == m.input.len()
                && r.input
                    .iter()
                    .all(|(item, _)| m.input.iter().any(|f| f.0 == *item))
        })
        .ok_or_else(|| format!("{} 无官方配方", m.name))?;
    let check = |flows: &[Flow], stacks: &[Load]| -> Res<()> {
        let actual = validate_flows(&m.name, flows, unit)?;
        require(
            actual.len() == stacks.len()
                && stacks.iter().all(|(i, n)| {
                    actual
                        .get(i)
                        .is_some_and(|a| a * recipe.ticks == n * m.load)
                }),
            || format!("{} 的进出货与官方配方和负荷不符", m.name),
        )
    };
    check(&m.input, &recipe.input)?;
    check(&m.output, &[recipe.output])?;
    limits(&m.name, m.kind, lane_count(&m.input), lane_count(&m.output))?;
    require(
        match m.seed {
            Some((item, n)) => {
                m.kind == Kind::种植机 && recipe.input[0].0 == item && (1..=50).contains(&n)
            }
            None => m.kind != Kind::种植机,
        },
        || format!("{} 开局投种有误", m.name),
    )
}

fn lane_count(flows: &[Flow]) -> usize {
    flows.iter().map(|f| f.2.len()).sum()
}

pub fn check(table: &Table) -> Res<Value> {
    require(table.version == 1 && table.unit > 0, || {
        "不支持的格式版本或速率单位".into()
    })?;
    let unit = table.unit;
    require(
        table.targets.len() == 2
            && table
                .targets
                .get(&Item::高容谷地电池)
                .is_some_and(|n| n * 5 == unit * 3)
            && table
                .targets
                .get(&Item::精选荞愈胶囊)
                .is_some_and(|n| n * 20 == unit * 11),
        || "成品目标须为 0.6 和 0.55 件/tick".into(),
    )?;
    let recipes: Vec<Recipe> =
        serde_json::from_value(json!(model::RECIPES)).map_err(|e| e.to_string())?;
    let items: Vec<Item> =
        serde_json::from_value(json!(model::ITEMS)).map_err(|e| e.to_string())?;
    let mut balance: BTreeMap<_, [usize; 4]> =
        items.into_iter().map(|item| (item, [0; 4])).collect();
    let mut machines = BTreeMap::<String, usize>::new();
    let mut names = std::collections::BTreeSet::new();
    for m in &table.machines {
        require(names.insert(m.name.as_str()), || {
            format!("规格编号重复 {}", m.name)
        })?;
        validate_machine(m, &recipes, unit)?;
        *machines.entry(format!("{:?}", m.kind)).or_default() += m.count;
        for (item, rate, _) in &m.output {
            balance.get_mut(item).unwrap()[0] += rate * m.count;
        }
        for (item, rate, _) in &m.input {
            balance.get_mut(item).unwrap()[2] += rate * m.count;
        }
    }
    let count: usize = machines.values().sum();
    require(count == table.machine_total, || {
        format!("制造台数 {count} 与声明 {} 不一致", table.machine_total)
    })?;
    for split in &table.splits {
        require(names.insert(&split.name) && split.count == 1, || {
            format!("分流器规格无效 {}", split.name)
        })?;
        let ins = validate_flows(&split.name, &split.input, unit)?;
        let outs = validate_flows(&split.name, &split.output, unit)?;
        require(
            ins == outs
                && split.input.len() == 1
                && split.input[0].2 == [unit]
                && split.output[0].2.len() == 2
                && split.output[0].2.iter().all(|n| n * 2 == unit),
            || format!("{} 必须一进二等分", split.name),
        )?;
        limits(
            &split.name,
            Kind::分流器,
            lane_count(&split.input),
            lane_count(&split.output),
        )?;
    }
    let mut core = 0;
    let mut edge = 0;
    for &(kind, item, count, rate) in &table.mines {
        require(
            matches!(item, Item::蓝铁矿 | Item::源矿) && count > 0 && rate == unit,
            || format!("矿源值有误 {kind:?} {item:?}"),
        )?;
        match kind {
            Kind::协议核心 => core += count,
            Kind::仓库取货口 => {
                edge += count;
                limits("仓库取货口", kind, 0, 1)?;
            }
            _ => return Err(format!("不支持的矿源 {kind:?}")),
        }
        balance.get_mut(&item).unwrap()[1] += count * rate;
    }
    limits("核心取矿", Kind::协议核心, 0, core)?;
    require(
        core == Kind::协议核心.outlets()
            && edge == 46
            && balance[&Item::蓝铁矿][1] == 34 * unit
            && balance[&Item::源矿][1] == 18 * unit,
        || "矿源必须为 46 个仓库取货口及核心 6 路，共 34 路蓝铁矿和 18 路源矿".into(),
    )?;
    for (item, rate) in &table.targets {
        balance.get_mut(item).unwrap()[3] = *rate;
    }
    for (item, [made, drawn, used, stored]) in &balance {
        require(made + drawn == used + stored, || {
            format!("{item:?} 产 {made} + 取 {drawn} ≠ 用 {used} + 入仓 {stored}")
        })?;
    }
    require(table.sinks.len() == 2, || "须声明两种收口".into())?;
    let mut nets = BTreeMap::new();
    for mode in ["储存箱", "核心直入"] {
        let net = generate(table, mode)?;
        let belt_summary = net.links.iter().fold([0; 3], |mut a, (_, _, item, speed)| {
            let idx = if table.targets.contains_key(item) {
                2
            } else {
                usize::from(*speed < unit)
            };
            a[idx] += 1;
            a
        });
        nets.insert(mode, json!({"满速非成品带":belt_summary[0], "低速中间带":belt_summary[1],
            "成品带":belt_summary[2], "单位数含带":net.units.len()+net.links.len(), "接线和端口":"通过"}));
    }
    Ok(
        json!({"通过":true, "速率单位":unit, "制造总台数":count, "按机型":machines,
        "分流器":table.splits.len(), "仓库取货口":edge, "核心取矿路数":core,
        "物品明细列":["物品","制造产出","仓库取出","制造用掉","成品入仓"],
        "物品账":balance.into_iter().map(|(item, [a,b,c,d])| json!([item,a,b,c,d])).collect::<Vec<_>>(),
        "收口":nets}),
    )
}

fn add_unit(net: &mut Net, name: &str, kind: Kind) -> Res<()> {
    require(net.units.insert(name.into(), kind).is_none(), || {
        format!("单位编号重复 {name}")
    })
}

fn add_ports(pool: &mut Pool, name: &str, flows: &[Flow]) {
    for (item, _, lanes) in flows {
        for &speed in lanes {
            pool.entry((*item, speed))
                .or_default()
                .push_back(name.into());
        }
    }
}

fn exact(pool: &mut Pool, key: Port, name: &str) -> Res<String> {
    let q = pool.entry(key).or_default();
    q.iter()
        .position(|s| s == name)
        .and_then(|p| q.remove(p))
        .ok_or_else(|| format!("{name} 缺少可接的 {key:?} 端口"))
}

fn unique_id(spec: &str) -> String {
    format!("{spec}#1")
}

pub fn generate(table: &Table, mode: &str) -> Res<Net> {
    let mut net = Net {
        mode: mode.into(),
        rate_unit: table.unit,
        targets: table.targets.clone(),
        ..Net::default()
    };
    let mut input = Pool::new();
    let mut output = Pool::new();
    let mut counts = BTreeMap::new();
    add_unit(&mut net, "核心", Kind::协议核心)?;
    for m in &table.machines {
        counts.insert(m.name.as_str(), m.count);
        for i in 1..=m.count {
            let id = format!("{}#{i}", m.name);
            add_unit(&mut net, &id, m.kind)?;
            add_ports(&mut input, &id, &m.input);
            add_ports(&mut output, &id, &m.output);
            if let Some((item, n)) = m.seed {
                net.seed_opening.push((id, item, n));
            }
        }
    }
    for s in &table.splits {
        counts.insert(&s.name, s.count);
        let id = unique_id(&s.name);
        add_unit(&mut net, &id, Kind::分流器)?;
        add_ports(&mut input, &id, &s.input);
        add_ports(&mut output, &id, &s.output);
    }
    let mut edge = 0;
    let mut core = 0;
    for &(kind, item, count, speed) in &table.mines {
        for _ in 0..count {
            let (id, port) = if kind == Kind::协议核心 {
                core += 1;
                ("核心".to_string(), core - 1)
            } else {
                edge += 1;
                let id = format!("仓库取货口#{edge}");
                add_unit(&mut net, &id, kind)?;
                (id, 0)
            };
            output
                .entry((item, speed))
                .or_default()
                .push_back(id.clone());
            net.ore_opening.push((id, port, item));
        }
    }
    for (item, speed, src, dst) in &table.fixed {
        require(
            counts.get(src.as_str()) == Some(&1) && counts.get(dst.as_str()) == Some(&1),
            || format!("指定线路 {src} → {dst} 端点须各指向一个单位"),
        )?;
        let a = exact(&mut output, (*item, *speed), &unique_id(src))?;
        let b = exact(&mut input, (*item, *speed), &unique_id(dst))?;
        net.links.push((a, b, *item, *speed));
    }
    let sinks = table
        .sinks
        .get(mode)
        .ok_or_else(|| format!("未知收口 {mode}"))?;
    require(
        match mode {
            "储存箱" => {
                sinks.len() == 2
                    && sinks.iter().all(|(_, k, ls)| {
                        *k == Kind::协议储存箱
                            && !ls.is_empty()
                            && ls.iter().all(|l| l.1 == ls[0].1)
                    })
            }
            "核心直入" => {
                sinks.len() == 1 && sinks[0].0 == "核心" && sinks[0].1 == Kind::协议核心
            }
            _ => false,
        },
        || format!("{mode} 收口设施有误"),
    )?;
    let mut stored = BTreeMap::new();
    for (id, kind, lines) in sinks {
        if *kind == Kind::协议储存箱 {
            add_unit(&mut net, id, *kind)?;
        }
        for (src, item, speed, n) in lines {
            let q = output.entry((*item, *speed)).or_default();
            for _ in 0..*n {
                let p = q
                    .iter()
                    .position(|s| s.rsplit_once('#').is_some_and(|(name, _)| name == src))
                    .ok_or_else(|| format!("{src} 缺少成品带 {item:?}"))?;
                net.links
                    .push((q.remove(p).unwrap(), id.clone(), *item, *speed));
            }
            *stored.entry(*item).or_insert(0) += speed * n;
        }
    }
    require(stored == table.targets, || {
        format!("{mode} 实际成品带速与目标不符")
    })?;
    preferred_full_routes(table, &mut input, &mut output, &mut net.links)?;
    for (key @ (item, speed), sources) in output {
        if sources.is_empty() {
            continue;
        }
        require(
            speed == table.unit && !table.targets.contains_key(&item),
            || format!("低速或成品带未指定 {key:?} {sources:?}"),
        )?;
        let destinations = input.remove(&key).unwrap_or_default();
        require(sources.len() == destinations.len(), || {
            format!("{key:?} 剩余出入带不对等")
        })?;
        net.links.extend(
            sources
                .into_iter()
                .zip(destinations)
                .map(|(a, b)| (a, b, item, speed)),
        );
    }
    require(input.values().all(VecDeque::is_empty), || {
        "存在未配对的输入".into()
    })?;
    let mut ports = BTreeMap::<&str, (usize, usize)>::new();
    for (a, b, item, speed) in &net.links {
        require(a != b && (1..=table.unit).contains(speed), || {
            format!("线路无效 {a} → {b} {item:?}")
        })?;
        ports.entry(a).or_default().1 += 1;
        ports.entry(b).or_default().0 += 1;
    }
    for (&id, &(ins, outs)) in &ports {
        limits(id, net.units[id], ins, outs)?;
    }
    Ok(net)
}

type Link = (String, String, Item, usize);

fn preferred_full_routes(
    table: &Table,
    input: &mut Pool,
    output: &mut Pool,
    links: &mut Vec<Link>,
) -> Res<()> {
    // For the full crop routes, use two growers per seed maker: one for feedback
    // and one for grinding. Return the half-loop seeds to their own grower.
    for (plant, seed) in [(Item::砂叶, Item::砂叶种子), (Item::荞花, Item::荞花种子)] {
        let p = (plant, table.unit);
        let s = (seed, table.unit);
        let plant_inputs = input.entry(p).or_default();
        let plant_outputs = output.entry(p).or_default();
        let seed_info = |id: &str| {
            table
                .machines
                .iter()
                .find(|m| id.rsplit_once('#').is_some_and(|(tag, _)| tag == m.name))
        };
        plant_inputs
            .make_contiguous()
            .sort_by_key(|id| seed_info(id).map(|m| m.kind != Kind::采种机));
        let rounds = plant_inputs
            .iter()
            .take_while(|id| seed_info(id).is_some_and(|m| m.kind == Kind::采种机))
            .count();
        if rounds == 0 {
            continue;
        }
        // Gather plant endpoints before taking mutable references to the seed queues.
        let ins: Vec<_> = plant_inputs.drain(..).collect();
        let outs: Vec<_> = plant_outputs.drain(..).collect();
        require(outs.len() == 2 * rounds && ins.len() == 2 * rounds, || {
            format!("{plant:?} 整圈配置不符")
        })?;
        let growers = input.entry(s).or_default();
        let seeders = output.entry(s).or_default();
        require(
            growers.len() == seeders.len() && growers.len() == 2 * rounds + 1,
            || format!("{seed:?} 回种配置不符"),
        )?;
        for i in 0..rounds {
            for j in [0, 1] {
                let grow = outs[2 * i + j].clone();
                let at = growers
                    .iter()
                    .position(|n| n == &grow)
                    .ok_or("种植机无回种端口")?;
                let grow = growers.remove(at).unwrap();
                links.push((ins[i].clone(), grow.clone(), seed, table.unit));
                links.push((grow, ins[i + j * rounds].clone(), plant, table.unit));
                let at = seeders
                    .iter()
                    .position(|n| n == &ins[i])
                    .ok_or("采种机无回种端口")?;
                seeders.remove(at);
            }
        }
    }
    // The first six dense-iron/steel lines feed parts; the other eleven feed bottles.
    // Match the first 15 sand-dust belts to those six mills plus the nine source-ore mills.
    let sand = (Item::砂叶粉末, table.unit);
    if let Some(queue) = input.get_mut(&sand) {
        queue.make_contiguous().sort_by_key(|id| {
            let (spec, index) = id.rsplit_once('#').unwrap();
            let machine = table.machines.iter().find(|m| m.name == spec).unwrap();
            match machine.product {
                Item::致密源石粉末 => 0,
                Item::致密蓝铁粉末 if index.parse::<usize>().unwrap() <= 6 => 1,
                Item::致密蓝铁粉末 => 2,
                _ => 3,
            }
        });
    }
    Ok(())
}
