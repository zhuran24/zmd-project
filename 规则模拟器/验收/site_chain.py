"""Compare Rust field → Rust steps and Lean field → Lean steps using the same scenario seed."""
import json
import subprocess
from concurrent.futures import ThreadPoolExecutor
from common import MODEL, ROOT, RUST, compact, equal
from random_diff import ITEMS, MATERIALS, TRANSPORT, RNG, network

SEED = 0xB20261128


def topology(columns):
    kinds, edges = network(columns["历史"])
    incoming = {b for _, b in edges}
    outgoing = {a for a, _ in edges}
    dangling = any(kinds[u] in TRANSPORT for u in incoming - outgoing)
    belts = {a: b for a, b in edges if kinds[a] == kinds[b] == "传送带"}
    for start in belts:
        at, seen = start, set()
        while at in belts:
            if at in seen:
                return dangling, True
            seen.add(at)
            at = belts[at]
    return dangling, False


def production_line(rng):
    # A pickup, a randomly gated line, and a powered machine feeding a box.
    pieces = []
    y, length = 5 + rng.below(60), 2 + rng.below(7)
    serial = rng.below(5000)

    def add(x, y, *kind):
        nonlocal serial
        serial += 1 + rng.below(8)
        pieces.append({"位置": [x, y], "号": serial, "种类": list(kind)})

    add(0, y - 1, "仓库取货口", "右")
    for x in range(1, length + 1):
        if rng.below(3) == 0:
            add(x, y, "物品准入口", "右")
        else:
            add(x, y, "传送带", "左", "右")
    add(length + 1, y - 1, "制造", rng.pick(["粉碎机", "精炼炉", "配件机", "塑形机"]), "右")
    add(length + 4, y, "传送带", "左", "右")
    add(length + 5, y - 1, "协议储存箱", "右")
    add(length + 2, y - 4, "供电桩")
    rng.shuffle(pieces)
    return [{"摆件": pieces, "核心先后": []}, {"摆件": list(reversed(pieces)), "核心先后": []}]


def segment(columns, rebuilt, seed):
    assert columns["供电"] == rebuilt["供电"] and columns["端口"] == rebuilt["端口"]
    assert columns["历史"] != rebuilt["历史"]
    rng = RNG(seed)
    kinds, _ = network(columns["历史"])
    cargo, stopped, boxes, gates, outlets, machines = [], [], [], [], [], []
    for u, k in sorted(kinds.items()):
        if k in TRANSPORT:
            if k == "物品准入口":
                gates.append(u)
            if rng.below(4) == 0:
                cell = [u, ["格", 0]]
                cargo.append([cell, [[rng.pick(ITEMS), 1]]])
                stopped.append([cell, rng.below(9)])
        elif k == "协议储存箱":
            boxes.append(u)
            cargo.append([[u, ["格", rng.below(6)]], [[rng.pick(ITEMS), 1 + rng.below(50)]]])
        elif k in MATERIALS:
            machines.append(u)
            cargo.append([[u, ["存货", 0]], [[rng.pick(MATERIALS[k]), 1 + rng.below(50)]]])
        elif k in ("协议核心", "仓库取货口"):
            outlets.extend((u, n) for n in range(6 if k == "协议核心" else 1))
        else:
            raise ValueError(k)

    policy = {"输入判定都没货时": "每步判两次", "传输排在几组之后": [[u, rng.below(4)] for u in boxes]}
    for key in ("离线后的计数", "改设定后的计数"):
        policy[key] = [rng.pick(["清空", "保留"]) for _ in range(2)]
    state = {"货": cargo, "已停": stopped, "仓库": [[x, 50 + rng.below(400)] for x in ITEMS],
             "取货指向": [[[u, n], rng.pick(ITEMS)] for u, n in outlets]}
    assert cargo
    changes = []
    if gates:
        changes.append(["设准入口", rng.pick(gates), rng.pick(ITEMS), 1 + rng.below(50), rng.below(6)])
    if boxes:
        changes.append(["设储存箱模式", rng.pick(boxes), True])
    if outlets:
        u, n = rng.pick(outlets)
        changes.append(["设取货指向", u, n, rng.pick(ITEMS)])
    if machines:
        changes.append(["拨开关", [rng.pick(machines)], False])
    assert changes
    rng.shuffle(changes)
    a, b = 10 + rng.below(20), 40 + rng.below(30)
    ops = [["走", a], changes[0], ["走", b - a], ["离线", rebuilt["历史"]], *changes[1:], ["走", 100 - b]]
    return dict(columns, 未定=policy, 状态=state, 操作=ops)


def check_case(task):
    work, index, pair = task
    path = work / f"{index:03}-场地.json"
    path.write_text(compact({"版本": 1, "场地": pair}))
    rust = (work / f"{index:03}-两种先后.jsonl").read_bytes()
    lean = subprocess.check_output(["lake", "exe", "对拍", path], cwd=MODEL)
    equal(path.name, rust, lean)
    traces = []
    for label, data, cmd, cwd in [("rust", rust, [RUST], ROOT), ("lean", lean, ["lake", "exe", "对拍"], MODEL)]:
        start, rebuilt = [json.loads(line) for line in data.splitlines()]
        s = segment(start, rebuilt, SEED + index)
        script = work / f"{index:03}-{label}.json"
        script.write_text(compact({"版本": 1, "段": [s]}))
        p = subprocess.run([*cmd, script], cwd=cwd, capture_output=True)
        if p.returncode:
            raise RuntimeError(f"{script} {cmd[0]} 退出 {p.returncode}\n{p.stderr.decode()}")
        traces.append(p.stdout)
    equal(path.name + " 步进", *traces)
    rows = traces[1].count(b"\n")
    assert rows == 100 + sum(op[0] != "走" for op in s["操作"])
    (work / f"{index:03}.jsonl").write_bytes(traces[1])
    return start["历史"], rebuilt["历史"], rows, topology(start)


def rust_test(name):
    result = subprocess.check_output(["cargo", "test", "--release", "--lib", name, "--",
                                      "--exact", "--ignored", "--nocapture"], cwd=ROOT, text=True)
    assert "1 passed; 0 failed" in result, result
    print(result, end="")


def chain(directory, packed):
    work = directory / "串联"
    work.mkdir(exist_ok=True)
    # Include an observed ordinary-belt cycle even when none occurs in the first 80 fields.
    cycle_index = next(i for i, (_, row) in enumerate(packed) if topology(row)[1])
    selected = list(range(80))
    if cycle_index not in selected:
        selected[-1] = cycle_index
    cases = [packed[i][0][:2] for i in selected]
    rng = RNG(SEED)
    cases += [production_line(rng) for _ in range(20)]
    assert len({compact(sorted(pair[0]["摆件"], key=lambda p: p["号"])) for pair in cases}) == len(cases)
    (work / "两种先后.json").write_text(compact(cases))
    rust_test("site_input::site_reorder::chain_columns")
    tasks = [(work, i, pair) for i, pair in enumerate(cases)]
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(check_case, tasks))

    histories = work / "历史.json"
    histories.write_text(compact([h for a, b, _, _ in results for h in (a, b)]))
    flags = subprocess.check_output(["lake", "env", "lean", "--run", ROOT / "验收" / "site_legal.lean", histories], cwd=MODEL)
    flags = [json.loads(line) for line in flags.splitlines()]
    assert len(flags) == 2 * len(cases) and flags[::2] == flags[1::2]
    legal = flags[::2]
    assert all(legal[80:]) and not all(legal)
    (work / "合法.json").write_text(compact(legal))
    rust_test("oracle::legal_replay::legal_chain")
    rows = sum(r[2] for r in results)
    tails, cycles = (sum(r[3][i] for r in results) for i in (0, 1))
    print(f"串联 {len(cases)} 张 × 100 步，{rows} 行，{tails} 张含断头、{cycles} 张含普通带环，"
          f"Lean 判合法和 LegalBase 逐行核对 {sum(legal)} 张，0 差异，种子 {SEED:#x}")
