use super::{GridPos, SIDE, Site};
use std::cmp::Reverse;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct EmptyRect {
    pub pos: GridPos,
    pub width: u8,
    pub height: u8,
    pub area: u16,
    pub short_side: u8,
}

impl EmptyRect {
    fn rank(self) -> (u16, u8, Reverse<(GridPos, u8, u8)>) {
        (
            self.area,
            self.short_side,
            Reverse((self.pos, self.width, self.height)),
        )
    }
}

impl Site {
    /// Maximize (area, short side) among empty rectangles with both sides ≥ 6.
    /// Remaining ties prefer smaller (left, top, width, height), in that order.
    pub fn max_empty_rect(&self) -> Option<EmptyRect> {
        const N: usize = SIDE as usize;
        let mut occupied = [[false; N]; N];
        for piece in self.pieces.values() {
            let p = piece.placement;
            let (w, h) = p.kind.size();
            for j in p.pos.j()..p.pos.j() + h {
                for i in p.pos.i()..p.pos.i() + w {
                    occupied[j as usize][i as usize] = true;
                }
            }
        }

        let mut best: Option<EmptyRect> = None;
        for top in 0..SIDE {
            let mut clear = [true; N];
            for bottom in top..SIDE {
                let height = bottom - top + 1;
                let mut width = 0;
                for i in 0..SIDE {
                    let col = i as usize;
                    clear[col] &= !occupied[bottom as usize][col];
                    width = if clear[col] { width + 1 } else { 0 };
                    if height < 6 || width < 6 {
                        continue;
                    }
                    // For these rows and this right edge, any shorter run loses area.
                    let rect = EmptyRect {
                        pos: GridPos::new(i + 1 - width, top).expect("rectangle inside field"),
                        width,
                        height,
                        area: u16::from(width) * u16::from(height),
                        short_side: width.min(height),
                    };
                    if best.is_none_or(|old| rect.rank() > old.rank()) {
                        best = Some(rect);
                    }
                }
            }
        }
        best
    }
}
