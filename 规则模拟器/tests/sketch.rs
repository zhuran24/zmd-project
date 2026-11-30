use endfield_sim::{
    run_script,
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
