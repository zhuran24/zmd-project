"""完整第一步：无名装箱的穷尽分支，外加独立的几何候选分支。"""

from time import monotonic
from geometry import cp, Master
from packing import Packing
from scan import Scanner
from proposal import propose
from feedback import add_projected


def timed_solve(model, end, workers, seed=1, packing=False):
    solver = cp.CpSolver()
    prm = solver.parameters
    prm.num_workers = workers
    prm.random_seed = seed
    prm.max_time_in_seconds = max(0.001, end - monotonic())
    if packing:
        prm.linearization_level = 0
    t = monotonic()
    status = solver.solve(model) if t < end else cp.UNKNOWN
    if status not in (cp.OPTIMAL, cp.FEASIBLE, cp.INFEASIBLE, cp.UNKNOWN):
        raise RuntimeError(solver.status_name(status) + model.validate())
    return solver, solver.status_name(status), round(monotonic() - t, 4)


class BuildTimeout(Exception):
    """总预算在重加历轮回话时用完。"""


class FirstStep:
    def __init__(
        self,
        inst,
        workers,
        binary,
        warm,
        probe,
        scan_binary=None,
        enhanced=False,
        flat=False,
    ):
        self.inst, self.workers, self.binary = inst, workers, binary
        self.warm, self.probe = warm, probe
        self.pack = self.current = self.rects = None
        self.cuts = []
        self.attempt = self.pack_misses = 0
        self.n = sum(n for n, *_ in inst.roles.values())
        self.impossible = False
        self.source = None
        self.scan_binary = scan_binary
        self.scanner = None
        self.flat = flat
        self.sites = None
        self.native_nodes = 0
        self.enhanced, self.initial = enhanced, None

    def apply(self, master, cut):
        if "front" in cut:
            if "pose" not in cut or tuple(cut["pose"]) in master.poses:
                ct = master.m.add(
                    sum(master.free[tuple(c)] for c in cut["front"]) >= cut["need"]
                )
                if "pose" in cut:
                    ct.only_enforce_if(master.poses[tuple(cut["pose"])])
        elif "signs" in cut:
            add_projected(master, cut)
        elif "cells" in cut:
            master.region(map(tuple, cut["cells"]))
        elif cut.get("global"):
            master.m.add_bool_or([])
        else:
            master.block(cut["poses"], cut["poles"])

    def learn(self, cuts):
        self.cuts.extend(cuts)
        for cut in cuts:
            if cut.get("global"):
                self.impossible = True
                if self.pack:
                    self.pack.m.add_bool_or([])
            if self.current:
                self.apply(self.current, cut)

    def model(self, **kwargs):
        cur = Master(self.inst, **kwargs)
        for cut in self.cuts:
            if monotonic() >= self.deadline:
                raise BuildTimeout
            self.apply(cur, cut)
        return cur

    def next(self, end, trace):
        self.deadline = end
        try:
            return self.search(end, trace)
        except BuildTimeout:
            trace("第一步建模到时限", "UNKNOWN", 0, 0)
            return "UNKNOWN", None

    def search(self, end, trace):
        if self.flat:
            if self.current is None:
                self.current = self.model()
            s, st, sec = timed_solve(self.current.m, end, self.workers)
            self.source = "全域姿势"
            trace(self.source, st, sec, len(self.current.m.proto.variables))
            return st, self.current.result(s) if st in ("FEASIBLE", "OPTIMAL") else None
        while monotonic() < end:
            self.attempt += 1
            seed = 17 + self.attempt * 101
            local = None
            if self.warm is not None:
                local = self.model(fixed=self.warm)
                self.warm = None
                source = "已知几何"
            elif self.binary and not self.impossible and self.attempt % 5 != 0:
                budget = min(max(0.01, end - monotonic()), self.probe)
                poses = propose(
                    self.inst,
                    self.binary,
                    seed,
                    budget,
                    self.enhanced,
                    self.initial if self.enhanced and self.attempt % 3 == 0 else None,
                )
                if self.enhanced:
                    # Validate the exact suggested pose; all poles, mouths and labels stay free.
                    rects = [self.inst.rect(p) for p in poses]
                    from geometry import rect_cells

                    occupied = {c for r in rects for c in rect_cells(r)}
                    if len(occupied) == sum(a * b for _, _, a, b in rects):
                        probe = self.model(domain=poses, skeleton=rects)
                        s, st, sec = timed_solve(
                            probe.m, min(end, monotonic() + 3), self.workers, seed, True
                        )
                        trace("候选原位", st, sec, len(probe.m.proto.variables))
                        if st in ("OPTIMAL", "FEASIBLE"):
                            self.source = "候选原位"
                            self.initial = probe.result(s)
                            return st, self.initial
                # Offer alternate turns and one-cell shifts around this geometry.
                # Fixing no individual terminal, pole, matching, or route here is essential.
                world = self.inst.cells
                domain = set()
                for key, x, y, d in poses:
                    for dx, dy in ((0, 0), (0, -1), (1, 0), (0, 1), (-1, 0)):
                        for rot in (range(4) if dx == dy == 0 else (d,)):
                            p = (key, x + dx, y + dy, rot)
                            a, b, w, h = self.inst.rect(p)
                            if (a, b) in world and (a + w - 1, b + h - 1) in world:
                                domain.add(p)
                local = self.model(domain=sorted(domain))
                if self.enhanced:
                    chosen = set(poses)
                    local.m.maximize(
                        2 * sum(v for p, v in local.poses.items() if p in chosen)
                        - sum(local.poles.values())
                    )
                source = "几何邻域"
            if local is None:
                if self.scan_binary:
                    if self.scanner is None:
                        self.scanner = Scanner(self.inst, self.scan_binary)
                    if self.impossible:
                        contradiction = cp.CpModel()
                        contradiction.add_bool_or([])
                        _, st, sec = timed_solve(contradiction, end, self.workers)
                        trace("全域回话", st, sec, 0)
                        return st, None
                    if self.current is None:
                        t = monotonic()
                        st, self.rects = self.scanner.next(end)
                        self.native_nodes = self.scanner.nodes
                        trace("全域逐格装箱", st, round(monotonic() - t, 4), 0)
                        if st in ("UNKNOWN", "INFEASIBLE"):
                            return st, None
                        if self.sites is None:
                            from collections import defaultdict

                            self.sites = defaultdict(list)
                            for pose in self.inst.poses:
                                self.sites[self.inst.rect(pose)].append(pose)
                        domain = [p for rec in self.rects for p in self.sites[rec]]
                        self.current = self.model(domain=domain, skeleton=self.rects)
                else:
                    if not self.pack:
                        self.pack = Packing(self.inst)
                        if self.impossible:
                            self.pack.m.add_bool_or([])
                    if self.impossible or self.current is None:
                        limit = (
                            min(
                                end,
                                monotonic()
                                + min(120, 5 * 2 ** min(self.pack_misses, 5)),
                            )
                            if self.binary
                            else end
                        )
                        s, st, sec = timed_solve(
                            self.pack.m, limit, self.workers, seed, True
                        )
                        trace("无名装箱", st, sec, len(self.pack.m.proto.variables))
                        if st == "INFEASIBLE":
                            return st, None
                        if st == "UNKNOWN":
                            self.pack_misses += 1
                            continue
                        self.pack_misses = 0
                        self.rects = self.pack.result(s)
                        self.current = self.model(
                            domain=self.pack.domain(self.rects), skeleton=self.rects
                        )
                source = "全域装箱的角色及桩"
                local = self.current
            limit = min(
                end,
                monotonic() + (min(45, 4 + self.n / 2) if source == "几何邻域" else 90),
            )
            s, st, sec = timed_solve(local.m, limit, self.workers, seed, True)
            trace(source, st, sec, len(local.m.proto.variables))
            if st in ("FEASIBLE", "OPTIMAL"):
                self.source = source
                self.initial = local.result(s)
                return st, self.initial
            if st == "INFEASIBLE" and local is self.current:
                if self.pack:
                    self.pack.eliminate(self.rects)
                self.current = self.rects = None
        return "UNKNOWN", None
