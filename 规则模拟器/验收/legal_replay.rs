//! Compare the formal Rust entry point to Lean replay traces.
use super::{Instruction, OracleRunner, history};
use crate::{LegalBase, Res, json};
use serde_json::Value;
use std::{fs, path::Path, process::Command};

fn formal_trace(mut base: LegalBase, operations: &Value) -> Res<String> {
    let mut actual = String::new();
    let mut emit = |base: &LegalBase| {
        actual.push_str(&base.snapshot().to_string());
        actual.push('\n');
    };
    for op in json::array(operations)? {
        match Instruction::read(op)? {
            Instruction::Walk(n) => {
                for _ in 0..n {
                    base.step();
                    emit(&base);
                }
            }
            Instruction::Apply(action) => {
                base.apply(&action)?;
                emit(&base);
            }
        }
    }
    Ok(actual)
}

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
        let actual = formal_trace(base?, &segment["操作"])?;
        let expected = fs::read_to_string(dir.join(format!("{i:03}.jsonl"))).unwrap();
        assert_eq!(actual, expected, "第 {i} 张 LegalBase/Lean");
        rows += actual.lines().count();
    }
    println!("正式入口与 Lean 逐字节全等 {rows} 行");
    Ok(())
}

#[test]
#[ignore = "先在规则模型/ 运行 lake build 对拍"]
fn adjacent_bridges_match_lean_replay() -> Res<()> {
    let root = Path::new(env!("CARGO_MANIFEST_DIR"));
    let path = root.join("验收/adjacent_bridges.json");
    let doc = json::parse(include_str!("adjacent_bridges.json"))?;
    let segment = &doc["段"][0];
    let (params, rule) = OracleRunner::parameters(segment)?;
    assert_eq!(rule, "每步判两次");
    let base = LegalBase::new(&history(&segment["历史"])?, params, &segment["状态"])?;
    let actual = formal_trace(base, &segment["操作"])?;
    let lean = Command::new("lake")
        .args(["--no-build", "exe", "对拍"])
        .arg(path)
        .current_dir(root.join("../规则模型"))
        .env("LEAN_NUM_THREADS", "1")
        .output()
        .map_err(|e| e.to_string())?;
    assert!(
        lean.status.success(),
        "{}",
        String::from_utf8_lossy(&lean.stderr)
    );
    assert_eq!(actual.as_bytes(), lean.stdout);
    assert_eq!(actual.lines().count(), 161);
    println!(
        "相邻桥：正式入口与 Lean 回放逐字节全等 {} 行",
        actual.lines().count()
    );
    Ok(())
}
