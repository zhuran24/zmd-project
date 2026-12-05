"""从精确重摆的首图接入现有「挤」，逐个不同的一行/列提案核账。"""

import argparse
import json
from functools import lru_cache
from settings import ROOT, output, read
from leaf import key, model_key, record
from model import cp
from contracts import SPECS, SIZES
from fit import Fit
import squeeze
from squeeze import Experiment
from unittest.mock import patch
from warm import with_old
from plans import cuts, segments
from verify import first
from policy import resource_class


@lru_cache(None)
def body_check(w, h, sizes, fixtures):
    """无布线、无桩的任意向机身装箱放宽。只采信完整 INFEASIBLE。"""
    m = cp.CpModel()
    xs, ys = [], []
    for a, b in sizes:
        rot = m.new_bool_var("") if a != b else 0
        aw, ah = a + (b - a) * rot, b + (a - b) * rot
        x, y = m.new_int_var(0, w, ""), m.new_int_var(0, h, "")
        m.add(x + aw <= w)
        m.add(y + ah <= h)
        xs.append(
            m.new_interval_var(x, aw, x + aw if a == b else m.new_int_var(0, w, ""), "")
        )
        ys.append(
            m.new_interval_var(y, ah, y + ah if a == b else m.new_int_var(0, h, ""), "")
        )
    for x, y, a, b in fixtures:
        xs.append(m.new_fixed_size_interval_var(x, a, ""))
        ys.append(m.new_fixed_size_interval_var(y, b, ""))
    m.add_no_overlap_2d(xs, ys)
    s = cp.CpSolver()
    s.parameters.num_workers = 1
    s.parameters.max_time_in_seconds = 0.25
    return s.status_name(s.solve(m))


def obstruction(p):
    for k, q in p["叶"].items():
        w, h = q["框"][2:]
        shape = tuple(
            sorted(
                SIZES[SPECS[sp]["机型"]]
                for sp, n in q["规格"].items()
                for _ in range(n)
            )
        )
        walls = tuple((0, wall["起"], 1, 3) for wall in q.get("墙口", []))
        if body_check(w, h, shape, walls) == "INFEASIBLE":
            return dict(
                结果="机身证无解", 挡叶=k, 裸机身=shape, 叶宽高=[w, h], 墙口=walls
            )
        idx = ROOT / "叶缓存" / key(model_key(q)) / "结论.json"
        if idx.exists():
            r = read(idx)
            if r["状态"] == "证无解":
                return dict(结果="定边证无解", 挡叶=k, 证据=r["记录"])
        band = segments(p, k)
        if band:
            idx = ROOT / "叶缓存" / key(model_key(q, band)) / "结论.json"
            if idx.exists():
                r = read(idx)
                if r["状态"] == "证无解":
                    return dict(结果="定段证无解", 挡叶=k, 证据=r["记录"])
    return None


class MapExperiment(Experiment):
    def setup(self):
        self.replayed = {}
        if self.journal.exists():
            for line in self.journal.read_text().splitlines():
                row = json.loads(line)
                if row.get("复核"):
                    continue
                self.replayed[row["轮"], row["类别"], row["动作"]] = row
        if (self.base / "接受.jsonl").exists():
            return super().setup()
        d = first(self.args.name)
        if d is None:
            return False
        self.accept(read(d / "分法.json"), read(d / "叶见证.json"), "读图后逐叶重摆")
        return True

    def attempt(self, label, t, old, ss, role="缩框", **options):
        prior = self.replayed.get((self.step, role, label))
        if prior:
            d = self.base / prior["目录"]
            if read(d / "提案.json") == t:
                if prior["结果"] == "零步通过":
                    return read(d / "叶见证.json"), Fit(self.root, d, self.args.seconds)
                return None, None
        reason = obstruction(t)
        if reason is None and role == "等面积调整":
            next_cuts = [(lab, obstruction(candidate)) for lab, candidate in cuts(t)]
            if next_cuts and all(item for _, item in next_cuts):
                reason = dict(结果="调整后各直接缩法已证堵", 后续逐刀=next_cuts)
        if reason is None:
            with patch.object(squeeze, "Fit", with_old(old, ss)):
                return super().attempt(label, t, old, ss, role, **options)
        self.count += 1
        d = self.base / f"试验-{self.count:05d}"
        row = dict(
            轮=self.step,
            动作=label,
            类别=role,
            目录=d.name,
            宽高=t["父"]["框"][2:],
            **reason,
        )
        output(d / "提案.json", t)
        output(d / "过程.json", row)
        record(self.journal, row)
        return None, None

    def adjustments(self, p):
        for label, t in super().adjustments(p):
            if all(
                sum(q["规格"].values())
                <= (
                    7
                    if resource_class(q) == "纯炼钢"
                    else 10 if resource_class(q) == "纯砂叶植物" else 6
                )
                for q in t["叶"].values()
            ):
                yield label, t


def status(ex):
    if not ex.p:
        return
    target = {key(t): lab for lab, t in cuts(ex.p)}
    latest = {}
    proof = {"机身证无解", "定边证无解", "公共边格组证无解", "定段证无解"}
    for line in ex.journal.read_text().splitlines() if ex.journal.exists() else []:
        r = json.loads(line)
        if r["类别"] != "缩框" or r["轮"] != ex.step:
            continue
        ident = key(read(ex.base / r["目录"] / "提案.json"))
        if ident in target and latest.get(ident, {}).get("结果") not in proof:
            latest[ident] = r
    output(
        ex.base / "末轮核账.json",
        dict(
            末框=ex.p["父"]["框"],
            不同直接缩法=len(target),
            已试=len(latest),
            证堵=sum(r["结果"] in proof for r in latest.values()),
            逐刀=[
                dict(动作=label, 记录=latest.get(sig)) for sig, label in target.items()
            ],
        ),
    )


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("name")
    ap.add_argument("--seconds", type=float, default=5)
    ap.add_argument("--min-seconds", type=float, default=5)
    ap.add_argument("--budget", type=float, default=700)
    ap.add_argument("--adjust", type=int, default=None)
    ap.set_defaults(root=ROOT, branch="基本", allow_interval=True)
    a = ap.parse_args()
    if first(a.name):
        ex = MapExperiment(a)
        ex.main()
        status(ex)
