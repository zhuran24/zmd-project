//! Independent 4-loop rectangle oracle. The fixture describes its own footprints.
use endfield_sim::site::{
    Dir::*, EmptyRect, GridPos, MachineKind, Parallel, Placement, PlacementKind as K, Site,
};

const N: usize = 70;
type Rect = (u8, u8, u8, u8);
const BELT: K = K::传送带(左, 右);

struct Field {
    placements: Vec<Placement>,
    filled: [[bool; N]; N],
}

impl Field {
    fn new() -> Self {
        Self {
            placements: vec![],
            filled: [[false; N]; N],
        }
    }

    fn place(&mut self, kind: K, (x, y, w, h): Rect) -> bool {
        if x + w > 70 || y + h > 70 {
            return false;
        }
        let cells = &mut self.filled[y as usize..(y + h) as usize];
        let cols = x as usize..(x + w) as usize;
        if cells.iter().any(|row| row[cols.clone()].contains(&true)) {
            return false;
        }
        for row in cells {
            row[cols.clone()].fill(true);
        }
        self.placements.push(Placement {
            id: 4 * self.placements.len() as u64,
            pos: GridPos::new(x, y).unwrap(),
            kind,
        });
        true
    }

    // Carve precise competing rectangles out of a field of one-cell belts.
    fn holes(rects: &[Rect]) -> Self {
        let mut field = Self::new();
        for x in 0..70 {
            for y in 0..70 {
                if !rects
                    .iter()
                    .any(|&(i, j, w, h)| (i..i + w).contains(&x) && (j..j + h).contains(&y))
                {
                    assert!(field.place(BELT, (x, y, 1, 1)));
                }
            }
        }
        field
    }

    fn brute(&self) -> Option<EmptyRect> {
        let mut sums = [[0u16; N + 1]; N + 1];
        for (y, row) in self.filled.iter().enumerate() {
            for (x, &occupied) in row.iter().enumerate() {
                sums[y + 1][x + 1] =
                    sums[y + 1][x] + sums[y][x + 1] - sums[y][x] + u16::from(occupied);
            }
        }
        let mut best = None;
        let mut score = (0, 0);
        // Visiting (x,y,w,h) in ascending order keeps the first winner on ties.
        for x in 0..N {
            for y in 0..N {
                for w in 6..=N - x {
                    for h in 6..=N - y {
                        let occupied =
                            sums[y + h][x + w] + sums[y][x] - sums[y][x + w] - sums[y + h][x];
                        let candidate = (w * h, w.min(h));
                        if occupied == 0 && candidate > score {
                            score = candidate;
                            best = Some(EmptyRect {
                                pos: GridPos::new(x as u8, y as u8).unwrap(),
                                width: w as u8,
                                height: h as u8,
                                area: score.0 as u16,
                                short_side: score.1 as u8,
                            });
                        }
                    }
                }
            }
        }
        best
    }

    fn check(self) -> Option<Rect> {
        let expected = self.brute();
        let actual = Site::new(self.placements).unwrap().max_empty_rect();
        assert_eq!(actual, expected);
        actual.map(|r| (r.pos.i(), r.pos.j(), r.width, r.height))
    }
}

struct Rng(u64);
impl Rng {
    fn below(&mut self, bound: u64) -> u8 {
        self.0 ^= self.0 << 13;
        self.0 ^= self.0 >> 7;
        self.0 ^= self.0 << 17;
        (self.0 % bound) as u8
    }
}

#[test]
#[ignore = "explicit exhaustive acceptance"]
fn random_and_boundaries() {
    assert_eq!(Field::new().check(), Some((0, 0, 70, 70)));
    assert_eq!(
        Field::holes(&[(64, 64, 6, 6)]).check(),
        Some((64, 64, 6, 6))
    );
    assert_eq!(Field::holes(&[(65, 0, 5, 70)]).check(), None);
    assert_eq!(
        Field::holes(&[(2, 30, 12, 6), (30, 2, 6, 12)]).check(),
        Some((2, 30, 12, 6))
    );
    assert_eq!(
        Field::holes(&[(1, 2, 12, 6), (1, 2, 6, 12)]).check(),
        Some((1, 2, 6, 12))
    );
    assert_eq!(
        Field::holes(&[(2, 3, 12, 6), (12, 30, 9, 8)]).check(),
        Some((12, 30, 9, 8))
    );

    for belt_at_corner in [false, true] {
        let mut field = Field::new();
        assert!(field.place(K::供电桩, (34, 34, 2, 2)));
        if belt_at_corner {
            assert!(field.place(BELT, (0, 0, 1, 1)));
            assert_eq!(field.check(), Some((0, 36, 70, 34)));
        } else {
            assert_eq!(field.check(), Some((0, 0, 34, 70)));
        }
    }

    let mut rng = Rng(0xc20261128);
    let mut masks = std::collections::BTreeSet::new();
    for i in 0..224 {
        let mut f = Field::new();
        assert!(f.place(
            K::协议核心(Parallel::左右),
            (rng.below(62), rng.below(62), 9, 9)
        ));
        let mut attempts = 0;
        loop {
            let x = rng.below(70);
            if f.place(K::仓库取货口(上), (x, 69, 3, 1)) {
                break;
            }
            attempts += 1;
            assert!(attempts < 1000);
        }
        for _ in 0..[8, 35, 100, 300, 800, 1800, 4500][i % 7] {
            let (kind, w, h) = match rng.below(10) {
                0 => (K::制造(MachineKind::研磨机, 右), 4, 6),
                1 => (K::制造(MachineKind::封装机, 上), 6, 4),
                2 => (K::协议储存箱(上), 3, 3),
                3 => (K::供电桩, 2, 2),
                4 => (K::桥接器(左), 1, 1),
                5 => (K::汇流器(上), 1, 1),
                6 => (K::分流器(下), 1, 1),
                7 => (K::物品准入口(右), 1, 1),
                8 | 9 => (BELT, 1, 1),
                _ => unreachable!(),
            };
            f.place(kind, (rng.below(70), rng.below(70), w, h));
        }
        assert!(masks.insert(f.filled));
        f.check();
    }
    println!("224 张随机场地，8 张定向边界，232/232 与四重穷举全等");
}
