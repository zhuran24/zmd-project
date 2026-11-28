//! Screen coordinates and ports. A valid footprint always includes its entire rectangle.
use crate::{Channel, Id, Kind, Res};
use serde::{Deserialize, Serialize};
use std::collections::BTreeMap;

pub(super) const SIDE: u8 = 70;

#[derive(Clone, Copy, Debug, PartialEq, Eq, PartialOrd, Ord, Deserialize, Serialize)]
pub enum Dir {
    上 = 0,
    右 = 1,
    下 = 2,
    左 = 3,
}
use Dir::*;
impl Dir {
    const ALL: [Self; 4] = [上, 右, 下, 左];
    fn clockwise(self) -> Self {
        match self {
            上 => 右,
            右 => 下,
            下 => 左,
            左 => 上,
        }
    }
    pub fn opposite(self) -> Self {
        self.clockwise().clockwise()
    }
    fn horizontal_edge(self) -> bool {
        matches!(self, 上 | 下)
    }
    fn other_edges(self) -> [Self; 3] {
        [
            self.clockwise(),
            self.opposite(),
            self.opposite().clockwise(),
        ]
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Deserialize, Serialize)]
pub enum Parallel {
    上下,
    左右,
}

impl Parallel {
    // Canonical index: fourteen inputs followed by six outlets, then direction and offset.
    fn core_ports(self) -> Vec<(bool, Dir, u8)> {
        let mut keys = Vec::new();
        for output in [false, true] {
            for d in Dir::ALL {
                let is_output = match self {
                    Self::上下 => d.horizontal_edge(),
                    Self::左右 => !d.horizontal_edge(),
                };
                if is_output == output {
                    let offsets: &[u8] = if output {
                        &[1, 4, 7]
                    } else {
                        &[1, 2, 3, 4, 5, 6, 7]
                    };
                    keys.extend(offsets.iter().map(|&n| (output, d, n)));
                }
            }
        }
        keys
    }
}

/// An explicit ranking uses geometric port positions. Default ties all ports.
#[derive(Debug, Default)]
pub struct CorePortOrder(Option<BTreeMap<(Dir, u64), u64>>);
impl CorePortOrder {
    pub fn from_rows(axis: impl Into<Option<Parallel>>, rows: &[((Dir, u64), u64)]) -> Res<Self> {
        let mut ranks = BTreeMap::new();
        for &(key, rank) in rows {
            if ranks.insert(key, rank).is_some() {
                return Err(format!("重复的核心端口 {key:?}"));
            }
        }
        let order = Self(Some(ranks));
        order.check(axis.into())?;
        Ok(order)
    }

    pub(super) fn check(&self, axis: Option<Parallel>) -> Res<()> {
        let Some(ranks) = &self.0 else { return Ok(()) };
        match axis {
            Some(a)
                if ranks.len() == 20
                    && a.core_ports()
                        .iter()
                        .all(|&(_, d, n)| ranks.contains_key(&(d, n.into()))) =>
            {
                Ok(())
            }
            Some(_) => Err("核心先后须列全本朝向的 20 个端口".into()),
            None if ranks.is_empty() => Ok(()),
            None => Err("没有核心时核心先后须为空".into()),
        }
    }

    pub(super) fn rank(&self, port: &Port) -> u64 {
        self.0
            .as_ref()
            .map_or(0, |ranks| ranks[&(port.dir, port.offset.into())])
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, PartialOrd, Ord)]
pub struct GridPos {
    i: u8,
    j: u8,
}
impl GridPos {
    pub fn new(i: u8, j: u8) -> Res<Self> {
        if i >= SIDE || j >= SIDE {
            return Err(format!("坐标 ({i},{j}) 越界"));
        }
        Ok(Self { i, j })
    }
    pub fn i(self) -> u8 {
        self.i
    }
    pub fn j(self) -> u8 {
        self.j
    }
    pub(super) fn neighbor(self, d: Dir) -> Option<Self> {
        let (i, j) = match d {
            上 => (self.i, self.j.checked_sub(1)?),
            右 => (self.i + 1, self.j),
            下 => (self.i, self.j + 1),
            左 => (self.i.checked_sub(1)?, self.j),
        };
        Self::new(i, j).ok()
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Deserialize, Serialize)]
pub enum MachineKind {
    粉碎机,
    精炼炉,
    配件机,
    塑形机,
    采种机,
    种植机,
    研磨机,
    封装机,
    灌装机,
}
impl From<MachineKind> for Kind {
    fn from(k: MachineKind) -> Self {
        match k {
            MachineKind::粉碎机 => Self::粉碎机,
            MachineKind::精炼炉 => Self::精炼炉,
            MachineKind::配件机 => Self::配件机,
            MachineKind::塑形机 => Self::塑形机,
            MachineKind::采种机 => Self::采种机,
            MachineKind::种植机 => Self::种植机,
            MachineKind::研磨机 => Self::研磨机,
            MachineKind::封装机 => Self::封装机,
            MachineKind::灌装机 => Self::灌装机,
        }
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum PlacementKind {
    传送带(Dir, Dir),
    分流器(Dir),
    汇流器(Dir),
    物品准入口(Dir),
    桥接器(Dir),
    协议储存箱(Dir),
    制造(MachineKind, Dir),
    协议核心(Parallel),
    仓库取货口(Dir),
    供电桩,
}
use PlacementKind::*;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Placement {
    pub id: Id,
    pub pos: GridPos,
    pub kind: PlacementKind,
}

impl PlacementKind {
    pub(super) fn size(self) -> (u8, u8) {
        match self {
            传送带(..) | 分流器(_) | 汇流器(_) | 物品准入口(_) | 桥接器(_) => {
                (1, 1)
            }
            协议储存箱(_) => (3, 3),
            制造(k, d) => match k {
                MachineKind::粉碎机
                | MachineKind::精炼炉
                | MachineKind::配件机
                | MachineKind::塑形机 => (3, 3),
                MachineKind::采种机 | MachineKind::种植机 => (5, 5),
                MachineKind::研磨机 | MachineKind::封装机 | MachineKind::灌装机 => {
                    if d.horizontal_edge() { (6, 4) } else { (4, 6) }
                }
            },
            协议核心(_) => (9, 9),
            仓库取货口(d) => {
                if d.horizontal_edge() {
                    (3, 1)
                } else {
                    (1, 3)
                }
            }
            供电桩 => (2, 2),
        }
    }
    pub(super) fn unit_kind(self) -> Option<Kind> {
        match self {
            传送带(..) => Some(Kind::传送带),
            分流器(_) => Some(Kind::分流器),
            汇流器(_) => Some(Kind::汇流器),
            物品准入口(_) => Some(Kind::物品准入口),
            桥接器(_) => Some(Kind::桥接器格),
            协议储存箱(_) => Some(Kind::协议储存箱),
            制造(k, _) => Some(k.into()),
            协议核心(_) => Some(Kind::协议核心),
            仓库取货口(_) => Some(Kind::仓库取货口),
            供电桩 => None,
        }
    }
    pub(crate) fn last_id(self, id: Id) -> Res<Id> {
        if matches!(self, 桥接器(_)) {
            id.checked_add(3)
                .ok_or_else(|| "桥接器单位号超出 u64 范围".into())
        } else {
            Ok(id)
        }
    }
}

#[derive(Clone, Copy, Debug)]
pub(super) struct Port {
    pub cell: GridPos,
    pub offset: u8,
    pub dir: Dir,
    pub output: bool,
    pub unit: Id,
}
impl Port {
    pub(super) fn outlet_number(self, kind: PlacementKind) -> Option<usize> {
        if !self.output {
            return None;
        }
        match kind {
            仓库取货口(_) => Some(0),
            协议核心(_) => {
                let base = match self.dir {
                    上 | 右 => 0,
                    下 | 左 => 3,
                };
                let index = match self.offset {
                    1 => 0,
                    4 => 1,
                    7 => 2,
                    _ => unreachable!("核心取货口位于边上第 1、4、7 格"),
                };
                Some(base + index)
            }
            _ => None,
        }
    }

    pub fn channel(self, other: Self) -> Option<Channel> {
        if self.output == other.output
            || self.dir.opposite() != other.dir
            || self.cell.neighbor(self.dir) != Some(other.cell)
        {
            return None;
        }
        Some(if self.output {
            Channel(self.unit, other.unit)
        } else {
            Channel(other.unit, self.unit)
        })
    }
}

impl Placement {
    // Called after validating the footprint, belt edges and the full id range.
    pub(super) fn ports(self) -> Vec<Port> {
        let (w, h) = self.kind.size();
        let mut ports = Vec::new();
        let mut port = |output, dir: Dir, n| {
            let (di, dj) = match dir {
                上 => (n, 0),
                右 => (w - 1, n),
                下 => (n, h - 1),
                左 => (0, n),
            };
            let mut unit = self.id;
            if matches!(self.kind, 桥接器(_)) {
                unit = unit
                    .checked_add(if output { dir.opposite() } else { dir } as u64)
                    .expect("建造前已校验桥接器的连续四个号");
            }
            ports.push(Port {
                unit,
                output,
                dir,
                offset: n,
                cell: GridPos::new(self.pos.i + di, self.pos.j + dj)
                    .expect("建造已校验整个摆件矩形在场内"),
            });
        };
        match self.kind {
            传送带(a, b) => {
                port(false, a, 0);
                port(true, b, 0);
            }
            分流器(d) => {
                port(false, d, 0);
                for e in d.other_edges() {
                    port(true, e, 0);
                }
            }
            汇流器(d) => {
                for e in d.other_edges() {
                    port(false, e, 0);
                }
                port(true, d, 0);
            }
            物品准入口(d) => {
                port(false, d.opposite(), 0);
                port(true, d, 0);
            }
            桥接器(d) => {
                let edges = [d, d.opposite(), d.opposite().clockwise(), d.clockwise()];
                for e in edges {
                    port(false, e, 0);
                }
                for e in edges {
                    port(true, e.opposite(), 0);
                }
            }
            制造(_, d) | 协议储存箱(d) => {
                let len = if d.horizontal_edge() { w } else { h };
                for output in [false, true] {
                    for n in 0..len {
                        let offset = match d {
                            下 | 左 => n,
                            上 | 右 => len - 1 - n,
                        };
                        port(output, if output { d } else { d.opposite() }, offset);
                    }
                }
            }
            协议核心(axis) => {
                for (output, d, n) in axis.core_ports() {
                    port(output, d, n);
                }
            }
            仓库取货口(d) => port(true, d, 1),
            供电桩 => {}
        }
        ports
    }
}
