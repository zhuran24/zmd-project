"""用基线“先摆后连”给允许顶线的题出证明。补边题较宽松，只采信完整否定。"""

import argparse
from collections import Counter, defaultdict
import fcntl
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time

from contracts import (
    HERE,
    ROOT,
    compatible_ports,
    edge,
    external_work,
    key,
    normalized,
    output,
    read,
    rect_cells,
    roles,
    SIDES,
)

STAGED = HERE.parent / "先摆后连"


def binary(work, direct=False):
    source = STAGED / "packscan.cpp"
    content = source.read_bytes()
    if direct:
        source = HERE / "directscan.cpp"
        content += source.read_bytes()
    digest = hashlib.sha256(content).hexdigest()[:16]
    folder = work / "快证编译" / digest
    folder.mkdir(exist_ok=True, parents=True)
    exe = folder / "packscan"
    with (folder / "编译锁").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if not exe.exists():
            with (folder / "编译.log").open("w") as log:
                tmp = folder / "packscan.new"
                subprocess.run(
                    ["g++", "-O3", "-std=c++20", source, "-o", tmp],
                    check=True,
                    stdout=log,
                    stderr=log,
                    env=dict(os.environ, TMPDIR=str(folder)),
                )
                tmp.replace(exe)
    return exe


def passthrough_sides(p):
    """能在定边题同格收发的出口边；对边只有在一格宽/高时相交。"""
    w, h = p["框"][2:]
    inputs = [r for r in p["过界带"] if r["向"] == "进"]
    return {
        out["边"] for out in p["过界带"] if out["向"] == "出"
        for inc in inputs if compatible_ports(inc, out)
        and ((out["边"] in "左右") != (inc["边"] in "左右")
             or (w if out["边"] in "左右" else h) == 1)
    }


def padded(p):
    simple = {"版本", "框", "过界带", "规格"}
    extras = set(p) - simple
    if (
        extras - {"墙口", "成品箱"}
        or any(p[k] for k in extras)
        or not any(p["规格"].values())
    ):
        return None
    p = {k: v for k, v in p.items() if k in simple}
    produced = {tag for _, _, _, outs, _ in roles(p) for tag in outs}
    sides = passthrough_sides(p) | {
        r["边"]
        for r in p["过界带"]
        if r["向"] == "出" and (r["货"], r["速"]) in produced
    }
    x, y, w, h = p["框"]
    frame = [
        x - int("左" in sides),
        y - int("上" in sides),
        w + int("左" in sides) + int("右" in sides),
        h + int("上" in sides) + int("下" in sides),
    ]
    a, b, c, d = frame
    if min(a, b) < 0 or a + c > 70 or b + d > 70 or c > 63:
        return None
    margins = {"左": a, "右": 70 - a - c, "上": b, "下": 70 - b - d}
    if any(margins[r["边"]] < 1 for r in p["过界带"]):
        return None
    return normalized(dict(p, 框=frame), True), sorted(sides)


def prove(p, dest, exe, seconds):
    relaxed = padded(p)
    if relaxed is None:
        return None
    q, sides = relaxed
    dest.mkdir(exist_ok=True, parents=True)
    output(dest / "原题.json", normalized(p, True))
    output(dest / "补边题.json", q)
    with (dest / "求解.log").open("w") as log:
        try:
            done = subprocess.run(
                [
                    sys.executable,
                    "-B",
                    STAGED / "loop.py",
                    dest / "补边题.json",
                    dest / "基线",
                    "--study",
                    "--tier",
                    "2",
                    "--scan-pack",
                    exe,
                    "--workers",
                    "1",
                    "--seconds",
                    str(seconds),
                ],
                stdout=log,
                stderr=log,
                timeout=seconds + 12,
            )
        except subprocess.TimeoutExpired:
            done = None
    f = dest / "基线" / "给上层.json"
    status = "程序或外部时限"
    if done is not None and done.returncode == 0 and f.exists():
        reply = read(f)
        if reply["契约SHA256"] != key(q) or read(dest / "基线/problem.json") != q:
            raise ValueError("先摆后连证书输入不一致")
        status = reply["结论"]
    result = dict(
        原框=p["框"],
        补边框=q["框"],
        补边侧=sides,
        基线结论=status,
        可作原题硬割=status == "证出摆不出",
    )
    output(dest / "桥接依据.json", result)
    return result


def direct_reader(p, exe, shard, shards):
    from common import SIZES
    from scan import Scanner

    groups = list(roles(p))
    exports = {s: Counter() for s in SIDES}
    produced = {tag for _, _, _, outs, _ in groups for tag in outs}
    must = Counter()
    for r in p["过界带"]:
        tag = (r["货"], r["速"])
        if r["向"] == "出":
            exports[r["边"]][tag] += 1
        if r["向"] == "进" or tag not in produced:
            must[r["边"]] += 1
    lines = [[*p["框"][2:], len(groups), shard, shards], [must[s] for s in SIDES]]
    for _, n, ins, outs, f in groups:
        can = [int(not (Counter(outs) - exports[side])) for side in SIDES]
        lines.append([n, *SIZES[f["kind"]], len(ins), len(outs), *can])

    class Reader(Scanner):
        def __init__(self):
            self.origin = p["框"][:2]
            self.nodes = 0
            self.held = False
            self.proc = subprocess.Popen(
                [exe, str(os.getpid())],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                text=True,
            )
            self.proc.stdin.write(
                "".join(" ".join(map(str, row)) + "\n" for row in lines)
            )
            self.proc.stdin.flush()

    return Reader()


def scan_band(p, work, seconds, shard=None, shards=1, exe=None):
    """补的带只许运输：用原枚举器的必空格协议排除补带上的机身；在原框复查电与全部路线。"""
    sys.path.insert(0, str(STAGED))
    from geometry import Instance, shape
    from scan import Scanner
    from model import Block, cp

    p = normalized(p, True)
    orig = rect_cells(p["框"])
    output(work / "原题.json", p)
    exe = exe or binary(work, shard is not None)
    begin = time.monotonic()
    end = begin + seconds
    if shard is None:
        relaxed = padded(p)
        if relaxed is None:
            raise ValueError("必须是可补边的普通制造题")
        q, sides = relaxed
        added = rect_cells(q["框"]) - orig
        output(work / "补边题.json", q)
        inst = Instance(q, 2)
        for side in sides:
            for slot in range(q["框"][3 if side in "左右" else 2]):
                if edge(q["框"], side, slot) in added:
                    # Empty pin groups send a fixed clearance coordinate but add
                    # zero crossing lines to the upstream scanner protocol.
                    inst.pins[side, "枚举必空格", ("", 0), slot] = []
        scan = Scanner(inst, exe)
    else:
        if (
            set(p) - {"版本", "框", "规格", "过界带"}
            or p["框"][2] > 63
            or not any(p["规格"].values())
        ):
            raise ValueError("原框枚举支持宽不超过 63 的普通制造题")
        q = p
        sides = []
        added = set()
        scan = direct_reader(p, exe, shard, shards)
    model = None
    index = defaultdict(list)
    anchors = [(a, b) for a, b in orig if (a + 1, b + 1) in orig]
    total = power_miss = cp_no = unresolved = 0
    status = "到时限"
    from common import SIZES

    expected = Counter()
    for _, n, _, _, fields in roles(p):
        expected[tuple(sorted(SIZES[fields["kind"]]))] += n
    try:
        with (work / "逐组.jsonl").open("w", buffering=1) as log:
            while time.monotonic() < end:
                st, rects = scan.next(end)
                if st == "UNKNOWN":
                    break
                if st == "INFEASIBLE":
                    status = "证出摆不出" if unresolved == 0 else "有机位待证"
                    break
                total += 1
                assert Counter(tuple(sorted(r[2:])) for r in rects) == expected
                occupied = set().union(*(rect_cells(r) for r in rects))
                assert occupied <= orig and len(occupied) == sum(
                    r[2] * r[3] for r in rects
                )
                poles = [
                    (a, b)
                    for a, b in anchors
                    if not {(a, b), (a + 1, b), (a, b + 1), (a + 1, b + 1)} & occupied
                ]
                missing = [
                    r
                    for r in rects
                    if not any(
                        r[0] - 6 <= a <= r[0] + r[2] + 4
                        and r[1] - 6 <= b <= r[1] + r[3] + 4
                        for a, b in poles
                    )
                ]
                if missing:
                    power_miss += 1
                    result = "供电并集不足"
                else:
                    if model is None:
                        model = Block(p, False, True)
                        for var, body, _, _ in model.places:
                            if "spec" in body:
                                index[
                                    body["x"],
                                    body["y"],
                                    *shape(body["kind"], body["d"]),
                                ].append(var)
                    allowed = set(rects)
                    m = model.m.clone()
                    for r in allowed:
                        m.add(sum(index[r]) == 1)
                    m.add(
                        sum(
                            v for r, vs in index.items() if r not in allowed for v in vs
                        )
                        == 0
                    )
                    solver = cp.CpSolver()
                    solver.parameters.num_workers = 1
                    solver.parameters.max_time_in_seconds = max(
                        0.001, min(8, end - time.monotonic())
                    )
                    st = solver.solve(m)
                    result = solver.status_name(st)
                    if st == cp.INFEASIBLE:
                        cp_no += 1
                    else:
                        unresolved += 1
                print(
                    json.dumps(
                        dict(
                            机身=rects,
                            结果=result,
                            缺电=missing,
                            累计枚举节点=scan.nodes,
                        ),
                        ensure_ascii=False,
                        separators=(",", ":"),
                    ),
                    file=log,
                )
                if result in ("OPTIMAL", "FEASIBLE"):
                    status = "存在待验的直接顶线机位"
                    break
    finally:
        scan.close()
    answer = dict(
        结论=status,
        原框=p["框"],
        实际枚举框=q["框"] if shard is None else p["框"],
        分支=shard,
        分支数=shards,
        接口规则="异面同带",
        补边框=q["框"],
        补边列行=sides,
        补带禁机身格=len(added),
        逐格节点数=scan.nodes,
        机身集合=total,
        供电排除=power_miss,
        原direct模型排除=cp_no,
        未排除=unresolved,
        墙钟秒=round(time.monotonic() - begin, 3),
    )
    output(work / "直出复核.json", answer)
    return answer


def run_shard(args):
    p, work, seconds, shard, count, exe = args
    work.mkdir(parents=True)
    return scan_band(p, work, seconds, shard, count, exe)


def original_frame(p, work, seconds, shards):
    from concurrent.futures import ProcessPoolExecutor

    exe = binary(work, True)
    args = [(p, work / str(k), seconds, k, shards, exe) for k in range(shards)]
    with ProcessPoolExecutor(max_workers=shards) as pool:
        results = list(pool.map(run_shard, args))
    yes = all(r["结论"] == "证出摆不出" for r in results)
    ans = dict(
        结论="证出摆不出" if yes else "没结论",
        依据="全部首个矩形分支分别穷尽" if yes else "各分支状态见明细",
        原题=normalized(p, True),
        各分支=results,
        接口规则="异面同带",
        逐格节点数=sum(r["逐格节点数"] for r in results),
        机身集合=sum(r["机身集合"] for r in results),
    )
    output(work / "给上层.json", ans)
    return ans


def verify_direct_certificate(folder):
    """核对已穷尽的分枝、输入、逐组原框 CP 状态和跨枝唯一性。"""
    from common import SIZES

    cert = read(folder / "给上层.json")
    if (
        cert.get("结论") != "证出摆不出"
        or not {"原题", "各分支", "机身集合", "逐格节点数"} <= cert.keys()
    ):
        raise ValueError("只接受本入口的已穷尽原框顶线证书；普通基线答复须经补边转换")
    p = cert["原题"]
    if p != normalized(p, True):
        raise ValueError("只复用定边原框硬证")
    if passthrough_sides(p) and any(
        r.get("接口规则") != "异面同带" for r in cert["各分支"]
    ):
        raise ValueError("旧原框证书可能依赖接口独占，需按异面同带重证")
    branches = cert["各分支"]
    expected = Counter()
    shape_order = []
    for _, n, ins, outs, fields in roles(p):
        size = tuple(sorted(SIZES[fields["kind"]]))
        if size not in shape_order:
            shape_order.append(size)
        expected[size] += n
    seen = set()
    summary = Counter()
    frame = rect_cells(p["框"])
    x, y, w, h = p["框"]
    if not branches:
        raise ValueError("没有枚举分枝")
    for k, r in enumerate(branches):
        path = folder / str(k)
        if (
            r != read(path / "直出复核.json")
            or read(path / "原题.json") != p
            or r["结论"] != "证出摆不出"
            or r["实际枚举框"] != p["框"]
            or r["分支"] != k
            or r["分支数"] != len(branches)
            or r["未排除"] != 0
        ):
            raise ValueError("分枝证书或原框不相符")
        statuses = Counter()
        with (path / "逐组.jsonl").open() as f:
            for line in f:
                row = json.loads(line)
                rs = tuple(map(tuple, row["机身"]))
                if not rs or Counter(tuple(sorted(z[2:])) for z in rs) != expected:
                    raise ValueError("机身类型不符")
                occupied = set().union(*(rect_cells(z) for z in rs))
                if not occupied <= frame or len(occupied) != sum(
                    a * b for _, _, a, b in rs
                ):
                    raise ValueError("越框或重叠")
                i, j, a, b = rs[0]
                shape_id = shape_order.index(tuple(sorted((a, b))))
                if ((j - y) * w + i - x + 7 * shape_id + int(a > b)) % len(
                    branches
                ) != k:
                    raise ValueError("首矩形分枝不符")
                canonical = tuple(sorted(rs))
                if canonical in seen:
                    raise ValueError("重复矩形集")
                seen.add(canonical)
                if row["结果"] == "供电并集不足":
                    unused = frame - occupied
                    poles = [
                        (i, j) for i, j in unused if rect_cells((i, j, 2, 2)) <= unused
                    ]
                    if all(
                        any(
                            i - 6 <= px <= i + a + 4 and j - 6 <= py <= j + b + 4
                            for px, py in poles
                        )
                        for i, j, a, b in rs
                    ):
                        raise ValueError("供电否定无法复现")
                elif row["结果"] != "INFEASIBLE":
                    raise ValueError("尚有未排除的矩形集")
                statuses[row["结果"]] += 1
        if (
            sum(statuses.values()) != r["机身集合"]
            or statuses["INFEASIBLE"] != r["原direct模型排除"]
            or statuses["供电并集不足"] != r["供电排除"]
        ):
            raise ValueError("分枝机位账数不符")
        summary.update(statuses)
    if (
        len(seen) != cert["机身集合"]
        or sum(b["逐格节点数"] for b in branches) != cert["逐格节点数"]
    ):
        raise ValueError("总账数不符")
    digest = hashlib.sha256(
        json.dumps(sorted(seen), separators=(",", ":")).encode()
    ).hexdigest()
    return dict(
        原题=p,
        契约SHA256=key(p),
        机身集合SHA256=digest,
        机身集合=len(seen),
        逐格节点数=cert["逐格节点数"],
        逐组结论=summary,
        分枝数=len(branches),
    )


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("mode", choices=["补边", "禁机身补带", "原框顶线"])
    ap.add_argument("problem", type=Path)
    ap.add_argument("work", type=Path)
    ap.add_argument("--seconds", type=float, default=10)
    ap.add_argument("--shards", type=int, default=1)
    args = ap.parse_args()
    if args.shards < 1 or args.seconds <= 0:
        ap.error("时限和分支数须为正")
    work = external_work(args.work)
    work.mkdir(parents=True, exist_ok=True)
    if any(work.iterdir()):
        ap.error("需独立空目录")
    p = read(args.problem)
    r = (
        original_frame(p, work, args.seconds, args.shards)
        if args.mode == "原框顶线"
        else (
            scan_band(p, work, args.seconds)
            if args.mode == "禁机身补带"
            else prove(p, work, binary(work), args.seconds)
        )
    )
    print(json.dumps(r, ensure_ascii=False))
