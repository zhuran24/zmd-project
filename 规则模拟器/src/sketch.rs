//! Ordered, screen-coordinate construction lists.
use crate::{
    Action, Counter, CounterPolicy, Id, LegalBase, Parameters, Res,
    json::{array, decode, field, keys},
    site::*,
    site_input::read_kind,
};
use serde_json::{Value, json};
use std::collections::BTreeMap;

type Pt = [i16; 2];
fn xy(pos: GridPos) -> Pt {
    [pos.i().into(), pos.j().into()]
}
fn grid([x, y]: Pt) -> Res<GridPos> {
    let err = || format!("格 ({x},{y}) 越界");
    GridPos::new(
        x.try_into().map_err(|_| err())?,
        y.try_into().map_err(|_| err())?,
    )
    .map_err(|_| err())
}
fn direction(a: Pt, b: Pt) -> Res<Dir> {
    match (b[0] - a[0], b[1] - a[1]) {
        (1, 0) => Ok(Dir::右),
        (-1, 0) => Ok(Dir::左),
        (0, 1) => Ok(Dir::下),
        (0, -1) => Ok(Dir::上),
        _ => Err(format!("格 {a:?} 与 {b:?} 不相邻")),
    }
}
fn string(v: &Value) -> Res<&str> {
    v.as_str().ok_or_else(|| format!("需要字符串 {v}"))
}

#[derive(Default)]
struct Plan {
    pieces: Vec<Placement>,
    names: BTreeMap<String, Placement>,
    labels: BTreeMap<Id, String>,
    occupied: BTreeMap<Pt, Id>,
}
impl Plan {
    fn named(&self, v: &Value) -> Res<Placement> {
        self.names
            .get(string(v)?)
            .copied()
            .ok_or_else(|| format!("未摆放 {v}"))
    }
    fn port(&self, name: &Value, output: bool, selector: &Value) -> Res<Port> {
        let p = self.named(name)?;
        let mut ports: Vec<_> = p
            .ports()
            .into_iter()
            .filter(|x| x.output == output)
            .collect();
        let invalid = || {
            format!(
                "{name} 的{}口 {selector} 不存在或有歧义，请指定边及该边上的序号",
                if output { "出" } else { "进" }
            )
        };
        let index = if let Some(s) = selector.as_str() {
            let mut words = s.split_whitespace();
            let side: Dir = decode(&json!(words.next())).map_err(|_| invalid())?;
            ports.retain(|p| p.dir == side);
            let index = match words.next() {
                Some(n) => n.parse::<usize>().map_err(|_| invalid())?,
                None if ports.len() == 1 => 1,
                None => return Err(invalid()),
            };
            if words.next().is_some() {
                return Err(invalid());
            }
            index
        } else {
            if ports.windows(2).any(|w| w[0].dir != w[1].dir) {
                return Err(invalid());
            }
            decode(selector)?
        };
        ports.sort_by_key(|p| p.offset);
        ports
            .get(index.checked_sub(1).ok_or_else(invalid)?)
            .copied()
            .ok_or_else(invalid)
    }
    fn add(&mut self, kind: PlacementKind, at: Pt, name: Option<&str>) -> Res<Placement> {
        let id = match self.pieces.last() {
            None => 1,
            Some(p) => p.kind.last_id(p.id)? + 1,
        };
        let p = Placement {
            id,
            kind,
            pos: grid(at)?,
        };
        // Site validates the full footprint, belt edges, pickup boundary and bridge id range.
        Site::new(vec![p])?;
        let (w, h) = kind.size();
        for x in at[0]..at[0] + i16::from(w) {
            for y in at[1]..at[1] + i16::from(h) {
                if let Some(old) = self.occupied.insert([x, y], id) {
                    return Err(format!("格 ({x},{y}) 被摆件 {old} 占用，和 {id} 重叠"));
                }
            }
        }
        if let Some(name) = name {
            if self.names.insert(name.into(), p).is_some() {
                return Err(format!("名字重复 {name}"));
            }
            self.labels.insert(id, name.into());
        }
        self.pieces.push(p);
        Ok(p)
    }
    fn place(&mut self, v: &Value) -> Res<()> {
        keys(v, &["种类", "名", "位置", "靠边", "贴口"])?;
        let k = read_kind(field(v, "种类")?)?;
        let mut anchor = None;
        let at = match (v.get("位置"), v.get("靠边"), v.get("贴口")) {
            (Some(pt), None, None) => decode(pt)?,
            (None, Some(r), None) => {
                let [name, side, gap, align] = array(r)? else {
                    return Err("靠边需要名字、边、间隔、对齐".into());
                };
                let p = self.named(name)?;
                let [x, y] = xy(p.pos);
                let (w, h) = p.kind.size();
                let (nw, nh) = k.size();
                let (w, h, nw, nh) = (i16::from(w), i16::from(h), i16::from(nw), i16::from(nh));
                let gap = i16::from(decode::<u8>(gap)?);
                let offset = |d: i16| match align.as_str() {
                    Some("起") => Ok(0),
                    Some("中") => Ok(d.div_euclid(2)),
                    Some("末") => Ok(d),
                    _ => Err("对齐需要起、中或末"),
                };
                match decode(side)? {
                    Dir::上 => [x + offset(w - nw)?, y - gap - nh],
                    Dir::下 => [x + offset(w - nw)?, y + h + gap],
                    Dir::左 => [x - gap - nw, y + offset(h - nh)?],
                    Dir::右 => [x + w + gap, y + offset(h - nh)?],
                }
            }
            (None, None, Some(r)) => {
                if !matches!(
                    k,
                    PlacementKind::桥接器(_)
                        | PlacementKind::分流器(_)
                        | PlacementKind::汇流器(_)
                        | PlacementKind::物品准入口(_)
                ) {
                    return Err("贴口需要物流件".into());
                }
                let [name, role, s] = array(r)? else {
                    return Err("贴口需要单位、进出、口".into());
                };
                let output = match string(role)? {
                    "进" => false,
                    "出" => true,
                    _ => return Err("端口类型需要进或出".into()),
                };
                let p = self.port(name, output, s)?;
                anchor = Some(p);
                xy(p.cell.neighbor(p.dir).ok_or("口外越界")?)
            }
            _ => return Err("位置、靠边、贴口须且只能写一个".into()),
        };
        let p = self.add(k, at, v.get("名").map(string).transpose()?)?;
        if let Some(port) = anchor
            && !p.ports().iter().any(|peer| port.channel(*peer).is_some())
        {
            return Err(format!("贴口 {at:?} 的进出边没对上"));
        }
        Ok(())
    }
    fn path(&mut self, v: &Value) -> Res<()> {
        keys(v, &["从", "到", "经"])?;
        let endpoint = |k, output| {
            let [name, s] = array(field(v, k)?)? else {
                return Err(format!("{k} 需要单位及端口"));
            };
            self.port(name, output, s)
        };
        let start = endpoint("从", true)?;
        let finish = endpoint("到", false)?;
        let a = xy(start.cell);
        let b = xy(finish.cell);
        let mut turns: Vec<Pt> = v.get("经").map(decode).transpose()?.unwrap_or_default();
        if turns.is_empty() && a[0] != b[0] && a[1] != b[1] {
            turns.push(match start.dir {
                Dir::上 | Dir::下 => [a[0], b[1]],
                _ => [b[0], a[1]],
            })
        }
        turns.push(b);
        let mut cells = vec![a];
        let mut p = a;
        for q in turns {
            grid(q)?;
            if p[0] != q[0] && p[1] != q[1] {
                return Err(format!("带段 {p:?} 到 {q:?} 不是直线"));
            }
            while p != q {
                p = [p[0] + (q[0] - p[0]).signum(), p[1] + (q[1] - p[1]).signum()];
                cells.push(p)
            }
        }
        if cells.len() < 2
            || direction(a, cells[1])? != start.dir
            || direction(b, cells[cells.len() - 2])? != finish.dir
        {
            return Err(format!(
                "带子与 {a:?} 的 {:?} 出口或 {b:?} 的 {:?} 进口没对上",
                start.dir, finish.dir
            ));
        }
        if cells.len() == 2 {
            // Direct contact follows the same rules as construction history (two
            // adjacent facilities cannot exchange items without a transport).
            let source = self.named(&v["从"][0])?;
            let target = self.named(&v["到"][0])?;
            let pair = Site::new(vec![source, target])?;
            if !pair.port_contacts(source.id)?.iter().any(|(p, ch)| {
                p.cell == start.cell && p.dir == start.dir && p.output && ch.is_some()
            }) {
                return Err(format!("设备 {a:?} 和 {b:?} 之间需要物流件"));
            }
        }
        for w in cells.windows(3) {
            self.add(
                PlacementKind::传送带(direction(w[1], w[0])?, direction(w[1], w[2])?),
                w[1],
                None,
            )?;
        }
        Ok(())
    }
    fn setting(&self, v: &Value) -> Res<Action> {
        let a = array(v)?;
        match a {
            [k, n, x] if k == "放行" => {
                Ok(Action::SetGate(self.named(n)?.id, decode(x)?, None, None))
            }
            [k, n, x, c] if k == "放货" => {
                Ok(Action::Put(self.named(n)?.id, decode(x)?, decode(c)?))
            }
            [k, n, x] if k == "仓储模式" => Ok(Action::Storage(self.named(n)?.id, decode(x)?)),
            [k, n, x] if k == "开关" => Ok(Action::Switch(vec![self.named(n)?.id], decode(x)?)),
            [k, n, s, x] if k == "指向" => {
                let p = self.named(n)?;
                let i = self
                    .port(n, true, s)?
                    .outlet_number(p.kind)
                    .ok_or("该口不可指定取货")?;
                Ok(Action::Target(p.id, i, decode(x)?))
            }
            _ => Err(format!("未知设置 {v}")),
        }
    }
}

pub struct Sketch {
    pub placements: Vec<Placement>,
    pub order: Vec<Id>,
    pub site: Site,
    pub base: LegalBase,
    names: BTreeMap<Id, String>,
    demo: Vec<Cue>,
}
enum Cue {
    Walk(u64),
    Apply(Action),
}
fn read_plan(v: &Value) -> Res<Plan> {
    keys(v, &["版本", "施工", "开局", "演示"])?;
    if field(v, "版本")? != 1 {
        return Err("需要版本 1".into());
    }
    let mut plan = Plan::default();
    for (i, row) in array(field(v, "施工")?)?.iter().enumerate() {
        (if row.get("从").is_some() {
            plan.path(row)
        } else {
            plan.place(row)
        })
        .map_err(|e| format!("施工第 {} 项 {e}", i + 1))?;
    }
    Ok(plan)
}

fn demonstration(plan: &Plan, v: &Value) -> Res<Vec<Cue>> {
    v.get("演示")
        .map_or(Ok(&[][..]), array)?
        .iter()
        .map(|row| {
            if let [op, n] = array(row)?
                && op == "走"
            {
                Ok(Cue::Walk(decode(n)?))
            } else {
                Ok(Cue::Apply(plan.setting(row)?))
            }
        })
        .collect()
}

pub(crate) fn static_drawing(v: &Value) -> Res<Value> {
    let plan = read_plan(v)?;
    let site = Site::new(plan.pieces.clone())?;
    let mut filters = BTreeMap::new();
    for row in v.get("开局").map_or(Ok(&[][..]), array)? {
        if let Action::SetGate(id, item, ..) = plan.setting(row)? {
            filters.insert(id, item);
        }
    }
    demonstration(&plan, v)?;
    draw_units(&plan.pieces, &site, &plan.labels, |p, row| {
        if matches!(p.kind, PlacementKind::物品准入口(_)) {
            row["放行"] = json!(filters.get(&p.id).copied().flatten());
        }
        Ok(())
    })
}

pub fn assemble(v: &Value) -> Res<Sketch> {
    let plan = read_plan(v)?;
    let order: Vec<_> = plan.pieces.iter().map(|p| p.id).collect();
    let site = Site::new(plan.pieces.clone())?;
    let policy = CounterPolicy {
        count: Counter::保留,
        quotas: Counter::保留,
    };
    let mut base = LegalBase::new(
        &site.history(&order, &Default::default())?,
        Parameters {
            ports: site.ports().to_vec(),
            powered: site.powered().to_vec(),
            transfer_after: plan
                .pieces
                .iter()
                .filter(|p| matches!(p.kind, PlacementKind::协议储存箱(_)))
                .map(|p| (p.id, 0))
                .collect(),
            on_change: policy,
            on_offline: policy,
        },
        &json!({}),
    )?;
    for row in v.get("开局").map_or(Ok(&[][..]), array)? {
        base.apply(&plan.setting(row)?)
            .map_err(|e| format!("{row} {e}"))?;
    }
    let demo = demonstration(&plan, v)?;
    Ok(Sketch {
        order,
        placements: plan.pieces,
        site,
        base,
        names: plan.labels,
        demo,
    })
}
impl Sketch {
    pub fn play_demo(&mut self) -> Res<()> {
        for cue in &self.demo {
            match cue {
                Cue::Walk(n) => {
                    for _ in 0..*n {
                        self.base.step()
                    }
                }
                Cue::Apply(a) => self.base.apply(a)?,
            }
        }
        Ok(())
    }
    pub fn drawing(&self, state: bool) -> Res<Value> {
        use crate::state::{Batch, Body, Facility, Transport};
        draw_units(&self.placements, &self.site, &self.names, |p, row| {
            let mut cargo = Vec::new();
            let mut jam = false;
            let mut enabled = true;
            for id in p.id..=p.kind.last_id(p.id)? {
                let mut slot = |s: Value, stacks: Value| cargo.push(json!([id, s, stacks]));
                if let Some(i) = self.base.0.state.index(id) {
                    let u = &self.base.0.state.units[i].1;
                    match &u.body {
                        Body::Transport { load, device } => {
                            if let Transport::Gate(g) = device {
                                row["放行"] = json!(g.filter.fields().0)
                            }
                            slot(
                                json!(["格", 0]),
                                json!(load.iter().map(|l| (l.item, 1)).collect::<Vec<_>>()),
                            );
                        }
                        Body::Facility {
                            device: Facility::Machine(m),
                            ..
                        } => {
                            enabled = m.enabled;
                            jam =
                                matches!(m.batch, Batch::Finished(batch) if !m.output_fits(batch));
                            for (i, s) in m.stock.iter().enumerate() {
                                slot(json!(["存货", i]), json!(s.as_slice()))
                            }
                            slot(json!("取货"), json!(m.output.as_slice()));
                            slot(
                                json!("缓存"),
                                match &m.batch {
                                    Batch::Idle => json!([]),
                                    Batch::Finished(s) => json!([s]),
                                    Batch::Running(r, _) => json!(r.inputs),
                                },
                            );
                        }
                        Body::Facility {
                            device: Facility::Box(b),
                            ..
                        } => {
                            enabled = b.enabled;
                            for (i, s) in b.slots.iter().enumerate() {
                                slot(json!(["格", i]), json!(s.as_slice()))
                            }
                        }
                        _ => {}
                    }
                }
            }
            if state {
                row["状态"] = json!({"物品格":cargo,"堵塞":jam,"开机":enabled});
            }
            Ok(())
        })
    }
}

fn draw_units(
    placements: &[Placement],
    site: &Site,
    names: &BTreeMap<Id, String>,
    mut decorate: impl FnMut(&Placement, &mut Value) -> Res<()>,
) -> Res<Value> {
    use PlacementKind::*;
    let mut rows = Vec::new();
    for p in placements {
        let k = p.kind;
        let facing = match k {
            制造(_, d)
            | 协议储存箱(d)
            | 仓库取货口(d)
            | 物品准入口(d)
            | 分流器(d)
            | 汇流器(d)
            | 桥接器(d) => json!(d),
            传送带(a, b) => json!([a, b]),
            协议核心(axis) => json!(axis),
            供电桩 => Value::Null,
        };
        let kind = match k {
            桥接器(_) => json!("桥接器"),
            供电桩 => json!("供电桩"),
            _ => json!(k.unit_kind()),
        };
        let (w, h) = k.size();
        let [x, y] = xy(p.pos);
        let powered = matches!(k, 制造(..) | 协议储存箱(_)).then(|| site.powered().contains(&p.id));
        let ports = site
            .port_contacts(p.id)?
            .into_iter()
            .map(|(port, channel)| {
                json!({"格": xy(port.cell), "边": port.dir, "出": port.output,
                   "接通": channel.is_some(), "单位号": port.unit})
            })
            .collect::<Vec<_>>();
        let mut row = json!({"号":p.id,"名":names.get(&p.id),"种类":kind,"朝向":facing,"矩形":[x,y,w,h],"有电":powered,"端口":ports});
        decorate(p, &mut row)?;
        rows.push(row);
    }
    Ok(json!({"版本":1,"摆件":rows}))
}
