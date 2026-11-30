//! Strict v1 field examples. Decode the whole example and its core ranks
//! before interpreting any coordinate as a buildable cell.
use crate::{
    Channel, Event, Id, Res,
    json::{array, decode, field, keys},
    site::{CorePortOrder, Dir, GridPos, Placement, PlacementKind, Site},
};
use serde_json::{Value, json};
use std::io::Write;

pub(crate) fn read_kind(shape: &Value) -> Res<PlacementKind> {
    use PlacementKind::*;
    Ok(match array(shape)? {
        [k, a, b] if k == "传送带" => 传送带(decode(a)?, decode(b)?),
        [k, d] if k == "分流器" => 分流器(decode(d)?),
        [k, d] if k == "汇流器" => 汇流器(decode(d)?),
        [k, d] if k == "物品准入口" => 物品准入口(decode(d)?),
        [k, d] if k == "桥接器" => 桥接器(decode(d)?),
        [k, d] if k == "协议储存箱" => 协议储存箱(decode(d)?),
        [k, m, d] if k == "制造" => 制造(decode(m)?, decode(d)?),
        [k, a] if k == "协议核心" => 协议核心(decode(a)?),
        [k, d] if k == "仓库取货口" => 仓库取货口(decode(d)?),
        [k] if k == "供电桩" => 供电桩,
        _ => return Err(format!("未知摆件种类或参数个数有误 {shape}")),
    })
}

struct RawPlacement {
    id: Id,
    last_id: Id,
    pos: [u64; 2],
    kind: PlacementKind,
}

impl RawPlacement {
    fn read(v: &Value) -> Res<Self> {
        keys(v, &["号", "位置", "种类"])?;
        let shape = field(v, "种类")?;
        let kind = read_kind(shape)?;
        let id = decode(field(v, "号")?)?;
        Ok(Self {
            id,
            last_id: kind.last_id(id)?,
            pos: decode(field(v, "位置")?)?,
            kind,
        })
    }

    fn into_placement(self) -> Res<(Placement, Id)> {
        let coord = |n| u8::try_from(n).map_err(|_| format!("坐标 {n} 越界"));
        let [i, j] = self.pos;
        let pos = GridPos::new(coord(i)?, coord(j)?)?;
        Ok((
            Placement {
                id: self.id,
                pos,
                kind: self.kind,
            },
            self.last_id,
        ))
    }
}

fn event_row(event: Event) -> Value {
    match event {
        Event::Build(u, k) => json!(["建成", u, k]),
        Event::Connect(c) => json!(["接通", c]),
        Event::Reconnect(c) => json!(["重接", c]),
        Event::Remove(u) => json!(["拆除", u]),
    }
}

fn read_example(v: &Value) -> Res<(Vec<RawPlacement>, CorePortOrder)> {
    keys(v, &["摆件", "核心先后"])?;
    let raw = array(field(v, "摆件")?)?
        .iter()
        .map(RawPlacement::read)
        .collect::<Res<Vec<_>>>()?;
    let rows: Vec<((Dir, u64), u64)> = decode(field(v, "核心先后")?)?;
    let first_core = raw.iter().find_map(|p| {
        if let PlacementKind::协议核心(axis) = p.kind {
            Some(axis)
        } else {
            None
        }
    });
    let ranks = CorePortOrder::from_rows(first_core, &rows)?;
    Ok((raw, ranks))
}

pub(crate) fn columns(history: Vec<Event>, powered: &[Id], ports: &[(Channel, usize)]) -> Value {
    let events: Vec<_> = history.into_iter().map(event_row).collect();
    let mut row = json!({"历史":events, "供电":powered, "端口":ports});
    row.sort_all_objects();
    row
}

fn build_site(raw: Vec<RawPlacement>) -> Res<Site> {
    let placements = raw
        .into_iter()
        .map(RawPlacement::into_placement)
        .collect::<Res<_>>()?;
    Site::build(placements)
}

fn example(v: &Value) -> Res<Value> {
    let (raw, ranks) = read_example(v)?;
    let order: Vec<_> = raw.iter().map(|p| p.id).collect();
    let Ok(site) = build_site(raw) else {
        return Ok(json!("拒绝"));
    };
    Ok(columns(
        site.history(&order, &ranks)?,
        site.powered(),
        site.ports(),
    ))
}

pub(crate) fn run(v: &Value, out: &mut impl Write) -> Res<()> {
    keys(v, &["版本", "场地"])?;
    if decode::<u64>(field(v, "版本")?)? != 1 {
        return Err("只支持版本 1".into());
    }
    for (i, v) in array(field(v, "场地")?)?.iter().enumerate() {
        let row = example(v).map_err(|e| format!("第 {} 个场地 {e}", i + 1))?;
        writeln!(out, "{row}").map_err(|e| e.to_string())?;
    }
    Ok(())
}

#[cfg(test)]
#[path = "../验收/site_reorder.rs"]
mod site_reorder;
