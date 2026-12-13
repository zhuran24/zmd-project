"""自由叶、无桩占地的严格放宽、真实外桩验收与拼图。"""

from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic
import os
from subprocess import TimeoutExpired
from exterior import cap_faces
from common_u import (
    Block,
    OK,
    SIDES,
    SIZES,
    RUN,
    cp,
    solve,
    digest,
    fixed_key,
    labels,
    sections,
    accepted_segments,
    edge,
    step,
    decode,
    certify,
    bounded,
    mixed_fixture,
    pole_fixture,
    output,
    read,
    rect_cells,
    assemble,
    FixtureFailure,
    InvalidCandidate,
)

FAILED = (
    FixtureFailure,
    InvalidCandidate,
    assemble.Rejected,
    TimeoutExpired,
    StopIteration,
    AssertionError,
)


class FreePower(Block):
    """仅在列举机器朝向时赠送电力；虚拟桩不占格、不遮挡边口。"""

    def machines(self):
        original = self.existing
        self.existing = self.grid
        try:
            super().machines()
        finally:
            self.existing = original


class PosedPower(Block):
    """只枚举已给机位上的角色，桩、带桥、端口和半圈拆口仍由精解选择。"""

    def __init__(self, p, units):
        self.poses = [(u["spec"],u["x"],u["y"],u["d"]) for u in units if "spec" in u]
        super().__init__(p, False, direct=True)

    def machines(self):
        from model import roles
        frame = set(self.grid)
        for role, count, ins, outs, fields in roles(self.p):
            choices = []
            for spec,x,y,d in self.poses:
                if spec != fields["spec"]:
                    continue
                a,b = SIZES[fields["kind"]]
                if d % 2:
                    a,b = b,a
                rect = (x,y,a,b)
                occupied = rect_cells(rect)
                if occupied & self.fixed or not occupied <= frame:
                    continue
                active = self.m.new_bool_var("")
                choices.append(active)
                unit = dict(fields,name=f"{role}@{x},{y}",x=x,y=y,d=d)
                for c in occupied:
                    self.cover[c].append(active)
                if not any(power_range(unit,p) for p in self.existing):
                    self.m.add_bool_or([z for p,z in self.poles.items()
                                        if power_range(unit,p)]).only_enforce_if(active)
                def ports(side):
                    return [(edge(rect,SIDES[side],t),side) for t in range(b if side%2 else a)]
                src = self.register(ports(d),True,outs,active,self.direct)
                dst = self.register(ports((d+2)%4),False,ins,active)
                self.places.append((active,unit,src,dst))
            self.m.add(sum(choices) == count)


def exact(
    q, seg, mode, end, seed, donated=(), required=(), preferred=None, initial=None
):
    start = monotonic()
    p = dict(q)
    if mode == "free":
        b = FreePower(dict(p, 允许新桩=False), False, direct=True)
    elif mode == "outside":
        b = Block(p, False, direct=True, outside=True)
        if not b.outside:
            raise ValueError("外桩诊断必须由干净的矩形合同重建")
    else:
        if donated:
            p["现有桩"] = [list(v) for v in donated]
        b = (PosedPower(p,initial[0]) if mode == "power_poses" and not p.get("成品箱")
             else Block(p, False, direct=True))
    for c in required:
        z = b.poles.get(tuple(c))
        if z is None:
            b.m.add_bool_or([])
        else:
            b.m.add(z == 1)
    by = {}
    for _, c, d, io, tag, z in b.pins:
        by.setdefault((SIDES[d], io, tag), []).append((c[d % 2] - q["框"][d % 2], z))
    for r in seg:
        vs = by.get((r["side"], r["io"], b.tags[r["item"], r["rate"]]), [])
        slots = set(r["slots"])
        b.m.add(sum(z for t, z in vs if t in slots) == r["n"])
    if mode == "fixed_poses" or (mode == "power_poses" and p.get("成品箱")):
        from fast_positive import candidate
        units, _ = initial if mode == "power_poses" else candidate(q, initial)
        poses = {(u["spec"], u["x"], u["y"], u["d"]): []
                 for u in units if "spec" in u}
        for z, u, _, _ in b.places:
            if "spec" in u:
                key = (u["spec"], u["x"], u["y"], u["d"])
                if key in poses:
                    poses[key].append(z)
                else:
                    b.m.add(z == 0)
        for equivalent in poses.values():
            b.m.add(sum(equivalent) == 1)
    if mode == "fixed_poses":
        wanted = {tuple(u["位置"]) for u in initial["施工清单"]["施工"] if u["种类"] == ["供电桩"]}
        if wanted - b.poles.keys():
            b.m.add_bool_or([])
        for c,z in b.poles.items():
            b.m.add(z == int(c in wanted))
    if initial and mode != "power_poses":
        from hint import hint

        # A heuristic splitter may carry an intermediate rate outside the CP
        # label domain. Its other routes and machine poses are still valid hints.
        routes = [r for r in initial["线路"] if (r["货"], r["速"]) in b.tags]
        poles = [u["位置"] for u in initial["施工清单"]["施工"] if u["种类"] == ["供电桩"]]
        hint(b, dict(initial, 线路=routes, 新立桩=poles))
    elif preferred:
        # A neighbour's occupied slots guide the free enquiry without restricting
        # its proof domain. Unmentioned slots and segments remain unhinted.
        wished = {
            (r["side"], r["io"], r["item"], r["rate"], r["slots"][0])
            for r in preferred
            if r["n"] == len(r["slots"]) == 1
        }
        for (side, io, label), options in by.items():
            for t, z in options:
                if any(
                    (side, io, t) == (s, d, u) and b.tags[item, rate] == label
                    for s, d, item, rate, u in wished
                ):
                    b.m.add_hint(z, 1)
    workers = min(3, len(os.sched_getaffinity(0)))
    cp_start = monotonic()
    solver, st = solve(b.m, end, seed, workers, first=True)
    rec = dict(
        mode=mode,
        status=st,
        workers=workers,
        budget=max(0, end - start),
        build=cp_start - start,
        seconds=monotonic() - start,
    )
    return (decode(b, solver)[:2] if st in OK else None), rec


def power_range(unit, pole):
    a, b = SIZES[unit["kind"]]
    if unit["d"] % 2:
        a, b = b, a
    x, y = unit["x"], unit["y"]
    return x - 6 <= pole[0] <= x + a + 4 and y - 6 <= pole[1] <= y + b + 4


def certify_leaf(q, seg, candidate, donated, dest):
    bodies, nets = candidate
    # Add only real, relevant neighbouring poles to the disposable fixture.
    # The physical assembly contains each pole once, in its owner.
    machines = [u for u in bodies if "spec" in u or "box" in u]
    inside = [(u["x"], u["y"]) for u in bodies if u["kind"] == "供电桩" and u.get("active", True)]
    missing = [u for u in machines if not any(power_range(u, p) for p in inside)]
    used = []
    while missing:
        best = max(
            donated, key=lambda p: sum(power_range(u, p) for u in missing), default=None
        )
        if best is None or not any(power_range(u, best) for u in missing):
            raise InvalidCandidate("实物机器找不到本桩或邻桩")
        used.append(best)
        missing = [u for u in missing if not power_range(u, best)]
    direct = {
        bodies[b]["pin"]
        for _, b, _, _, path in nets
        if len(path) == 2 and "pin" in bodies[b]
    }

    def fixture(p, pins, seed):
        try:
            return cap_faces(p, pins, direct, used)
        except FixtureFailure:
            if used:
                return pole_fixture([dict(name=f"邻桩{x},{y}", x=x, y=y) for x,y in used],
                                    direct)(p,pins,seed)
            return mixed_fixture(p,pins,direct)

    with TemporaryDirectory(dir=os.environ["TMPDIR"]) as temp:
        tmp = Path(temp)
        def verify(builder):
            return certify(q, False, bodies, nets, tmp, 2, 317,
                           make_fixture=bounded(builder,1.5), allow_fixture_corners=True)
        try:
            seen = verify(fixture)
        except (FixtureFailure, InvalidCandidate):
            if not used:
                raise
            # Preserve the internal candidate, including real donor coordinates.
            # Only the disposable paths to the exterior boxes may change.
            from fixture_stems import seal_around_poles
            seen = verify(lambda p,pins,seed: seal_around_poles(p,pins,direct,used))
        if not accepted_segments(q, seg, seen):
            raise InvalidCandidate("验后实际格位违反分段配额")
        dest.mkdir(parents=True, exist_ok=True)
        (tmp / "sealed.json").replace(dest / "sealed.json")
        seen["现有桩"] = [list(p) for p in used]
        output(dest / "见证.json", seen)
        output(dest / "合同.json", dict(q=q, segments=seg))
        return seen


def cycles(qs, solutions):
    from common_u import transport_cycles

    return transport_cycles(dict(叶=dict(enumerate(qs))), dict(enumerate(solutions)))


def assemble_real(parent, qs, seen, dest, donors=()):
    from common_u import pole_coords
    internal = {p for s in seen for p in pole_coords(s)}
    needed = {tuple(p) for s in seen for p in s.get("现有桩", [])} - internal
    if not needed <= set(map(tuple, donors)):
        raise assemble.Rejected("缺少原子叶实际借用的邻桩")
    def cap(p, pins, direct):
        return cap_faces(p, pins, direct, sorted(needed))
    if cycles(qs, seen):
        raise assemble.Rejected("跨块纯运输死圈")
    with TemporaryDirectory(dir=os.environ["TMPDIR"]) as temp:
        tmp = Path(temp)
        from unittest.mock import patch
        donors_for_fixture = [dict(name=f"邻桩{x},{y}",x=x,y=y) for x,y in sorted(needed)]
        def external_fixture(poles,direct):
            return pole_fixture(poles+donors_for_fixture,direct)
        with patch.object(assemble, "mixed_fixture", cap), patch.object(assemble, "pole_fixture", external_fixture):
            result = bounded(assemble.join, 4)(parent, qs, seen, tmp)
        dest.mkdir(parents=True, exist_ok=True)
        for f in tmp.iterdir():
            f.replace(dest / f.name)
        result["现有桩"] = list(map(list,sorted(needed)))
        output(dest / "合同.json", parent)
        output(dest / "见证.json", result)
        return result
