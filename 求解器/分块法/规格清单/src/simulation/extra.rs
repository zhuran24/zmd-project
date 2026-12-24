//! 三种补充工况都从同一冷启动周期入口独立演化。报告沿用旧对表格式。

use super::{CAP, Fixture, PRODUCTS, build, history, probe, shuffle, step};
use crate::{save, spec::Net};
use endfield_sim::{Action, LegalBase, Res};
use serde_json::{Value, json};

pub fn run(net: &Net, output: &str) -> Res<()> {
    let fixture = build(net)?;
    let (start, initial) = probe(&fixture.base, net, [true, true])?;
    let initial = initial.ok_or("冷启动未入环")?;
    save(
        output,
        &json!({
            "收口":net.mode, "冷启动":start,
            "错相双短堵": short_jam(&initial,net)?,
            "自然满仓错开放":{"结果":natural_jam(&initial,net)?},
            "非入口相位重建":rebuild(&initial,&fixture,net)?
        }),
    )
}

fn short_jam(initial: &LegalBase, net: &Net) -> Res<Value> {
    let mut short = initial.clone();
    advance(&mut short, 7, [true, true])?;
    fill(&mut short, 0)?;
    fill(&mut short, 1)?;
    let (during_short, short_full) = advance(&mut short, 53, [false, false])?;
    release(&mut short, 0)?;
    release(&mut short, 1)?;
    let short_after = after_release(&short, net)?;
    Ok(json!({"起始相位":7,"堵步数":53,"堵期交付":during_short,
        "两仓保持满":short_full,"放开后":short_after,
        "通过":short_full && short_after["稳态"]["通过"] == true}))
}

fn natural_jam(initial: &LegalBase, net: &Net) -> Res<Value> {
    let mut natural = initial.clone();
    advance(&mut natural, 31, [true, true])?;
    let mut full_at = [None, None];
    let mut after_first_full = [0, 0];
    for s in 1..=1_250_000 {
        step(&mut natural, [false, false])?;
        for i in 0..2 {
            let stock = natural.warehouse(PRODUCTS[i]);
            if stock == CAP && full_at[i].is_none() {
                full_at[i] = Some(s);
                if full_at[1 - i].is_none() {
                    after_first_full = PRODUCTS.map(|item| natural.warehouse(item));
                }
            }
        }
        if full_at.iter().all(Option::is_some) {
            break;
        }
    }
    let natural_pass = full_at.iter().all(Option::is_some);
    let natural_row = if natural_pass {
        let (_, both_full) = advance(&mut natural, 173, [false, false])?;
        let before_release = PRODUCTS.map(|item| natural.warehouse(item));
        release(&mut natural, 1)?;
        let (one_open, battery_stayed_full) = advance(&mut natural, 497, [false, true])?;
        let (capsule_only_steady, _) = probe(&natural, net, [false, true])?;
        release(&mut natural, 0)?;
        let after = after_release(&natural, net)?;
        json!({"起始相位":31,"自然到满步数":full_at,"首次满仓时仓量":after_first_full,
            "双满保持步数":173,"双满保持":both_full,"首次放开前仓量":before_release,
            "先放开":"胶囊","单开步数":497,"单开交付":one_open,
            "电池仓保持满":battery_stayed_full,"若继续仅放开胶囊":capsule_only_steady,
            "双开后":after,"通过":both_full && battery_stayed_full
                && capsule_only_steady["通过"] == true && after["稳态"]["通过"] == true})
    } else {
        json!({"起始相位":31,"自然到满步数":full_at,"探测上限":1_250_000,
            "末仓量":PRODUCTS.map(|item| natural.warehouse(item)),"通过":false})
    };
    Ok(natural_row)
}

fn rebuild(initial: &LegalBase, f: &Fixture, net: &Net) -> Res<Value> {
    let mut phased = initial.clone();
    advance(&mut phased, 73, [true, true])?;
    let mut u = f.units.clone();
    let mut b = f.belts.clone();
    u.reverse();
    shuffle(&mut b, &mut 104729u64);
    let events = history(&u, &b);
    let changed = phased.history() != events;
    let mut rebuilt = phased.clone();
    rebuilt.apply(&Action::Offline(events))?;
    let same = phased.same_runtime_state(&rebuilt, &[]);
    let (offline_steady, _) = probe(&rebuilt, net, [true, true])?;
    let mut expected = [0u64; 2];
    let mut got = expected;
    let mut gap = expected;
    let mut first_gap = [None; 2];
    for s in 1..=160 {
        let a = step(&mut phased, [true, true])?;
        let b = step(&mut rebuilt, [true, true])?;
        for i in 0..2 {
            expected[i] += a[i];
            got[i] += b[i];
            let short = expected[i].saturating_sub(got[i]);
            gap[i] = gap[i].max(short);
            if short > 0 && first_gap[i].is_none() {
                first_gap[i] = Some(s);
            }
        }
    }
    let offline_row = json!({"相位":73,"历史确有改变":changed,
        "重建顺序":"非带单位倒序，传送带随机序（种子104729）",
        "即时状态保留":same,"首窗步数":160,"原序首窗交付":expected,
        "重建首窗交付":got,"首窗最大累计短缺":gap,"首次落后步":first_gap,
        "稳态":offline_steady,"产率和即时状态通过":changed && same && offline_steady["通过"] == true,
        "按原首窗标准通过":changed && same && offline_steady["通过"] == true && gap == [0,0]});
    Ok(offline_row)
}

fn fill(base: &mut LegalBase, index: usize) -> Res<()> {
    let item = PRODUCTS[index];
    base.apply(&Action::Store(item, CAP - base.warehouse(item)))
}

fn release(base: &mut LegalBase, index: usize) -> Res<()> {
    let item = PRODUCTS[index];
    base.apply(&Action::Retrieve(item, base.warehouse(item)))
}

fn advance(base: &mut LegalBase, steps: u64, open: [bool; 2]) -> Res<([u64; 2], bool)> {
    let mut counts = [0; 2];
    let mut full = true;
    for _ in 0..steps {
        let got = step(base, open)?;
        for i in 0..2 {
            counts[i] += got[i];
            full &= open[i] || base.warehouse(PRODUCTS[i]) == CAP;
        }
    }
    Ok((counts, full))
}

fn after_release(base: &LegalBase, net: &Net) -> Res<Value> {
    let (steady, _) = probe(base, net, [true, true])?;
    let (first, _) = advance(&mut base.clone(), 160, [true, true])?;
    Ok(json!({"首个160步交付":first,"稳态":steady}))
}
