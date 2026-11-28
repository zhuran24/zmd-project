"""Gate 3. Compare all generated permutations, then feed selected fields to the step engines."""
import json
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor

from common import MODEL, ROOT, build, compact, equal, outputs

WORK = ROOT / "验收" / "随机输入" / "场地"
SEED = 20261128
ORDERS = 3


def verify_chunk(path):
    rust, lean = outputs(path)
    equal(path.name, rust, lean)
    # Keep only successfully compared columns for choosing the chained cases.
    rows = [json.loads(line) for line in rust.splitlines()]
    examples = json.loads(path.read_bytes())["场地"]
    assert len(rows) == len(examples)
    layouts = []
    for start in range(0, len(rows), ORDERS + 1):
        good = rows[start:start + ORDERS]
        assert len(good) == ORDERS and rows[start + ORDERS] == "拒绝", (path, start)
        assert all(isinstance(row, dict) for row in good), (path, start)
        assert all((r["供电"], r["端口"]) == (good[0]["供电"], good[0]["端口"]) for r in good)
        pairs = examples[start:start + ORDERS]
        assert len({tuple(p["号"] for p in ex["摆件"]) for ex in pairs}) == ORDERS
        layouts.append((pairs, good[0]))
    return layouts


def fields(mode, count):
    source = WORK / f"{mode}.json"
    with source.open("wb") as stream:
        subprocess.run([sys.executable, "-B", MODEL / "对拍" / "生成场地.py",
                        "--模式", mode, "--种子", str(SEED), "--场地数", str(count),
                        "--排列数", str(ORDERS)], check=True, stdout=stream)
    examples = json.loads(source.read_bytes())["场地"]
    assert len(examples) == count * (ORDERS + 1)
    paths = []
    chunk = 20 * (ORDERS + 1)
    for i in range(0, len(examples), chunk):
        path = WORK / f"{mode}-{i // chunk:03}.json"
        path.write_text(compact({"版本": 1, "场地": examples[i:i + chunk]}))
        paths.append(path)
    with ThreadPoolExecutor(max_workers=4) as pool:
        layouts = [layout for group in pool.map(verify_chunk, paths) for layout in group]
    print(f"{mode} {count} 张 × {ORDERS} 个排列，另 {count} 个拒绝例，0 差异，种子 {SEED}", flush=True)
    return layouts


if __name__ == "__main__":
    from site_chain import chain
    build()
    WORK.mkdir(parents=True, exist_ok=True)
    packed = fields("密铺", 1000)
    fields("模板", 100)
    chain(WORK, packed)
