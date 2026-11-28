"""Compare the field CLI, frozen JSONL (including final LF) and live Lean."""
import json
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from common import MODEL, ROOT, build, equal, outputs


def verify(path):
    rust, lean = outputs(path)
    equal(path.name + " Rust/黄金", rust, path.with_suffix(".jsonl").read_bytes())
    equal(path.name + " Rust/Lean", rust, lean)
    cases = len(json.loads(path.read_bytes())["场地"])
    rows = [json.loads(line) for line in rust.splitlines()]
    assert len(rows) == cases
    refused = rows.count("拒绝")
    assert all(row == "拒绝" or set(row) == {"供电", "历史", "端口"} for row in rows)
    return cases, cases - refused, refused


if __name__ == "__main__":
    build()
    directory = MODEL / "对拍" / "场地黄金"
    files = sorted(directory.glob("*.json"))
    assert {p.stem for p in files} == {p.stem for p in directory.glob("*.jsonl")}
    with ThreadPoolExecutor(max_workers=4) as pool:
        counts = tuple(map(sum, zip(*pool.map(verify, files))))
    assert (len(files), *counts) == (26, 3361, 3312, 49)
    print(f"{len(files)} 份，{counts[0]} 例，建成 {counts[1]}、拒绝 {counts[2]}，三方逐字节全等")
    for name in ("golden", "interfaces", "random_diff"):
        subprocess.run([sys.executable, "-B", ROOT / "验收" / f"{name}.py"], cwd=ROOT, check=True)
