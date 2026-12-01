use crate::{Item, LegalBase, top_up};
use serde_json::{Value, json};

/// Observations along one deterministic hold, including Brent's checkpoint.
/// The same feed and hold settings apply for the lifetime of this cursor.
pub(crate) struct Dwell {
    step: usize,
    feed_total: usize,
    anchor: LegalBase,
    anchor_step: usize,
    anchor_feed: usize,
    span: usize,
    cycle: Option<(usize, usize)>,
}

impl Dwell {
    pub(crate) fn new(base: &LegalBase) -> Self {
        Self {
            step: 0,
            feed_total: 0,
            anchor: base.clone(),
            anchor_step: 0,
            anchor_feed: 0,
            span: 1,
            cycle: None,
        }
    }

    fn advance(&mut self, base: &mut LegalBase, feed: &[Item], end: usize) {
        while self.step < end {
            if let Some((period, period_feed)) = self.cycle {
                // A full period has the same feed cost at any phase of this cycle.
                let periods = (end - self.step) / period;
                self.step += periods * period;
                self.feed_total += periods * period_feed;
                if self.step == end {
                    break;
                }
            }

            base.step();
            self.feed_total += top_up(base, feed);
            self.step += 1;

            if self.cycle.is_none() {
                let span = self.step - self.anchor_step;
                if self.anchor.same_runtime_state(base, &[]) {
                    self.cycle = Some((span, self.feed_total - self.anchor_feed));
                } else if span == self.span {
                    self.anchor = base.clone();
                    self.anchor_step = self.step;
                    self.anchor_feed = self.feed_total;
                    self.span *= 2;
                }
            }
        }
    }

    pub(crate) fn readout(
        &mut self,
        base: &mut LegalBase,
        feed: &[Item],
        product: Item,
        start_stock: usize,
        end: usize,
    ) -> Value {
        self.advance(base, feed, end - 2_000);
        let before_tail = self.feed_total;
        self.advance(base, feed, end);
        json!({
            "堵住步数": end,
            "堵住期间成品入仓": base.warehouse(product) as i64 - start_stock as i64,
            "堵住最后2000步原料出库": self.feed_total - before_tail,
        })
    }
}
