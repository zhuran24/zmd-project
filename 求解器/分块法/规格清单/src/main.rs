mod simulation;
mod spec;
use spec::catalog_json as json;

use endfield_sim::Res;
use serde::{Serialize, de::DeserializeOwned};
use std::{env, fs};

pub fn read<T: DeserializeOwned>(path: &str) -> Res<T> {
    let bytes = fs::read(path).map_err(|e| format!("{path}: {e}"))?;
    serde_json::from_slice(&bytes).map_err(|e| format!("{path}: {e}"))
}

pub fn save(path: &str, value: &impl Serialize) -> Res<()> {
    let mut bytes = serde_json::to_vec_pretty(value).map_err(|e| e.to_string())?;
    bytes.push(b'\n');
    fs::write(path, bytes).map_err(|e| format!("{path}: {e}"))
}

fn run() -> Res<()> {
    match env::args().skip(1).collect::<Vec<_>>().as_slice() {
        [cmd, table] if cmd == "核对" => {
            println!("{}", serde_json::to_string_pretty(&spec::check(&read(table)?)?).unwrap());
        }
        [cmd, table, mode, output] if cmd == "生成" => {
            let table = read(table)?;
            spec::check(&table)?;
            save(output, &spec::generate(&table, mode)?)?;
        }
        [cmd, net, output] if cmd == "追加" => {
            simulation::extra::run(&read(net)?, output)?;
        }
        [cmd, net, output] if cmd == "验收" => {
            simulation::run(&read(net)?, output)?;
        }
        _ => return Err("用法：./核对 [规格表.json]；./生成 规格表.json 储存箱|核心直入 逻辑网.json；./运行 验收|追加 逻辑网.json 报告.json".into()),
    }
    Ok(())
}

fn main() {
    if let Err(error) = run() {
        eprintln!("{error}");
        std::process::exit(1);
    }
}
