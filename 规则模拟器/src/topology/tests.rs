use super::*;
use reference as old;

struct Random(u64);
impl Random {
    fn below(&mut self, n: usize) -> usize {
        self.0 ^= self.0 << 13;
        self.0 ^= self.0 >> 7;
        self.0 ^= self.0 << 17;
        (self.0 % n as u64) as usize
    }
    fn shuffle<T>(&mut self, v: &mut [T]) {
        for i in (1..v.len()).rev() {
            v.swap(i, self.below(i + 1));
        }
    }
}

// Compare every semantic field, including the level components before sorting.
// The two policies expose both the first rejected group and every skipped group.
fn compare(events: &[Event]) {
    let h = History::read(events);
    let r = old::History::read(events);
    assert_eq!(h.as_ref().err(), r.as_ref().err(), "{events:?}");
    let (Ok(h), Ok(r)) = (h, r) else { return };
    assert_eq!(h.check_legal(), r.check_legal(), "{events:?}");
    assert_eq!(h.now().built, r.now().built);
    assert_eq!(h.now().channels, r.now().channels);
    let l = h.now();
    let times = l
        .channels
        .iter()
        .filter_map(|&c| {
            let g = group(c, l.kind(&c.0), l.kind(&c.1))?;
            Some((format!("{g:?}"), h.groups.start(&g).unwrap()))
        })
        .collect();
    let ranks = h.routes.ranks(&h);
    assert_eq!(
        (
            times,
            l.built
                .iter()
                .map(|p| (p.0, ranks.get(&p.0).copied()))
                .collect()
        ),
        old::inspect(&r),
        "{events:?}"
    );
    for allow in [true, false] {
        let on_missing = |cs: &[Channel]| {
            if allow {
                Ok(())
            } else {
                Err(format!("合法基地的通道组没有级别 {cs:?}"))
            }
        };
        let a = Tables::build(&h, |_, _| None, on_missing);
        let b = old::Tables::build(&r, |_, _| None, on_missing);
        assert_eq!(a.as_ref().err(), b.as_ref().err(), "{events:?}");
        if let (Ok(a), Ok(b)) = (a, b) {
            assert!(b.layout.same_network(r.now()));
            assert_eq!(a.layout.built, b.layout.built);
            assert_eq!(a.layout.channels, b.layout.channels);
            assert_eq!(a.belts, b.belts);
            assert_eq!(a.inputs, b.inputs);
            assert_eq!(format!("{:?}", a.elements), format!("{:?}", b.elements));
            assert_eq!(format!("{:?}", a.facilities), format!("{:?}", b.facilities));
        }
    }
}

#[test]
fn randomized_history_tables() {
    use Kind::*;
    let mut rng = Random(0x2cd9_80dd_9f3b_1183);
    for i in 0..1536 {
        let kinds = [
            仓库取货口,
            传送带,
            分流器,
            桥接器格,
            桥接器格,
            物品准入口,
            汇流器,
            传送带,
            协议储存箱,
            粉碎机,
        ];
        let mut events: Vec<_> = kinds
            .iter()
            .enumerate()
            .map(|(i, &k)| Event::Build(i as Id, k))
            .collect();
        rng.shuffle(&mut events);
        let mut edges = vec![
            (0, 1),
            (1, 2),
            (2, 3),
            (3, 4),
            (4, 6),
            (2, 5),
            (5, 6),
            (6, 7),
            (7, 8),
            (2, 9),
        ];
        if i % 2 == 0 {
            edges.remove(rng.below(edges.len()));
        }
        if i % 3 == 0 {
            for _ in 0..3 {
                let (a, b) = (rng.below(10), rng.below(10));
                if a != b
                    && (kinds[a].transport() || kinds[b].transport())
                    && !edges.contains(&(a, b))
                {
                    edges.push((a, b));
                }
            }
        }
        rng.shuffle(&mut edges);
        events.extend(
            edges
                .iter()
                .map(|&(a, b)| Event::Connect(Channel(a as Id, b as Id))),
        );
        let (a, b) = edges[rng.below(edges.len())];
        events.push(Event::Reconnect(Channel(a as Id, b as Id)));
        if i % 4 < 2 {
            let id = rng.below(10) as Id;
            events.push(Event::Remove(id));
            events.push(Event::Build(id, kinds[rng.below(10)]));
            let other = (id + 1) % 10;
            events.push(Event::Connect(Channel(id, other)));
        }
        if i % 11 == 0 {
            events.push(Event::Remove(Id::MAX));
        }
        compare(&events);
    }
}
