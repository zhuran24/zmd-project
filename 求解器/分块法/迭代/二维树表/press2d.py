"""从已拼成的二维树接原挤压，保留分组并逐刀核账。"""

import argparse
from collections import Counter
from functools import lru_cache
from itertools import islice, zip_longest
from pathlib import Path
from subprocess import TimeoutExpired
import sys
from time import monotonic
from types import SimpleNamespace
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
for directory in ("挤", "树表"):
    location = str(HERE.parent / directory)
    if location not in sys.path:
        sys.path.append(location)

from runspace import batch_path
import leaf
from assemble import Rejected
from audit2d import verify_stage
from common import FixtureFailure, InvalidCandidate
from compress import repair
from contracts import SPECS, SIZES, external_work, geometry, normalized, rect_cells
from fit import Fit, seal
from fixture_budget import install
from geometry import tree_for
from joint_power import physical
from leaf import cost, key, model_key, output, read, record
from measure import rows, trace_whole
from model import cp
from plans import border_moves, cuts, flow_moves, neighbours, owners, segments
from squeeze import Experiment as OriginalExperiment


ADJUSTMENTS = 20
BODY_SECONDS = 0.20
FIXTURE_SECONDS = 2
STEEL_COMBINATIONS = 12
PROOF_RESULTS = {"机身证无解", "定边证无解", "定段证无解", "共边容量证堵"}
REJECTIONS = (
    AssertionError,
    FixtureFailure,
    InvalidCandidate,
    Rejected,
    RuntimeError,
    StopIteration,
    TimeoutExpired,
    ValueError,
)


def checked_tree(p, group):
    """核父题、分组、分地及墙口，返回实际矩形可还原的二叉直切树。"""
    parent = p["父"]
    assert normalized(parent) == normalized(dict(group["父"], 框=parent["框"]))
    leaves = p["叶"]
    assert set(leaves) == set(group["成员"]) == set(group["规格"])
    assert all(leaves[k]["规格"] == group["规格"][k] for k in leaves)
    assert all(1 <= sum(q["规格"].values()) <= group["叶上限"] for q in leaves.values())
    assert sum((Counter(q["规格"]) for q in leaves.values()), Counter()) == Counter(parent["规格"])
    own = owners(p)
    assert set(own) == rect_cells(parent["框"])
    assert len(own) == sum(q["框"][2] * q["框"][3] for q in leaves.values())
    tree = tree_for(leaves)
    if tree is None:
        raise ValueError("分法没有二叉直切树")
    if parent.get("墙口"):
        assert parent["框"][:2] == [0, 0] and parent["框"][3] == 36
        expected = {r["起"]: r for r in normalized(parent)["墙口"]}
        assert set(expected) == set(range(0, 36, 3))
        for q in leaves.values():
            x, y, _, h = q["框"]
            wall = normalized(q).get("墙口", [])
            if x == 0:
                assert y % 3 == 0 and h % 3 == 0
                assert wall == [dict(expected[i], 起=i - y) for i in range(y, y + h, 3)]
            else:
                assert not wall
    return tree


def capacity_obstruction(p):
    """两向线路共用一个公共边格池，外口也按实际叶边段给容量。"""
    own = owners(p)
    spans = {
        k: {nb: (side, slots) for (nb, side), slots in neighbours(p, k, own).items()}
        for k in p["叶"]
    }
    demand = Counter()
    for a, b, _, n in p["线路"]:
        demand[tuple(sorted((a, b)))] += n
    for (a, b), needed in sorted(demand.items()):
        k, other = (a, b) if a in spans else (b, a)
        side, slots = spans[k].get(other, (None, []))
        if needed > len(slots):
            return dict(
                结果="共边容量证堵", 挡叶=k, 对侧=other, 边=side, 格段=slots, 需过线=needed
            )
    return None


@lru_cache(maxsize=2048)
def body_check(w, h, sizes, fixtures):
    """只放任意朝向的机身和固定设施。一席短问，仅完整否证可挡刀。"""
    model = cp.CpModel()
    xs, ys = [], []
    for a, b in sizes:
        rotation = model.new_bool_var("") if a != b else 0
        aw, ah = a + (b - a) * rotation, b + (a - b) * rotation
        x, y = model.new_int_var(0, w, ""), model.new_int_var(0, h, "")
        right = model.new_int_var(0, w, "")
        bottom = model.new_int_var(0, h, "")
        xs.append(model.new_interval_var(x, aw, right, ""))
        ys.append(model.new_interval_var(y, ah, bottom, ""))
    for x, y, a, b in fixtures:
        xs.append(model.new_fixed_size_interval_var(x, a, ""))
        ys.append(model.new_fixed_size_interval_var(y, b, ""))
    model.add_no_overlap_2d(xs, ys)
    solver = cp.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.max_time_in_seconds = BODY_SECONDS
    return solver.status_name(solver.solve(model))


def body_obstruction(p, old, d, deadline):
    for k, q in p["叶"].items():
        x, y, w, h = q["框"]
        if q["框"][2:] == old["叶"][k]["框"][2:] or monotonic() >= deadline:
            continue
        sizes = tuple(sorted(
            SIZES[SPECS[spec]["机型"]] for spec, count in q["规格"].items() for _ in range(count)
        ))
        fixtures = tuple(sorted((a - x, b - y, u, v) for _, (a, b, u, v) in geometry(q)))
        before = body_check.cache_info().hits
        status = body_check(w, h, sizes, fixtures)
        proof = dict(叶=k, 宽高=[w, h], 裸机身=sizes, 固定设施=fixtures, CP=status)
        record(d / "机身检验.jsonl", dict(proof, 复用=body_check.cache_info().hits > before))
        if status == "INFEASIBLE":
            return dict(结果="机身证无解", 挡叶=k, 装箱=proof)
    return None


class TimeSliceEnded(Exception):
    pass


class TimedFit(Fit):
    def __init__(self, root, d, seconds, min_seconds, deadline):
        super().__init__(root, d, seconds, min_seconds=min_seconds)
        self.deadline = deadline
        self.flexible_proof = None

    def ask(self, p, k, q, phase, **kwargs):
        remaining = self.deadline - monotonic()
        if remaining <= 0:
            raise TimeSliceEnded
        kwargs["seconds"] = min(kwargs.get("seconds", self.sec), remaining)
        band = kwargs.get("segments", ())
        target = model_key(q, band)
        save = leaf.record

        def with_contract(path, row):
            if path == self.log:
                row = dict(row, 用途=phase, 目标合同=q, 目标条件=target)
            save(path, row)

        # Fit delegates exact leaf requests to leaf.run, which owns the cache log.
        with patch.object(leaf, "record", with_contract):
            r, s = super().ask(p, k, q, phase, **kwargs)
        if r.get("CP") == "INFEASIBLE" and not kwargs.get("minimize") and not any(
            "格" in pin for pin in q["过界带"]
        ):
            self.flexible_proof = dict(
                结果="定段证无解" if band else "定边证无解", 挡叶=k, 证据=r["记录"]
            )
        return r, s


def check_physical(d, p, ss):
    physical(d, p, ss, local=True)
    traced = trace_whole(p, ss)
    if traced["孤立运输环"]:
        raise ValueError("实物出现跨叶纯运输环")
    return traced


def steel_fit(root, d, p, deadline):
    if not (root / "钢叶" / "索引").is_dir():
        return None, []
    from steel import lookup, selections

    bands = {k: segments(p, k) for k in p["叶"]}
    pool = {k: lookup(root, q, bands[k]) for k, q in p["叶"].items()}
    if any(not options for options in pool.values()):
        return None, []
    notes = []
    logged = set()
    for combination in islice(selections(p, pool), STEEL_COMBINATIONS):
        if monotonic() >= deadline:
            break
        ss = {k: s for k, (_, s) in combination.items()}
        references = {k: r["记录"] for k, (r, _) in combination.items()}
        for k, ref in references.items():
            if (k, ref) in logged:
                continue
            logged.add((k, ref))
            q = p["叶"][k]
            record(d / "叶调用.jsonl", dict(
                叶=k, 框=q["框"], 阶段="钢叶实物拼缝", 结果="摆出", 复用=True,
                记录=ref, 目标合同=q, 目标条件=model_key(q, bands[k]),
            ))
        try:
            seal(d, p, ss)
            check_physical(d, p, ss)
        except REJECTIONS as exc:
            notes.append(dict(结果="钢叶实物拼验未过", 记录=references, 原因=repr(exc)))
        else:
            notes.append(dict(结果="零步通过", 方法="钢叶实物拼缝", 记录=references))
            return ss, notes
    return None, notes


class GroupExperiment(OriginalExperiment):
    def __init__(self, args, group, first):
        super().__init__(args)
        self.group = group
        self.first = first

    def setup(self):
        if (self.base / "接受.jsonl").exists():
            return super().setup()
        p, ss = (read(self.first / name) for name in ("分法.json", "叶见证.json"))
        self.accept(p, ss, "二维树表首次拼成")
        return True

    def adjustments(self, p):
        for batch in zip_longest(border_moves(p), flow_moves(p)):
            for value in batch:
                if value is not None:
                    yield value

    def press(self, d, t, ss, label, electric=None):
        checked_tree(t, self.group)
        assert capacity_obstruction(t) is None
        before = ss.copy()
        # Keep the last 0.10s outside leaf optimization for sealing the accepted image.
        deadline = self.end - 0.10
        fit = TimedFit(self.root, d, self.args.seconds, self.args.min_seconds, self.end)
        try:
            result = fit.minimize(t, ss, deadline=deadline)
            check_physical(d, t, ss)
        except (TimeSliceEnded, *REJECTIONS) as exc:
            ss.update(before)
            result = seal(d, t, ss)
            check_physical(d, t, ss)
            result["附加占格界"] = {k: [0, cost(s)] for k, s in ss.items()}
            output(d / "用地.json", result)
            record(d / "压格退回.jsonl", dict(原因=repr(exc)))
        return result

    def attempt(self, label, t, old, ss, role="缩框", **options):
        self.count += 1
        d = self.base / f"试验-{self.count:05d}"
        output(d / "提案.json", t)
        start = monotonic()
        deadline = min(self.end, start + max(8, self.args.seconds * 5))
        fit = TimedFit(self.root, d, self.args.seconds, self.args.min_seconds, deadline)
        solution = None
        details = []
        try:
            checked_tree(t, self.group)
        except (AssertionError, ValueError) as exc:
            response = dict(结果="分法违反本批约束", 原因=repr(exc))
        else:
            response = capacity_obstruction(t) or body_obstruction(t, old, d, deadline)
        if not response:
            solution, details = steel_fit(self.root, d, t, deadline)
            if solution:
                response = dict(结果="零步通过", 方法="钢叶实物拼缝")
        if not response and role != "等面积调整":
            fit.deadline = min(deadline, start + min(5, max(1, self.args.seconds)))
            try:
                solution, note, _ = repair(self, old, t, ss, d, fit.sec, fit.deadline, fit)
                details.append(note)
                if solution:
                    check_physical(d, t, solution)
                    response = note
            except (TimeSliceEnded, *REJECTIONS) as exc:
                solution = None
                details.append(dict(结果="实物删线未验成", 原因=repr(exc)))
            finally:
                fit.deadline = deadline
        if not response:
            try:
                if monotonic() >= deadline:
                    raise TimeSliceEnded
                solution, response = fit.test(t, old, ss)
                if solution:
                    check_physical(d, t, solution)
            except TimeSliceEnded:
                solution, response = None, dict(结果="单案剩余时限到")
            except REJECTIONS as exc:
                solution, response = None, dict(结果="拼验未过", 原因=repr(exc))
            if not solution and fit.flexible_proof:
                details.append(response)
                response = fit.flexible_proof
        row = dict(
            轮=self.step, 动作=label, 类别=role, 目录=d.name, 宽高=t["父"]["框"][2:], **response
        )
        output(d / "过程.json", dict(row, 叶步=fit.steps, 复用删线=details))
        record(self.journal, row)
        print(self.count, self.step, role, label, row["宽高"], row["结果"], flush=True)
        return solution, fit


def terminal_status(base, p, step):
    possibilities = {key(t): label for label, t in cuts(p)}
    tried = {}
    for r in rows(base / "尝试.jsonl"):
        if r["轮"] != step or r["类别"] != "缩框":
            continue
        ident = key(read(base / r["目录"] / "提案.json"))
        if ident in possibilities and tried.get(ident, {}).get("结果") not in PROOF_RESULTS:
            tried[ident] = r
    result = dict(
        末框=p["父"]["框"],
        不同直接缩法=len(possibilities),
        已试=len(tried),
        证堵=sum(r["结果"] in PROOF_RESULTS for r in tried.values()),
        逐刀=[dict(动作=label, 记录=tried.get(ident)) for ident, label in possibilities.items()],
    )
    output(base / "末轮核账.json", result)
    return result


def squeeze_tally(base):
    subdivisions = {"搜图": "实问原生", "母图延长": "实物扩框", "实物删线": "实物删线"}
    counts = Counter(
        实际=0, 取表=0, 实问精确=0, 实问原生=0, 实物扩框=0, 实物删线=0,
        裸机身实问=0, 裸机身取表=0,
    )
    for folder in sorted(base.glob("接受-*")) + sorted(base.glob("试验-*")):
        for row in rows(folder / "叶调用.jsonl"):
            if "复用" not in row:
                continue
            if row["复用"]:
                counts["取表"] += 1
            else:
                counts["实际"] += 1
                counts[subdivisions.get(row["阶段"], "实问精确")] += 1
        for row in rows(folder / "机身检验.jsonl"):
            counts["裸机身取表" if row["复用"] else "裸机身实问"] += 1
    return dict(counts)


def squeeze_case(root, name, seconds, min_seconds, budget):
    """对案例的首次实物缩框，返回挤汇总。无首次实物时返回 None。"""
    root = batch_path(root)
    base = (root / name).resolve()
    if base.parent != root:
        raise ValueError("案例必须位于当前批目录下")
    path = base / "首次.json"
    if not path.exists():
        return None
    if seconds <= 0 or min_seconds < 0 or budget < 0:
        raise ValueError("单问时限须为正，压格时限和总预算须非负")
    start = monotonic()
    install(FIXTURE_SECONDS)
    first = base / read(path)["目录"]
    group = read(base / "分组.json")
    settings = dict(
        单问秒=seconds,
        单叶压格秒=min_seconds,
        总预算秒=budget,
        等面积动作数=ADJUSTMENTS,
        钢叶对格组合数=STEEL_COMBINATIONS,
    )
    record(base / "挤启动.jsonl", settings)
    args = SimpleNamespace(
        root=root, name=name, branch="基本", budget=budget, seconds=seconds,
        min_seconds=min_seconds, allow_interval=True, adjust=ADJUSTMENTS,
    )
    experiment = GroupExperiment(args, group, first)
    experiment.main()
    return finish_case(experiment, settings, start)


def finish_case(experiment, settings, start):
    """从最后一张基本接受图复拼末图，汇总同一日志里的末刀与问答。"""
    base = experiment.base.parent
    group = experiment.group
    accepted = rows(experiment.base / "接受.jsonl")
    p = experiment.p
    terminal = terminal_status(experiment.base, p, experiment.step)
    dest = base / "终图"
    check = verify_stage(
        group["父"], experiment.base / accepted[-1]["目录"], dest,
        group["叶上限"], p["父"]["框"], group["规格"],
    )
    assert check["占格"] == accepted[-1]["占格"]
    last = dict(目录=dest.name, **check)
    provenance = dict(接受目录=accepted[-1]["目录"], 实口摘要=key(read(dest / "定格合同.json")))
    output(dest / "取自.json", provenance)
    output(dest / "用地.json", dict(check, 附加占格界=accepted[-1]["附加占格界"]))
    result = dict(
        题=base.name,
        挤问答=squeeze_tally(experiment.base),
        挤接受缩框数=len(accepted) - 1,
        末刀=terminal,
        末次=last,
        停止=read(experiment.base / "停止.json"),
        参数=settings,
        含复拼墙钟秒=round(monotonic() - start, 3),
    )
    output(base / "挤汇总.json", result)
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=batch_path)
    parser.add_argument("case")
    parser.add_argument("--seconds", type=float, default=5)
    parser.add_argument("--min-seconds", type=float, default=5)
    parser.add_argument("--budget", type=float, default=100)
    args = parser.parse_args()
    result = squeeze_case(args.root, args.case, args.seconds, args.min_seconds, args.budget)
    if result is None:
        raise SystemExit("没有二维树表首次实物")
