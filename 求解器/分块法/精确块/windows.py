"""从已验收整线出题，按原机名还原配方与开局，整图验收。"""

import argparse
import os
import subprocess
import sys
from collections import Counter, defaultdict
from itertools import groupby
from math import prod
from pathlib import Path

from config import HERE, external_work, output, read, SPECS
from cutter import Factory
from common import SIDES, SIM, direction, rect_cells, slot_at, step
from irregular import validate

REFERENCE = HERE.parent / "参照图"
RUN = Path.home() / "zmd-work/runs/精确块-不规则窗口"
TRANSPORT = {"传送带", "桥接器"}


class WindowSource:
    def __init__(self, line):
        self.f = f = Factory(REFERENCE / line / "清单.json")
        self.line = line
        self.specs = {}
        for u in f.units:
            if u["种类"] in {r["机型"] for r in SPECS.values()}:
                try:
                    self.specs[u["名"]] = f.spec(u)
                except ValueError:
                    continue
        self.owners = defaultdict(set)
        self.adj = defaultdict(set)
        for j, (a, b, _, path) in enumerate(f.routes):
            for c in path[1:-1]:
                self.owners[c].add(j)
            if a in self.specs and b in self.specs:
                self.adj[a].add(b)
                self.adj[b].add(a)
        self.at = {c: u for u in f.units for c in rect_cells(u["矩形"])}
        self.poles = [u["矩形"][:2] for u in f.units if u["种类"] == "供电桩"]

    def frame(self, group):
        rects = [self.f.named[n]["矩形"] for n in group]
        x, y = (max(0, min(r[i] for r in rects) - 1) for i in (0, 1))
        right, bottom = (
            min(70, max(r[i] + r[i + 2] for r in rects) + 1) for i in (0, 1)
        )
        return [x, y, right - x, bottom - y]

    def cut(self, group, shared=False):
        f = self.f
        names = set(group)
        body = set.union(*(rect_cells(f.named[n]["矩形"]) for n in names))
        rect = self.frame(group)
        frame = rect_cells(rect)
        involved = {j for n in names for j in f.inputs[n] + f.outputs[n]}
        eligible = {
            c for c in frame if self.owners.get(c) and self.owners[c] <= involved
        }
        allowed = eligible | body
        internal_region = frame if shared else eligible
        tracks = set()
        nets = []
        boundaries = []
        mouths = set()
        frame_mouths = set()
        for j in sorted(involved):
            a, b, item, path = f.routes[j]
            internal = a in names and b in names
            if internal and not set(path[1:-1]) <= internal_region:
                raise ValueError("组内线在窗口外或与组外共桥")
            for inside, seq in groupby(enumerate(path), lambda t: t[1] in allowed):
                seg = list(seq)
                if not inside:
                    continue
                lo, hi = seg[0][0], seg[-1][0]
                if not (
                    (lo == 0 and a in names)
                    or (hi == len(path) - 1 and b in names)
                    or (shared and internal)
                ):
                    continue
                q = f.rate(j)
                for idx, near, io in ((lo, lo - 1, "进"), (hi, hi + 1, "出")):
                    if not 0 <= near < len(path):
                        continue
                    c = path[idx]
                    face = c, path[near]
                    if face in mouths or (io == "进" and c in body):
                        raise ValueError("原摆法重复使用同一接口或直接进机")
                    mouths.add(face)
                    side = SIDES[direction(c, path[near])]
                    r = dict(向=io, 边=side, 货=item, 速=q)
                    if path[near] not in frame:
                        if c in frame_mouths:
                            raise ValueError("两个普通框边口共格")
                        frame_mouths.add(c)
                        r["格"] = slot_at(rect, side, c)
                    else:
                        r["位置"] = list(c)
                    boundaries.append((c, r))
                piece = path[max(0, lo - 1) : hi + 2]
                tracks.update(piece[1:-1])
                nets.append(dict(货=item, 速=q, 路径=piece))
        blocked = (frame & self.at.keys()) - tracks - body
        grid = frame - blocked
        bridges = {c for c in tracks if self.at[c]["种类"] == "桥接器"}
        for c in bridges:
            if any(
                step(c, d) not in grid and all(0 <= v < 70 for v in step(c, d))
                for d in range(4)
            ):
                raise ValueError("原桥在接口露多口")
            if sum(c in r["路径"][1:-1] for r in nets) != 2:
                raise ValueError("原桥只用一轴")
        pins = sorted(boundaries, key=lambda t: "位置" in t[1])
        p = dict(
            版本=1,
            框=rect,
            规格=Counter(self.specs[n] for n in group),
            过界带=[r for c, r in pins if "格" in r],
            内部口=[r for c, r in pins if "位置" in r],
            禁用格=sorted(blocked),
            现有桩=self.poles,
            允许新桩=False,
        )
        validate(p)
        pieces = [
            dict(
                位置=f.named[n]["矩形"][:2],
                名=self.specs[n],
                种类=["制造", f.named[n]["种类"], f.named[n]["朝向"]],
            )
            for n in group
        ]
        pieces.extend(dict(位置=c, 种类=["桥接器"]) for c in sorted(bridges))
        witness = dict(
            施工清单=dict(施工=pieces),
            线路=nets,
            实际格位=[dict(位置=c) for c, r in pins],
            新立桩=[],
        )
        meta = dict(
            图=self.line,
            机器=group,
            规格={n: self.specs[n] for n in group},
            原带=sorted(tracks),
            顶线=any(c in body for c, r in pins),
            可用=len(grid),
        )
        return p, witness, meta

    def sample(self, work):
        frontier = {(n,) for n in self.specs}
        choices = []
        large = []
        packing = []
        for size in range(2, 9):
            frontier = {
                tuple(sorted((*g, n)))
                for g in frontier
                for k in g
                for n in self.adj[k]
                if n not in g
            }
            frontier = {g for g in frontier if prod(self.frame(g)[2:]) <= 300}
            if size not in (4, 5, 8):
                continue
            for g in sorted(frontier):
                if size == 4 and any(self.specs[n] == "电池封装" for n in g):
                    try:
                        packing.append(self.cut(g, shared=True))
                    except ValueError:
                        pass
                try:
                    p, w, m = self.cut(g)
                except ValueError:
                    continue
                (large if size == 8 else choices).append((p, w, m))
        used, kinds = set(), set()

        def score(row):
            problem, _, meta = row
            return (
                len(set(problem["规格"]) - kinds),
                -len(set(meta["机器"]) & used),
                -prod(problem["框"][2:]),
                len(meta["原带"]),
            )

        def spare(row):
            meta = row[2]
            return meta["可用"] - sum(
                prod(self.f.named[n]["矩形"][2:]) for n in meta["机器"]
            )

        if len(choices) < 8 or not large:
            raise ValueError("可用样本不足")
        selected = []
        for _ in range(8):
            best = max(choices, key=score)
            choices.remove(best)
            selected.append(best)
            used.update(best[2]["机器"])
            kinds.update(best[0]["规格"])
        selected.append(min(large, key=spare))
        if packing:
            selected.append(max(packing, key=score))
        for i, (problem, witness, meta) in enumerate(selected, 1):
            dest = work / f"{self.line}{i:02}"
            for name, data in (
                ("problem", problem),
                ("original", witness),
                ("cut", meta),
            ):
                output(dest / (name + ".json"), data)


def restore(case, solution):
    if read(solution / "exact.json")["状态"] != "摆出":
        raise ValueError("放回需使用本题可行结果")
    meta = read(case / "cut.json")
    doc = read(REFERENCE / meta["图"] / "清单.json")
    old = set(map(tuple, meta["原带"]))
    available = defaultdict(list)
    for u in doc["施工"]:
        if u.get("名") in meta["规格"]:
            available[meta["规格"][u["名"]]].append(u["名"])
    doc["施工"] = [
        u
        for u in doc["施工"]
        if u.get("名") not in meta["规格"]
        and not (tuple(u["位置"]) in old and u["种类"][0] in TRANSPORT)
    ]
    data = read(solution / "candidate.json")
    for u in data["bodies"]:
        if "spec" in u:
            doc["施工"].append(
                dict(
                    位置=[u["x"], u["y"]],
                    名=available[u["spec"]].pop(),
                    种类=["制造", u["kind"], SIDES[u["d"]]],
                )
            )
        elif u["kind"] == "供电桩":
            doc["施工"].append(dict(位置=[u["x"], u["y"]], 种类=["供电桩"]))
    tracks = defaultdict(list)
    for *_, path in data["nets"]:
        for a, c, b in zip(path, path[1:], path[2:]):
            tracks[tuple(c)].append((direction(c, a), direction(c, b)))
    for c, lanes in tracks.items():
        kind = (
            ["传送带", *(SIDES[d] for d in lanes[0])]
            if len(lanes) == 1
            else ["桥接器", "上"]
        )
        doc["施工"].append(dict(位置=c, 种类=kind))
    output(solution / "整图.json", doc)


def check_contacts(case, solution):
    """核对切口与组内接边，包括桥的实际连通方向。"""
    drawing = read(solution / "零步.json")
    p = read(case / "problem.json")
    grid = rect_cells(p["框"]) - set(map(tuple, p["禁用格"]))
    original = read(REFERENCE / read(case / "cut.json")["图"] / "清单.json")
    restored = read(solution / "整图.json")

    def frozen(doc):
        return [u for u in doc["施工"] if tuple(u["位置"]) not in grid]

    if frozen(original) != frozen(restored) or original["开局"] != restored["开局"]:
        raise ValueError("冻结摆件或原开局指令被改动")
    data = read(solution / "candidate.json")
    edges = {
        (tuple(a), tuple(b))
        for *_, path in data["nets"]
        for a, b in zip(path, path[1:])
    }
    contacts = {}
    for u in drawing["摆件"]:
        if u["有电"] is False:
            raise ValueError(f"无电 {u['名']}")
        for port in u["端口"]:
            c = tuple(port["格"])
            n = step(c, SIDES.index(port["边"]))
            out = port["出"]
            if (
                c in grid
                and n not in grid
                and u["种类"] in TRANSPORT
                and (
                    all(0 <= v < 70 for v in n)
                    and ((c, n) if out else (n, c)) not in edges
                )
            ):
                raise ValueError(f"额外暴露的运输端口 {c} {n}")
            if port["接通"]:
                contacts[c, n, out] = (port["单位号"], u["种类"])
    active = set()
    for a, b in edges:
        active.add(contacts[a, b, True][0])
        active.add(contacts[b, a, False][0])
    for (a, b, out), (unit, kind) in contacts.items():
        if out and (a in grid or b in grid) and (a, b) not in edges:
            if kind != "桥接器" or unit in active:
                raise ValueError(f"组内或接口处多接了实际线路 {a} {b}")


def accept(case, solution):
    line = read(case / "cut.json")["图"]
    with (solution / "零步.json").open("w") as out:
        subprocess.run(
            [SIM, solution / "整图.json", "--走", "0"], check=True, stdout=out
        )
    check_contacts(case, solution)
    driver = Path(
        os.environ.get(
            "IP_CHECK", HERE.parents[2] / "工具/公共驱动/target/release/ip-check"
        )
    )
    args = (
        ["蓝铁矿,源矿", "高容谷地电池", "3", "5"]
        if line == "电池线"
        else ["蓝铁矿", "精选荞愈胶囊", "11", "20"]
    )
    subprocess.run(
        [driver, solution / "整图.json", solution / "验收.json", *args], check=True
    )
    check_report(read(solution / "验收.json"))


def check_original(case):
    original = read(case / "original.json")
    pinned = read(case / "pin" / "candidate.json")
    machines = {
        (tuple(u["位置"]), u["种类"][2], u["名"])
        for u in original["施工清单"]["施工"]
        if u["种类"][0] == "制造"
    }
    decoded = {
        ((u["x"], u["y"]), SIDES[u["d"]], u["spec"])
        for u in pinned["bodies"]
        if "spec" in u
    }

    def route(item, rate, path):
        return item, rate, tuple(map(tuple, path))

    routes = Counter(route(r["货"], r["速"], r["路径"]) for r in original["线路"])
    actual = Counter(route(item, q, path) for _, _, item, q, path in pinned["nets"])
    if (
        decoded != machines
        or routes != actual
        or any(u["kind"] == "供电桩" for u in pinned["bodies"])
    ):
        raise ValueError("钉位解码与原摆法的机器或逐线清单不符")


def measure(case):
    meta = read(case / "cut.json")
    flags = ["--direct"] if meta["顶线"] else []
    for phase, option in (("pin", "--pin"), ("opt", "--hint")):
        with (case / (phase + ".log")).open("w") as log:
            subprocess.run(
                [
                    HERE / "求解",
                    case / "problem.json",
                    case / phase,
                    "--minimize",
                    "--seconds",
                    "300",
                    *flags,
                    option,
                    case / "original.json",
                ],
                check=True,
                stdout=log,
                stderr=subprocess.STDOUT,
            )
        result = read(case / phase / "exact.json")
        if phase == "pin":
            if result["状态"] != "摆出" or result["附加占格上界"] != len(meta["原带"]):
                raise ValueError("阳性自检不符")
            check_original(case)
        elif result["状态"] == "摆出":
            restore(case, case / phase)
            with (case / "验收.log").open("w") as log:
                subprocess.run(
                    [sys.executable, "-B", __file__, "验收", case],
                    check=True,
                    stdout=log,
                    stderr=subprocess.STDOUT,
                )
        elif result["状态"] == "证无解":
            raise ValueError("与阳性自检冲突")
        else:
            restore(case, case / "pin")
            accept(case, case / "pin")


def check_report(result):
    jams = result.get("堵满后放开", [])
    rebuilds = result.get("离线重建", [])
    if not (
        result.get("组装", "").startswith("通过")
        and result.get("缺电单位") == []
        and result.get("开局后零干预", {}).get("达标")
        and len(jams) == 4
        and all(r["放开后"].get("达标") for r in jams)
        and len(rebuilds) == 6
        and all(r["结果"].get("达标") for r in rebuilds)
    ):
        raise ValueError("整图未通过，详见验收.json")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("action", choices=["出题", "测量", "放回", "验收"])
    ap.add_argument("work", type=Path, nargs="?", default=RUN)
    ap.add_argument("--solution", default="opt")
    a = ap.parse_args()
    work = external_work(a.work)
    if a.action == "出题":
        for line in ("电池线", "胶囊线"):
            WindowSource(line).sample(work)
    elif a.action == "测量":
        measure(work)
    else:
        (restore if a.action == "放回" else accept)(
            work, external_work(work / a.solution)
        )
