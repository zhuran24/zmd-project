use endfield_sim::site::{MachineKind, PlacementKind};
use endfield_sim::{Action, Cell, Id, Item, LegalBase, Slot, sketch};
use serde_json::{Value, json};
use std::collections::BTreeMap;
use std::fs;
use std::path::PathBuf;

const RAW: [Item; 2] = [Item::砂叶, Item::荞花];
const POWDER: [Item; 2] = [Item::砂叶粉末, Item::荞花粉末];
const YIELD: [usize; 2] = [3, 2];
const CAP: usize = 80_000;
const PACE: usize = 16;
const WINDOW: usize = 1600;

#[derive(Clone, Copy, PartialEq, Eq)]
enum Sink {
    Spare,
    Matched,
}

impl Sink {
    fn label(self) -> &'static str {
        match self {
            Self::Spare => "有余量",
            Self::Matched => "无余量",
        }
    }
}

fn rows<'a>(snapshot: &'a Value, field: &str) -> impl Iterator<Item = &'a [Value]> {
    snapshot[field]
        .as_array()
        .into_iter()
        .flatten()
        .map(|row| row.as_array().expect("快照行").as_slice())
}

fn number(value: &Value) -> usize {
    value.as_u64().expect("件数或步数") as usize
}

fn warehouse(snapshot: &Value, item: Item) -> usize {
    let key = json!(item);
    rows(snapshot, "仓库")
        .find(|row| row[0] == key)
        .map_or(0, |row| number(&row[1]))
}

fn products(snapshot: &Value) -> [usize; 2] {
    POWDER.map(|item| warehouse(snapshot, item))
}

fn machine_goods(snapshot: &Value, crusher: Id, slot: Slot) -> Value {
    let key = Cell(crusher, slot).json();
    rows(snapshot, "货")
        .find(|row| row[0] == key)
        .map_or_else(|| json!([]), |row| row[1].clone())
}

fn observation(snapshot: &Value, crusher: Id) -> Value {
    let mut stock_by_slot = BTreeMap::new();
    for (name, slot) in [
        ("存货", Slot::Stock(0)),
        ("取货", Slot::Output),
        ("缓存", Slot::Cache),
    ] {
        stock_by_slot.insert(name, machine_goods(snapshot, crusher, slot));
    }
    let mut transport = BTreeMap::<&str, usize>::new();
    for row in rows(snapshot, "货") {
        if matches!(Cell::read(&row[0]).expect("格位").1, Slot::Grid(_)) {
            for stack in row[1].as_array().expect("货物列") {
                *transport
                    .entry(stack[0].as_str().expect("物品名"))
                    .or_default() += number(&stack[1]);
            }
        }
    }
    json!({
        "粉碎机": stock_by_slot,
        "带上及物流件内": transport,
        "源头待发": RAW.map(|item| warehouse(snapshot, item)),
        "仓库成品": products(snapshot),
        "折成粉末的在制量": equivalent_inventory(snapshot),
    })
}

// Count feedstock (including pending source offers and running batches)
// in units of its future powder, plus all undelivered actual powder.
fn equivalent_inventory(snapshot: &Value) -> [usize; 2] {
    let items = RAW.map(|item| json!(item));
    let powders = POWDER.map(|item| json!(item));
    let mut counts = std::array::from_fn(|i| warehouse(snapshot, RAW[i]) * YIELD[i]);
    for row in rows(snapshot, "货") {
        for stack in row[1].as_array().expect("货物列") {
            for i in 0..2 {
                if stack[0] == items[i] {
                    counts[i] += number(&stack[1]) * YIELD[i];
                }
                if stack[0] == powders[i] {
                    counts[i] += number(&stack[1]);
                }
            }
        }
    }
    counts
}

fn cycle_state(snapshot: &Value, sink: Sink, blocked: [bool; 2]) -> Value {
    let mut state = snapshot.clone();
    if sink == Sink::Spare
        && let Some(stocks) = state["仓库"].as_array_mut()
    {
        // An open spare sink remains far from its real capacity in these runs.
        // Keep full/limited warehouse entries in every other case.
        stocks.retain(|row| !(0..2).any(|i| !blocked[i] && row[0] == json!(POWDER[i])));
        if stocks.is_empty() {
            state.as_object_mut().expect("快照对象").remove("仓库");
        }
    }
    state
}

#[derive(Clone)]
struct Run {
    base: LegalBase,
    snapshot: Value,
    crusher: Id,
    sink: Sink,
    blocked: [bool; 2],
    step: usize,
}

impl Run {
    fn new(base: LegalBase, crusher: Id, sink: Sink) -> Self {
        let mut run = Self {
            snapshot: base.snapshot(),
            base,
            crusher,
            sink,
            blocked: [false; 2],
            step: 0,
        };
        if sink == Sink::Matched {
            for item in POWDER {
                run.base.apply(&Action::Store(item, CAP)).expect("填满仓库");
            }
            run.snapshot = run.base.snapshot();
        }
        run
    }

    fn set_block(&mut self, blocked: [bool; 2]) {
        for i in 0..2 {
            let n = warehouse(&self.snapshot, POWDER[i]);
            if blocked[i] {
                self.base
                    .apply(&Action::Store(POWDER[i], CAP - n))
                    .expect("堵仓");
            } else if self.blocked[i] && self.sink == Sink::Spare {
                self.base
                    .apply(&Action::Retrieve(POWDER[i], n))
                    .expect("打开满仓");
            }
        }
        self.blocked = blocked;
        self.snapshot = self.base.snapshot();
    }

    fn window(&mut self) -> Value {
        let from = self.step + 1;
        let start_stock = equivalent_inventory(&self.snapshot);
        let start_state = cycle_state(&self.snapshot, self.sink, self.blocked);
        let mut delivered = [0; 2];
        let mut accepted_feed = [0; 2];
        let mut made_room = [0; 2];
        let mut batch_starts = [0; 2];
        let mut last_batch: Option<(usize, usize)> = None;
        let mut alternating = true;
        let mut interval = None;
        let mut stock_ranges = BTreeMap::<String, [usize; 2]>::new();

        for _ in 0..WINDOW {
            let phase = self.step % PACE;
            let mut before = products(&self.snapshot);
            for i in 0..2 {
                if phase == i * (PACE / 2) && warehouse(&self.snapshot, RAW[i]) == 0 {
                    self.base
                        .apply(&Action::Store(RAW[i], 1))
                        .expect("补一件原料");
                    accepted_feed[i] += 1;
                }
                if phase == 0 && self.sink == Sink::Matched && !self.blocked[i] {
                    let amount = before[i].saturating_sub(CAP - YIELD[i]);
                    if amount > 0 {
                        self.base
                            .apply(&Action::Retrieve(POWDER[i], amount))
                            .expect("腾仓位");
                        before[i] -= amount;
                        made_room[i] += amount;
                    }
                }
            }

            self.base.step();
            self.step += 1;
            self.snapshot = self.base.snapshot();
            let after = products(&self.snapshot);
            for i in 0..2 {
                delivered[i] += after[i] - before[i];
                if self.blocked[i] {
                    assert_eq!(after[i], CAP);
                } else if self.sink == Sink::Spare {
                    assert!(after[i] < CAP / 2, "有余量档仓库始终远未满");
                }
            }

            if let Some(row) = rows(&self.snapshot, "制造中").next()
                && number(&row[1][1]) == 7
            {
                assert_eq!(row[0], self.crusher);
                let item = &row[1][0]["原料"][0][0];
                let i = RAW
                    .iter()
                    .position(|&x| json!(x) == *item)
                    .expect("粉碎配方");
                batch_starts[i] += 1;
                if let Some((previous_step, previous_item)) = last_batch {
                    let delta = self.step - previous_step;
                    let [min, max] = interval.unwrap_or([delta, delta]);
                    interval = Some([min.min(delta), max.max(delta)]);
                    alternating &= previous_item != i;
                }
                last_batch = Some((self.step, i));
            }

            let stock = machine_goods(&self.snapshot, self.crusher, Slot::Stock(0));
            let (item, count) = stock[0][0]
                .as_str()
                .map_or(("空", 0), |item| (item, number(&stock[0][1])));
            let [min, max] = stock_ranges.entry(item.into()).or_insert([count, count]);
            *min = (*min).min(count);
            *max = (*max).max(count);
        }

        let end_stock = equivalent_inventory(&self.snapshot);
        for i in 0..2 {
            assert_eq!(
                start_stock[i] + accepted_feed[i] * YIELD[i],
                delivered[i] + end_stock[i],
                "按配方折算的全线物料守恒"
            );
            if self.sink == Sink::Matched {
                assert!(made_room[i] <= (WINDOW / PACE) * YIELD[i]);
            }
            if self.blocked[i] {
                assert_eq!(delivered[i], 0, "堵侧零入仓");
            }
        }
        json!({
            "绝对步数": [from, self.step],
            "出货": delivered,
            "原料进源头件数": accepted_feed,
            "粉末腾出仓位": made_room,
            "开工批次": batch_starts,
            "连续开工相隔步数范围": interval,
            "相邻开工均换种": (batch_starts.iter().sum::<usize>() > 1).then_some(alternating),
            "存货格步末各物品件数范围": stock_ranges,
            "窗首末状态复现": start_state == cycle_state(&self.snapshot, self.sink, self.blocked),
            "窗末": observation(&self.snapshot, self.crusher),
        })
    }
}

fn experiment(base: &LegalBase, crusher: Id, sink: Sink) -> (Value, LegalBase) {
    let mut steady = Run::new(base.clone(), crusher, sink);
    let warmup = steady.window();
    let baseline = steady.window();
    assert_eq!(
        baseline["出货"],
        json!([300, 200]),
        "{}平稳窗",
        sink.label()
    );
    assert_eq!(baseline["开工批次"], json!([100, 100]));
    assert_eq!(baseline["连续开工相隔步数范围"], json!([8, 8]));
    assert_eq!(baseline["相邻开工均换种"], true);
    assert_eq!(baseline["窗首末状态复现"], true);
    if sink == Sink::Matched {
        assert_eq!(baseline["粉末腾出仓位"], json!([300, 200]));
    }

    let mut cases = Vec::new();
    for (label, blocked) in [
        ("双堵", [true, true]),
        ("只堵荞花粉末", [false, true]),
        ("只堵砂叶粉末", [true, false]),
    ] {
        let mut run = steady.clone();
        run.set_block(blocked);
        let during: Vec<_> = (0..4).map(|_| run.window()).collect();
        let before = run.snapshot.clone();
        assert_eq!(
            during[3]["窗首末状态复现"],
            true,
            "{} {label} 堵住末窗",
            sink.label()
        );
        run.set_block([false; 2]);
        let after: Vec<_> = (0..6).map(|_| run.window()).collect();
        cases.push(json!({
            "堵法": label,
            "堵住期间": during,
            "放开前快照": before,
            "放开后": after,
            "放开末快照": run.snapshot,
        }));
    }

    (
        json!({"下游": sink.label(), "冷启动首窗": warmup, "平稳窗": baseline, "堵塞试验": cases}),
        steady.base,
    )
}

fn main() -> Result<(), Box<dyn std::error::Error>> {
    let output = std::env::args_os()
        .nth(1)
        .map_or_else(|| PathBuf::from("."), PathBuf::from);
    let drawing_dir = output.join(".图面");
    fs::create_dir_all(&drawing_dir)?;
    let mut rigs = Vec::new();
    for (name, input) in [
        ("甲", include_str!("../摆件甲.json")),
        ("乙", include_str!("../摆件乙.json")),
    ] {
        let mut layout = sketch::assemble(&serde_json::from_str(input)?)?;
        layout.site.check_problem()?;
        let crusher = layout
            .placements
            .iter()
            .find(|placement| matches!(placement.kind, PlacementKind::制造(MachineKind::粉碎机, _)))
            .expect("摆件表有粉碎机")
            .id;
        assert!(layout.site.powered().contains(&crusher), "粉碎机有电");
        let (spare, baseline) = experiment(&layout.base, crusher, Sink::Spare);
        let (matched, _) = experiment(&layout.base, crusher, Sink::Matched);
        layout.base = baseline;
        fs::write(
            drawing_dir.join(format!("装置{name}.json")),
            serde_json::to_vec(&layout.drawing(true)?)?,
        )?;
        rigs.push(json!({"装置": name, "粉碎机编号": crusher, "两档": [spare, matched]}));
    }
    let data = json!({
        "物品顺序": POWDER,
        "原料顺序": RAW,
        "批产量": YIELD,
        "每种料相隔步数": PACE,
        "观察窗步数": WINDOW,
        "装置": rigs,
    });
    fs::write(
        output.join("读数.json"),
        serde_json::to_string_pretty(&data)? + "\n",
    )?;
    Ok(())
}
