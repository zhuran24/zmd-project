//! Exercise the same checked Site through both orders before building step segments.
use super::{build_site, columns, read_example};
use crate::Res;
use std::{fs, path::Path};

#[test]
#[ignore = "验收/site_random.py 先生成配对的随机施工先后"]
fn chain_columns() -> Res<()> {
    let dir = Path::new(env!("CARGO_MANIFEST_DIR")).join("验收/随机输入/场地/串联");
    let input = fs::read_to_string(dir.join("两种先后.json")).unwrap();
    let pairs: Vec<[serde_json::Value; 2]> = serde_json::from_str(&input).unwrap();
    assert!(pairs.len() >= 100);
    for (i, [initial, reordered]) in pairs.iter().enumerate() {
        let (pieces, ranks) = read_example(initial)?;
        let (other, new_ranks) = read_example(reordered)?;
        let first: Vec<_> = pieces.iter().map(|p| p.id).collect();
        let second: Vec<_> = other.iter().map(|p| p.id).collect();
        let site = build_site(pieces)?;
        let mut rows = String::new();
        for (order, ranks) in [(&first, &ranks), (&second, &new_ranks)] {
            let row = columns(site.history(order, ranks)?, site.powered(), site.ports());
            rows.push_str(&row.to_string());
            rows.push('\n');
        }
        fs::write(dir.join(format!("{i:03}-两种先后.jsonl")), rows).unwrap();
    }
    Ok(())
}
