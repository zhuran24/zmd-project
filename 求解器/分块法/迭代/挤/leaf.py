"""原精确模型的局部调用、同构题缓存和正例平移。"""

import fcntl
import json
import math
import os
import sys
import time
import uuid
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from contracts import (
    SIDES,
    area_account,
    edge,
    key,
    normalized,
    output,
    read,
    rect_cells,
    step,
)
from model import Block, cp
from exact import decode
from hint import hint
from certify import certify
from fixture_retry import mixed_fixture
from seal import pole_fixture

RUN = Path.home() / "zmd-work/runs/分块迭代-挤"
FIELDS = ("边", "向", "货", "速", "格")


def fixed(q, s):
    return dict(q, 过界带=[{a: r[a] for a in FIELDS} for r in s["实际格位"]])


def lean(s):
    return {k: s[k] for k in ("施工清单", "实际格位", "线路")}


def translate(s, src, dst):
    """平移建筑、整条线路、开局和接口。格位沿本边计数。"""
    dx, dy = dst[0] - src[0], dst[1] - src[1]
    if not (dx or dy):
        return lean(s)
    pt = lambda c: [c[0] + dx, c[1] + dy]
    name = lambda n: f"块{dst[0]},{dst[1]}/" + n.split("/", 1)[-1]
    doc = s["施工清单"]
    pieces = [
        dict(r, 位置=pt(r["位置"]), **({"名": name(r["名"])} if "名" in r else {}))
        for r in doc["施工"]
    ]
    opening = [[a[0], name(a[1]), *a[2:]] for a in doc["开局"]]
    return dict(
        施工清单=dict(版本=1, 施工=pieces, 开局=opening),
        实际格位=[dict(r, 位置=pt(r["位置"]), 名=name(r["名"])) for r in s["实际格位"]],
        线路=[
            dict(r, 从=name(r["从"]), 到=name(r["到"]), 路径=[pt(c) for c in r["路径"]])
            for r in s["线路"]
        ],
    )


def record(path, row):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as f:
        f.write(json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n")


def poses(s):
    return [u["位置"] for u in s["施工清单"]["施工"] if u["种类"][0] == "供电桩"]


def cost(s):
    return sum(
        4 if u["种类"][0] == "供电桩" else int(u["种类"][0] in ("传送带", "桥接器"))
        for u in s["施工清单"]["施工"]
    )


def model_key(q, segments=(), donors=(), anchors=()):
    x, y, w, h = q["框"]
    shape = dict(
        normalized(q), 框=[w, h], 基地边=[x == 0, y == 0, x + w == 70, y + h == 70]
    )
    rel = lambda pts: sorted((a - x, b - y) for a, b in pts)
    return dict(
        题=shape,
        分段=sorted(segments),
        外电=rel(donors),
        本块固定桩=rel(anchors),
        接收可直顶=False,
    )


def remember_free_witness(root, identity, source_folder, result):
    """定格、定段或避开旧格组的正例，也给出同一不定格叶的可行见证。"""
    loose = dict(identity)
    loose["题"] = normalized(identity["题"], True)
    loose["分段"] = []
    loose.pop("已试格组", None)
    dest = root / "叶缓存" / key(loose)
    if dest == source_folder:
        return
    dest.mkdir(parents=True, exist_ok=True)
    # Promotion only locks a strictly less constrained key; the reverse
    # transfer never takes place. A constrained optimum gives just an upper bound.
    with (dest / "锁").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        idx = dest / "结论.json"
        prior = read(idx) if idx.exists() else None
        if prior and prior["状态"] == "证无解":
            raise AssertionError("较严合同的实物与放格否证冲突")
        if prior and (
            prior.get("最优") or prior.get("上界", float("inf")) <= result["上界"]
        ):
            return
        output(
            idx,
            dict(
                状态="摆出",
                CP="FEASIBLE",
                框=result["框"],
                记录=result["记录"],
                上界=result["上界"],
                从较严正例放宽=source_folder.name,
            ),
        )


def run(
    root,
    log,
    k,
    q,
    seconds,
    *,
    minimize=False,
    incumbent=None,
    segments=(),
    donors=(),
    anchors=(),
    seed=17,
    territory=None,
    forbidden=(),
):
    # A timeout is saved as an attempt but never becomes a cache refusal.
    q = normalized(q)
    identity = model_key(q, segments, donors, anchors)
    if forbidden:
        identity["已试格组"] = sorted(sorted(v) for v in forbidden)
    if territory:
        identity["分区"] = territory
    folder = root / "叶缓存" / key(identity)
    folder.mkdir(parents=True, exist_ok=True)

    def finish(r, hit):
        if r["状态"] == "摆出":
            remember_free_witness(root, identity, folder, r)
        record(
            log,
            dict(
                叶=k,
                题号=folder.name,
                框=q["框"],
                阶段="压占格" if minimize else "求可行",
                结果=r["状态"],
                复用=hit,
                依据较严正例=bool(r.get("从较严正例放宽")),
                记录=r.get("记录"),
                下界=r.get("下界"),
                上界=r.get("上界"),
            ),
        )
        sol = (
            translate(read(root / r["记录"] / "见证.json"), r["框"], q["框"])
            if r["状态"] == "摆出"
            else None
        )
        return r, sol

    with (folder / "锁").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        idx = folder / "结论.json"
        prev = read(idx) if idx.exists() else None
        if prev and (prev["状态"] == "证无解" or not minimize or prev.get("最优")):
            return finish(prev, True)
        d = folder / uuid.uuid4().hex[:12]
        d.mkdir()
        output(d / "题目.json", q)
        output(d / "条件.json", identity)
        start = time.monotonic()
        model_p = dict(q, 现有桩=list(donors)) if donors else q
        b = Block(model_p, False, True, False, minimize)
        if territory:
            from territory import restrict

            restrict(b, territory)
        for group in forbidden:
            blocked = {tuple(v) for v in group}
            active = []
            for ids, c, direction, io, tag, z in b.pins:
                row = q["过界带"][ids[0]]
                axis = int(direction % 2 == 1)
                if (
                    SIDES[direction],
                    io,
                    row["货"],
                    row["速"],
                    c[axis] - q["框"][axis],
                ) in blocked:
                    active.append(z)
            b.m.add(sum(active) < len(blocked))
        for c in anchors:
            if tuple(c) in b.poles:
                b.m.add(b.poles[tuple(c)] == 1)
            else:
                b.m.add_bool_or([])
        for side, io, item, lo, hi, n in segments:
            v = [
                z
                for ids, c, direction, i, tag, z in b.pins
                if SIDES[direction] == side
                and i == io
                and q["过界带"][ids[0]]["货"] == item
                and lo <= c[int(side in "左右")] - q["框"][int(side in "左右")] <= hi
            ]
            b.m.add(sum(v) == n)
        if incumbent:
            # Match witness pin order to the normalized model, including identical lanes.
            remaining = incumbent["实际格位"][:]
            pins = []
            for p in q["过界带"]:
                i = next(
                    (
                        i
                        for i, r in enumerate(remaining)
                        if all(r.get(a) == v for a, v in p.items())
                    ),
                    None,
                )
                if i is None:
                    break
                pins.append(remaining.pop(i))
            if len(pins) == len(q["过界带"]):
                hint(b, dict(incumbent, 实际格位=pins, 新立桩=poses(incumbent)))
                if minimize:
                    b.m.add(
                        sum(b.track.values()) + 4 * sum(b.poles.values())
                        <= cost(incumbent)
                    )
        use_flow = (
            minimize and os.environ.get("SQUEEZE_FLOW") == "1"
        ) or os.environ.get("SQUEEZE_FLOW_FEAS") == "1"
        if use_flow:
            from strength import strengthen

            strengthen(b)
        solver = cp.CpSolver()
        if os.environ.get("SQUEEZE_LP") == "1":
            solver.parameters.linearization_level = 2
        solver.parameters.num_workers = int(os.environ.get("SQUEEZE_WORKERS", "1"))
        if not 1 <= solver.parameters.num_workers <= 12:
            raise ValueError("单次求解的工作线程须在 1 至 12 之间")
        solver.parameters.max_time_in_seconds = seconds
        solver.parameters.random_seed = seed
        st = solver.solve(b.m)
        r = dict(
            状态="没结论",
            CP=solver.status_name(st),
            框=q["框"],
            记录=str(d.relative_to(root)),
            时限=seconds,
            逐货补强=use_flow,
            种子=seed,
            工作线程=solver.parameters.num_workers,
            求解秒=round(solver.wall_time, 3),
        )
        if minimize and st in (cp.UNKNOWN, cp.FEASIBLE, cp.OPTIMAL):
            r["下界"] = max(b.cost_floor, math.ceil(solver.best_objective_bound))
        if st == cp.INFEASIBLE:
            if minimize and incumbent:
                raise AssertionError("可行上界被证否")
            r["状态"] = "证无解"
        elif st in (cp.FEASIBLE, cp.OPTIMAL):
            bodies, nets, _ = decode(b, solver)
            output(d / "候选.json", dict(bodies=bodies, nets=nets))
            direct = {
                bodies[dst]["pin"]
                for src, dst, it, rate, path in nets
                if len(path) == 2
            }

            def fixture(p, pins, seed):
                if donors:
                    pole_rows = [
                        dict(x=x, y=y, name=f"外桩{i}")
                        for i, (x, y) in enumerate(donors)
                    ]
                    return pole_fixture(pole_rows, direct)(p, pins, seed)
                caps, tails = mixed_fixture(p, pins, direct)
                return caps, tails

            try:
                s = certify(
                    q,
                    False,
                    bodies,
                    nets,
                    d,
                    60,
                    17,
                    make_fixture=fixture,
                    allow_fixture_corners=True,
                )
            except Exception as exc:
                r["验图异常"] = repr(exc)
            else:
                if minimize:
                    assert r["下界"] <= cost(s)
                    r["最优"] = cost(s) == r["下界"]
                output(d / "见证.json", lean(s))
                r.update(状态="摆出", 上界=cost(s))
        r["总秒"] = round(time.monotonic() - start, 3)
        output(d / "结果.json", r)
        if r["状态"] in ("证无解", "摆出") and (
            not prev or r.get("上界", 0) <= prev.get("上界", float("inf"))
        ):
            output(idx, r)
        return finish(r, False)
