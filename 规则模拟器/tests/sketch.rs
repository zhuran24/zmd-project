use endfield_sim::{
    Action, Channel, Event, Id, LegalBase, run_script,
    site::{Dir, PlacementKind},
    sketch::{Sketch, assemble},
    sketch_state,
};
use serde_json::{Value, json};
use std::collections::BTreeSet;

const A: &str = include_str!("../画图/例子/装置甲.json");
const B: &str = include_str!("../画图/例子/装置乙.json");
const SEPARATE: &str = include_str!("../画图/例子/真机分口.json");
const MERGED: &str = include_str!("../画图/例子/真机合口.json");

fn example(s: &str) -> Sketch {
    assemble(&serde_json::from_str(s).unwrap()).unwrap()
}

#[test]
fn placements_match_both_original_tables() {
    let cases = [
        (
            A,
            include_str!("../../求解器/规则修订/2026-11-29-混做机器堵后/摆件甲.md"),
        ),
        (
            B,
            include_str!("../../求解器/规则修订/2026-11-29-混做机器堵后/摆件乙.md"),
        ),
    ];
    for (s, table) in cases {
        let expected = table
            .lines()
            .skip(2)
            .filter(|row| !row.contains("|协议核心("))
            .map(|row| {
                let cols: Vec<_> = row.split('|').collect();
                format!("{} {}", cols[4], cols[5])
            })
            .collect::<Vec<_>>();
        let plan = example(s);
        let actual = plan
            .placements
            .iter()
            .map(|p| format!("({},{}) {:?}", p.pos.i(), p.pos.j(), p.kind))
            .collect::<Vec<_>>();
        assert_eq!(expected, actual);
        assert_eq!(expected.len(), plan.order.len());
    }
}

#[test]
fn screenshot_ports_and_power() {
    let mut separate_layout = Vec::new();
    for (s, seed_inputs, grinder_inputs) in [(SEPARATE, vec![10, 14], 2), (MERGED, vec![12], 1)] {
        let plan = example(s);
        let data = plan.drawing(false).unwrap();
        let units = data["摆件"].as_array().unwrap();
        let ports = |name, output| {
            let u = units.iter().find(|u| u["名"] == name).unwrap();
            u["端口"]
                .as_array()
                .unwrap()
                .iter()
                .filter(|p| p["出"] == output && p["接通"] == true)
                .map(|p| p["格"][1].as_u64().unwrap())
                .collect::<BTreeSet<_>>()
        };
        assert_eq!(ports("C", false), seed_inputs.into_iter().collect());
        assert_eq!(ports("粉碎", false).len(), grinder_inputs);
        assert_eq!(ports("C", true), [11, 12, 13, 14].into_iter().collect());
        assert_eq!(ports("荞花", true).len(), 2);
        assert_eq!(ports("砂叶", true).len(), 2);
        assert!(units.iter().all(|u| u["有电"] != false));
        let fixed_layout: Vec<_> = units
            .iter()
            .filter(|u| u["种类"] != "传送带" && u["种类"] != "汇流器")
            .map(|u| json!([u["名"], u["种类"], u["朝向"], u["矩形"]]))
            .collect();
        if s == SEPARATE {
            separate_layout = fixed_layout;
        } else {
            assert_eq!(fixed_layout, separate_layout);
        }
        let crop = |y| {
            if y <= 12 {
                "砂叶种子"
            } else {
                "荞花种子"
            }
        };
        for u in plan.drawing(true).unwrap()["摆件"].as_array().unwrap() {
            let y = u["矩形"][1].as_i64().unwrap();
            if u["种类"] == "物品准入口" {
                assert_eq!(u["放行"], crop(y));
            } else if u["种类"] == "种植机" {
                assert_eq!(u["状态"]["物品格"][0][2], json!([[crop(y), 40]]));
            }
        }
    }
}

#[test]
fn both_boxes_full_reaches_original_frozen_cycle() {
    let mut s = example(A);
    s.play_demo().unwrap();
    let data = s.drawing(true).unwrap();
    let c = &data["摆件"][0]["状态"];
    assert_eq!(c["堵塞"], true);
    assert_eq!(c["物品格"][0][2], json!([["荞花", 50]]));
    let before = s.base.snapshot();
    for _ in 0..4 {
        s.base.step()
    }
    assert_eq!(before, s.base.snapshot());
}

#[test]
fn ambiguous_and_out_of_range_ports_are_rejected() {
    for selector in [json!(1), json!("左"), json!("左 0"), json!("左 4")] {
        let doc = json!({"版本":1,"施工":[{"种类":["协议核心","左右"],"名":"核","位置":[10,10]}],"开局":[["指向","核",selector,"蓝铁矿"]]});
        assert!(assemble(&doc).is_err());
    }
    let s = assemble(
        &json!({"版本":1,"施工":[{"种类":["协议核心","左右"],"名":"核","位置":[10,10]},
        {"种类":["桥接器","下"],"贴口":["核","出","左 3"]},{"种类":["协议储存箱","左"],"位置":[6,17]}],
        "开局":[["指向","核","左 3","蓝铁矿"]]}),
    )
    .unwrap();
    assert_eq!(s.order, [1, 2, 6]);
    assert_eq!(s.base.snapshot()["取货指向"], json!([[[1, 5], "蓝铁矿"]]));
    assert_eq!((s.placements[1].pos.i(), s.placements[1].pos.j()), (9, 17));
}

#[test]
fn obstructed_path_and_wrong_polarity_are_local_errors() {
    let mut doc = json!({"版本":1,"施工":[{"名":"甲","种类":["制造","粉碎机","右"],"位置":[1,1]},
        {"名":"乙","种类":["协议储存箱","右"],"靠边":["甲","右",3,"末"]},
        {"种类":["供电桩"],"位置":[5,2]},{"从":["甲",2],"到":["乙",2]}]});
    let error = |v: &Value| assemble(v).err().unwrap();
    assert!(error(&doc).contains("(5,2)"));
    doc["施工"][2] = json!({"种类":["物品准入口","左"],"贴口":["甲","出",2]});
    assert!(error(&doc).contains("没对上"));
}

#[test]
fn dangling_belt_draws_with_contacts_but_cannot_run() {
    let input = json!({
        "版本": 1,
        "施工": [
            {"名":"磨","种类":["制造","粉碎机","右"],"位置":[10,10]},
            {"名":"门","种类":["物品准入口","右"],"贴口":["磨","出",2]},
            {"名":"断头带","种类":["传送带","左","右"],"位置":[14,11]}
        ],
        "开局": [["放行","门","荞花种子"]],
        "演示": [["走",1]]
    })
    .to_string();
    let mut output = Vec::new();
    run_script(&input, &mut output).unwrap();
    let data: Value = serde_json::from_slice(&output).unwrap();
    let [machine, gate, belt] = data["摆件"].as_array().unwrap().as_slice() else {
        panic!("expected a machine, a gate and a belt");
    };
    let contacts = |unit: &Value, output| {
        unit["端口"]
            .as_array()
            .unwrap()
            .iter()
            .filter(|p| p["出"] == output && p["接通"] == true)
            .map(|p| p["格"].clone())
            .collect::<Vec<_>>()
    };
    assert_eq!(machine["有电"], false);
    assert_eq!(contacts(machine, true), [json!([12, 11])]);
    assert_eq!(gate["放行"], "荞花种子");
    assert_eq!(contacts(gate, true), [json!([13, 11])]);
    let belt_ports = belt["端口"].as_array().unwrap();
    assert_eq!(belt_ports.len(), 2);
    for port in belt_ports {
        assert_eq!(port["接通"], !port["出"].as_bool().unwrap());
    }
    assert!(
        data["摆件"]
            .as_array()
            .unwrap()
            .iter()
            .all(|u| u.get("状态").is_none())
    );
    for steps in [Some(1), None] {
        assert!(
            sketch_state(&input, steps)
                .unwrap_err()
                .contains("现布局走不通")
        );
    }
}

fn piece(name: &str, kind: &str, direction: &str, position: [u8; 2]) -> Value {
    json!({"名": name, "种类": [kind, direction], "位置": position})
}

fn link(from: (&str, &str), to: (&str, &str), turns: &[[u8; 2]]) -> Value {
    json!({"从": from, "到": to, "经": turns})
}

fn supplied_sketch(construction: Vec<Value>, sources: &[&str]) -> Sketch {
    let load: Vec<_> = sources
        .iter()
        .map(|name| json!(["放货", name, "源矿", 300]))
        .collect();
    assemble(&json!({"版本": 1, "施工": construction, "开局": load})).unwrap()
}

fn straight_line(with_bridges: bool) -> Sketch {
    let mut rows = vec![
        piece("源", "协议储存箱", "右", [2, 14]),
        piece("收", "协议储存箱", "右", [24, 14]),
    ];
    if with_bridges {
        rows.extend([
            piece("桥甲", "桥接器", "上", [12, 15]),
            piece("桥乙", "桥接器", "上", [13, 15]),
            link(("源", "右 2"), ("桥甲", "左"), &[]),
            link(("桥乙", "右"), ("收", "左 2"), &[]),
        ]);
    } else {
        rows.push(link(("源", "右 2"), ("收", "左 2"), &[]));
    }
    supplied_sketch(rows, &["源"])
}

fn snake_crossing(spacing: u8) -> Sketch {
    let [a, b, c, d] = [0, 1, 2, 3].map(|i| 12 + i * spacing);
    let mut rows = vec![
        piece("横源", "协议储存箱", "右", [2, 14]),
        piece("横收", "协议储存箱", "右", [24, 14]),
        piece("纵源", "协议储存箱", "下", [d - 1, 4]),
        piece("纵收", "协议储存箱", "上", [a - 1, 4]),
    ];
    let bridges = ["桥甲", "桥乙", "桥丙", "桥丁"];
    rows.extend(
        bridges
            .into_iter()
            .zip([a, b, c, d])
            .map(|(name, x)| piece(name, "桥接器", "上", [x, 15])),
    );
    rows.push(link(("横源", "右 2"), ("桥甲", "左"), &[]));
    for pair in bridges.windows(2) {
        rows.push(link((pair[0], "右"), (pair[1], "左"), &[]));
    }
    rows.extend([
        link(("桥丁", "右"), ("横收", "左 2"), &[]),
        link(("纵源", "下 2"), ("桥丁", "上"), &[]),
        link(("桥丁", "下"), ("桥丙", "下"), &[[d, 16], [c, 16]]),
        link(("桥丙", "上"), ("桥乙", "上"), &[[c, 14], [b, 14]]),
        link(("桥乙", "下"), ("桥甲", "下"), &[[b, 16], [a, 16]]),
        link(("桥甲", "上"), ("纵收", "下 2"), &[]),
    ]);
    supplied_sketch(rows, &["横源", "纵源"])
}

fn parallel_crossing(spacing: u8) -> Sketch {
    let second = 11 + spacing;
    let rows = vec![
        piece("横源甲", "协议储存箱", "右", [3, 9]),
        piece("横收甲", "协议储存箱", "右", [20, 9]),
        piece("横源乙", "协议储存箱", "右", [3, second]),
        piece("横收乙", "协议储存箱", "右", [20, second]),
        piece("纵源", "协议储存箱", "下", [11, 3]),
        piece("纵收", "协议储存箱", "下", [11, 20]),
        piece("桥甲", "桥接器", "上", [12, 11]),
        piece("桥乙", "桥接器", "上", [12, second]),
        link(("横源甲", "右 3"), ("桥甲", "左"), &[]),
        link(("桥甲", "右"), ("横收甲", "左 3"), &[]),
        link(("横源乙", "右 1"), ("桥乙", "左"), &[]),
        link(("桥乙", "右"), ("横收乙", "左 1"), &[]),
        link(("纵源", "下 2"), ("桥甲", "上"), &[]),
        link(("桥甲", "下"), ("桥乙", "上"), &[]),
        link(("桥乙", "下"), ("纵收", "上 2"), &[]),
    ];
    supplied_sketch(rows, &["横源甲", "横源乙", "纵源"])
}

fn reverse_cells(plan: &Sketch, incoming: Dir, bridge_count: usize) -> Vec<Id> {
    let ids: Vec<_> = plan
        .placements
        .iter()
        .filter(|p| matches!(p.kind, PlacementKind::桥接器(_)))
        .map(|p| p.id + incoming as Id)
        .collect();
    assert_eq!(ids.len(), bridge_count);
    for pair in ids.windows(2) {
        assert!(
            plan.base
                .history()
                .contains(&Event::Connect(Channel(pair[1], pair[0])))
        );
    }
    ids
}

fn assert_empty(snapshot: &Value, ids: &[Id]) {
    assert!(
        snapshot["货"]
            .as_array()
            .unwrap()
            .iter()
            .all(|row| { !ids.contains(&row[0][0].as_u64().unwrap()) }),
        "反向桥格有货：{snapshot}"
    );
}

fn receipts(plan: &mut Sketch, sinks: &[&str], reverse: &[Id]) -> Vec<u64> {
    let drawing = plan.drawing(false).unwrap();
    let ids: Vec<_> = sinks
        .iter()
        .map(|name| {
            drawing["摆件"]
                .as_array()
                .unwrap()
                .iter()
                .find(|row| row["名"] == *name)
                .unwrap()["号"]
                .as_u64()
                .unwrap()
        })
        .collect();
    let counts = |snapshot: &Value| {
        ids.iter()
            .map(|&id| {
                snapshot["货"]
                    .as_array()
                    .unwrap()
                    .iter()
                    .filter(|row| row[0][0] == id)
                    .map(|row| row[1][0][1].as_u64().unwrap())
                    .sum::<u64>()
            })
            .collect::<Vec<_>>()
    };
    let run = |base: &mut LegalBase, n| {
        for _ in 0..n {
            base.step();
            assert_empty(&base.snapshot(), reverse);
        }
        counts(&base.snapshot())
    };
    assert_empty(&plan.base.snapshot(), reverse);
    let start = run(&mut plan.base, 256);
    run(&mut plan.base, 160)
        .iter()
        .zip(start)
        .map(|(end, start)| end - start)
        .collect()
}

fn compare_crossing(
    mut adjacent: Sketch,
    mut control: Sketch,
    sinks: &[&str],
    incoming: Dir,
    n: usize,
) {
    let reverse = reverse_cells(&adjacent, incoming, n);
    let expected = receipts(&mut control, sinks, &[]);
    assert_eq!(expected, vec![20; sinks.len()]); // Full speed: one item per 8 steps.
    assert_eq!(receipts(&mut adjacent, sinks, &reverse), expected);
}

#[test]
fn two_adjacent_bridges_keep_a_straight_line_at_full_speed() {
    compare_crossing(
        straight_line(true),
        straight_line(false),
        &["收"],
        Dir::右,
        2,
    );
}

#[test]
fn four_adjacent_bridges_keep_the_main_and_snaking_lines_at_full_speed() {
    compare_crossing(
        snake_crossing(1),
        snake_crossing(2),
        &["横收", "纵收"],
        Dir::右,
        4,
    );
}

#[test]
fn two_adjacent_bridges_cross_two_parallel_belts_at_full_speed() {
    compare_crossing(
        parallel_crossing(1),
        parallel_crossing(2),
        &["横收甲", "横收乙", "纵收"],
        Dir::下,
        2,
    );
}

#[test]
fn adjacent_bridges_survive_offline_rebuild_midstream() {
    let mut plan = snake_crossing(1);
    let reverse = reverse_cells(&plan, Dir::右, 4);
    for _ in 0..256 {
        assert_empty(&plan.base.snapshot(), &reverse);
        plan.base.step();
    }
    let mut rebuilt = plan.base.clone();
    plan.order.reverse();
    let history = plan.site.history(&plan.order, &Default::default()).unwrap();
    assert_ne!(rebuilt.history(), history);
    rebuilt.apply(&Action::Offline(history.clone())).unwrap();
    assert_eq!(rebuilt.history(), history);
    assert_eq!(rebuilt.snapshot(), plan.base.snapshot());
    assert_empty(&rebuilt.snapshot(), &reverse);
    for step in 1..=160 {
        plan.base.step();
        rebuilt.step();
        let snapshot = rebuilt.snapshot();
        assert_eq!(snapshot, plan.base.snapshot(), "离线后的第 {step} 步");
        assert_empty(&snapshot, &reverse);
    }
}
