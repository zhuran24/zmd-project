//! The third gate supplies live Lean legality decisions and JSONL traces.
use super::{Instruction, OracleRunner, history};
use crate::{LegalBase, Res, json};
use std::{fs, path::Path};

#[test]
#[ignore = "验收/site_random.py 先生成串联输入、Lean 判定和期望行"]
fn legal_chain() -> Res<()> {
    let dir = Path::new(env!("CARGO_MANIFEST_DIR")).join("验收/随机输入/场地/串联");
    let flags: Vec<bool> =
        serde_json::from_slice(&fs::read(dir.join("合法.json")).unwrap()).unwrap();
    assert!(flags.len() >= 100 && flags.contains(&true) && flags.contains(&false));
    let mut rows = 0;
    for (i, legal) in flags.iter().enumerate() {
        let script = fs::read_to_string(dir.join(format!("{i:03}-rust.json"))).unwrap();
        let doc = json::parse(&script)?;
        let segment = &doc["段"][0];
        let (params, rule) = OracleRunner::parameters(segment)?;
        assert_eq!(rule, "每步判两次");
        let h = history(&segment["历史"])?;
        let base = LegalBase::new(&h, params, &segment["状态"]);
        assert_eq!(base.is_ok(), *legal, "第 {i} 张与 Lean 历史.合法 不同");
        if !legal {
            continue;
        }
        let mut base = base?;
        let mut actual = String::new();
        for op in json::array(&segment["操作"])? {
            match Instruction::read(op)? {
                Instruction::Walk(n) => {
                    for _ in 0..n {
                        base.step();
                        actual.push_str(&base.snapshot().to_string());
                        actual.push('\n');
                    }
                }
                Instruction::Apply(action) => {
                    base.apply(&action)?;
                    actual.push_str(&base.snapshot().to_string());
                    actual.push('\n');
                }
            }
        }
        let expected = fs::read_to_string(dir.join(format!("{i:03}.jsonl"))).unwrap();
        assert_eq!(actual, expected, "第 {i} 张 LegalBase/Lean");
        rows += actual.lines().count();
    }
    println!("正式入口与 Lean 逐字节全等 {rows} 行");
    Ok(())
}
