use endfield_sim::{Res, run_script};
use std::{
    env, fs,
    io::{self, Write},
    path::Path,
    process::ExitCode,
};
fn run(path: &Path, state: Option<Option<u64>>) -> Res<()> {
    let input = fs::read_to_string(path).map_err(|e| e.to_string())?;
    let mut out = io::BufWriter::new(io::stdout().lock());
    let result = match state {
        None => run_script(&input, &mut out),
        Some(steps) => writeln!(out, "{}", endfield_sim::sketch_state(&input, steps)?)
            .map_err(|e| e.to_string()),
    };
    out.flush().map_err(|e| e.to_string())?;
    result
}
fn main() -> ExitCode {
    let paths: Vec<_> = env::args_os().skip(1).collect();
    let (path, state) = match paths.as_slice() {
        [p] => (p, None),
        [p, flag] if flag == "--演示" => (p, Some(None)),
        [p, flag, n] if flag == "--走" => {
            let Some(n) = n.to_str().and_then(|s| s.parse::<u64>().ok()) else {
                eprintln!("步数须为非负整数");
                return ExitCode::from(2);
            };
            (p, Some(Some(n)))
        }
        _ => {
            eprintln!("用法 endfield-sim <脚本.json> [--走 N | --演示]");
            return ExitCode::from(2);
        }
    };
    match run(Path::new(path), state) {
        Ok(()) => ExitCode::SUCCESS,
        Err(e) => {
            eprintln!("{e}");
            ExitCode::FAILURE
        }
    }
}
