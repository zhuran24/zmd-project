// A caller keeps a rank table and changes the core's axis before replay.
use endfield_sim::{site::*, Channel, Event};
use Dir::*;

fn main() {
    let build = |id, i, j, kind| Placement {id, pos: GridPos::new(i,j).unwrap(), kind};
    let site = Site::new(vec![
        build(0,1,1,PlacementKind::协议核心(Parallel::上下)),
        build(1,2,0,PlacementKind::物品准入口(上)),
        build(2,2,10,PlacementKind::物品准入口(下)),
    ]).unwrap();
    for axis in [Parallel::上下, Parallel::左右] {
        let mut rows = Vec::new();
        for d in [上,右,下,左] {
            let output = (axis == Parallel::上下) == matches!(d, 上|下);
            for n in 1..=7 {
                if !output || matches!(n,1|4|7) {
                    rows.push(((d,n),u64::from(d == 上 && n == 1)));
                }
            }
        }
        let ranks = CorePortOrder::from_rows(axis,&rows).unwrap();
        let events = site.history(&[1,2,0],&ranks).unwrap();
        let links: Vec<Channel> = events.into_iter().filter_map(|e| match e {
            Event::Connect(c) => Some(c),
            _ => None,
        }).collect();
        println!("{axis:?} {links:?}");
    }
}
