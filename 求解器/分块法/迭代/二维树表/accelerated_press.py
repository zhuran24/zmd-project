"""从本批末图加试直接缩法，优先复用实物和原生搜索。"""

import argparse
from itertools import islice
from pathlib import Path
from time import monotonic
from types import SimpleNamespace

from press2d import (
    FIXTURE_SECONDS, PROOF_RESULTS, REJECTIONS, GroupExperiment, body_obstruction,
    capacity_obstruction, check_physical, checked_tree, finish_case, install, rows,
)
import construct
import fixture_retry
import transfer
from compress import variants
from driver import Journal, RUN, ident
from fit import contracts_for, proposals, seal
from join2d import join_candidate, matches, transport_cycles
from leaf import fixed, key, model_key, normalized, output, read, record, run, translate
from plans import segments
from squeeze import proposal_order


DELETE_OPTIONS = 3
DELETE_SECONDS = 0.7
PIN_PROJECTIONS = ("沿旧坐标", "靠末端", "按比例")


class LeafRequests:
    def __init__(self, experiment, folder, deadline, deep):
        self.experiment = experiment
        self.root = experiment.root
        self.folder = folder
        self.deadline = deadline
        self.deep = deep
        self.memo = {}
        self.steps = []
        self.proof = None

    def reuse(self, k, q, band, reference, phase):
        record(Journal(self.folder / "叶调用.jsonl", q, band), dict(
            叶=k, 框=q["框"], 阶段=phase, 结果="摆出", 复用=True, 记录=reference,
        ))

    def request(self, plan, k, q, band, seed, phase):
        token = key(model_key(q, band))
        if token in self.memo:
            result, witness, frame = self.memo[token]
            reference = result.get("记录")
            if reference:
                record(Journal(self.folder / "叶调用.jsonl", q, band), dict(
                    叶=k, 框=q["框"], 阶段="本刀同合同取表", 结果=result["状态"], 复用=True, 记录=reference,
                ))
            self.steps.append(dict(叶=k, 用途=phase, 状态=result["状态"], 记录=reference, 取表=True))
            return result, translate(witness, frame, q["框"]) if witness else None
        left = self.deadline - monotonic()
        if left <= 0.05:
            return {"状态": "没结论", "原因": "本刀时限"}, None
        log = Journal(self.folder / "叶调用.jsonl", q, band)
        exact = self.root / "叶缓存" / token / "结论.json"
        if exact.exists():
            result, witness = run(self.root, log, k, q, 0.05, segments=band, seed=seed)
        else:
            result, witness = self.construct(plan, k, q, band, seed, log)
        if witness and not matches(plan, k, q, witness):
            raise ValueError("下层返回的接口与本轮真实分段不合")
        self.steps.append(dict(叶=k, 用途=phase, 状态=result["状态"], 记录=result.get("记录")))
        self.memo[token] = result, witness, q["框"]
        flexible = not any("格" in row for row in q["过界带"])
        if result.get("CP") == "INFEASIBLE" and flexible:
            self.proof = dict(结果="定段证无解" if band else "定边证无解", 挡叶=k, 证据=result["记录"])
        if witness and flexible and not band:
            self.experiment.known[ident(q)] = result
        return result, witness

    def construct(self, plan, k, q, band, seed, log):
        loose = normalized(q, True)
        code = key(model_key(loose))
        from_table = self.experiment.known.get(ident(loose))
        refs = [r["记录"] for r in [from_table] if r and r["状态"] == "摆出"]
        for kind, index in (("构造表", "已验.json"), ("叶缓存", "结论.json")):
            path = self.root / kind / code / index
            if path.exists():
                row = read(path)
                if row["状态"] == "摆出":
                    refs.append(row["记录"])
        for ref in dict.fromkeys(refs):
            src = self.root / ref
            origin = read(src / "题目.json")
            if model_key(normalized(origin, True)) != model_key(loose):
                continue
            witness = translate(read(src / "见证.json"), origin["框"], q["框"])
            if matches(plan, k, q, witness):
                self.reuse(k, q, band, ref, "同合同实口取表")
                return dict(read(src / "结果.json"), 记录=ref, 框=origin["框"]), witness

        left = self.deadline - monotonic()
        if self.deep and left >= self.experiment.args.native:
            extended = transfer.try_extend(self.root, log, q, k, self.experiment.known, band)
            if extended:
                return extended
        left = self.deadline - monotonic()
        if left <= 0.05:
            return {"状态": "没结论", "原因": "本刀时限"}, None
        result, witness = construct.search_leaf(
            self.root, log, k, q, min(self.experiment.args.native, left), seed, segments=band,
        )
        left = self.deadline - monotonic()
        if not witness and self.deep and left > 0.05:
            result, witness = run(
                self.root, log, k, q, min(self.experiment.args.exact, left), segments=band, seed=seed,
            )
        return result, witness


class FastPress(GroupExperiment):
    def __init__(self, args, group, first):
        super().__init__(args, group, first)
        self.known = {ident(r["合同"]): r for r in rows(first.parent / "宽高表.jsonl")}

    def accepted_sources(self):
        """把当前父图的逐叶旧合同落证，供本次平移取表逐项复核。"""
        source = self.base / f"接受-{self.step - 1:02d}" / "平移来源"
        refs = {}
        for k, s in self.ss.items():
            q = fixed(self.p["叶"][k], s)
            d = source / k
            output(d / "题目.json", q)
            output(d / "条件.json", model_key(q, segments(self.p, k)))
            output(d / "见证.json", s)
            output(d / "结果.json", dict(状态="摆出", CP="正式父图已接受", 框=q["框"]))
            refs[k] = str(d.relative_to(self.root))
        return refs

    def attempt_direct(self, label, p, deep, refs):
        self.count += 1
        d = self.base / f"试验-{self.count:05d}"
        output(d / "提案.json", p)
        deadline = min(self.end, monotonic() + self.args.slice[deep])
        asks = LeafRequests(self, d, deadline, deep)
        notes = []
        chosen = None
        try:
            checked_tree(p, self.group)
        except (AssertionError, ValueError) as exc:
            result = dict(结果="分法违反本批约束", 原因=repr(exc))
        else:
            result = capacity_obstruction(p) or body_obstruction(p, self.p, d, deadline)
        if not result:
            try:
                chosen = self.connect(p, d, asks, refs, notes)
                if chosen:
                    check_physical(d, p, chosen)
            except REJECTIONS as exc:
                chosen = None
                notes.append(dict(结果="零步未验成", 原因=repr(exc)))
            result = (dict(结果="零步通过") if chosen else asks.proof) or dict(
                结果="直接缩法补试未判",
            )
        row = dict(轮=self.step, 动作=label, 类别="缩框", 目录=d.name, 宽高=p["父"]["框"][2:],
                   补试档="原生及精确" if deep else "原生", **result)
        output(d / "过程.json", dict(row, 叶步=asks.steps, 对格=notes))
        record(self.journal, row)
        print(self.args.name, self.count, label, row["宽高"], row["补试档"], row["结果"], flush=True)
        return chosen

    def connect(self, p, d, asks, refs, notes):
        bands = {k: segments(p, k) for k in p["叶"]}
        keep, options = {}, {}
        delete_deadline = min(asks.deadline, monotonic() + DELETE_SECONDS)
        for k, q in p["叶"].items():
            prior = self.p["叶"][k]
            dimensions = prior["框"][2:]
            if model_key(normalized(prior, True)) == model_key(normalized(q, True)):
                s = translate(self.ss[k], prior["框"], q["框"])
                if matches(p, k, q, s):
                    keep[k] = s
                    asks.reuse(k, q, bands[k], refs[k], "当轮已接受实物平移")
            elif dimensions != q["框"][2:] and monotonic() < delete_deadline:
                axis = int(dimensions[0] == q["框"][2])
                try:
                    opts = variants(prior, q, self.ss[k], axis, self.root, d, k, delete_deadline)
                    options[k] = [s for s in islice(opts, DELETE_OPTIONS) if matches(p, k, q, s)]
                except REJECTIONS as exc:
                    notes.append(dict(叶=k, 结果="删线未验成", 原因=repr(exc)))
        active = sorted(
            p["叶"].keys() - keep.keys(),
            key=lambda k: (len(options.get(k, ())), -len(p["叶"][k]["过界带"]), k),
        )
        known = {k: [s] for k, s in keep.items()} | options

        def fit(order, table=None):
            chosen = keep.copy()
            for k, s in keep.items():
                q = table[k] if table else contracts_for(p, k, keep)
                if not matches(p, k, q, s):
                    return None
            for k in order:
                q = table[k] if table else contracts_for(p, k, chosen)
                s = next((s for s in known.get(k, ()) if matches(p, k, q, s)), None)
                if not s:
                    _, s = asks.request(p, k, q, bands[k], 587 + self.count, "冻结原邻口")
                    if not s:
                        return None
                    known.setdefault(k, []).append(s)
                chosen[k] = s
            if transport_cycles(p, chosen):
                notes.append(dict(结果="跨叶纯运输圈"))
                return None
            try:
                seal(d, p, chosen)
            except REJECTIONS as exc:
                notes.append(dict(结果="父图封口未成", 原因=repr(exc)))
                return None
            return chosen

        for order in (active, active[::-1]):
            if monotonic() >= asks.deadline:
                return None
            if found := fit(order):
                return found
        for direction in PIN_PROJECTIONS:
            if monotonic() >= asks.deadline:
                return None
            table = proposals(self.p, p, self.ss, direction)
            if table and (found := fit(active, table)):
                return found
        if not asks.deep or monotonic() >= asks.deadline:
            return None
        for k in active:
            if known.get(k):
                continue
            _, s = asks.request(p, k, p["叶"][k], bands[k], 983 + self.count, "真实共边段放格")
            if asks.proof:
                return None
            if s:
                known.setdefault(k, []).append(s)
        rich = {k: options[0] for k, options in known.items() if options}
        found, extra = join_candidate(
            p, d, lambda k, q, seg, seed: asks.request(p, k, q, seg, seed, "备选逐邻对格"),
            rich, asks.deadline,
        )
        notes.extend(extra)
        return found

    def proved(self):
        return {
            key(read(self.base / r["目录"] / "提案.json"))
            for r in rows(self.journal)
            if r["轮"] == self.step and r["类别"] == "缩框" and r["结果"] in PROOF_RESULTS
        }

    def deepen(self):
        self.setup()
        while monotonic() < self.end:
            refs = self.accepted_sources()
            axes = proposal_order(self.p, self.ss)
            proof = self.proved()
            improved = False
            for deep in (False, True):
                for label, proposal in axes:
                    if monotonic() >= self.end:
                        break
                    if key(proposal) in proof:
                        continue
                    solution = self.attempt_direct(label, proposal, deep, refs)
                    if solution:
                        self.accept(proposal, solution, "加速补试 " + label)
                        improved = True
                        break
                if improved:
                    break
                proof = self.proved()
            if not improved:
                break
        output(self.base / "停止.json", dict(
            原因="加速补试墙钟预算到" if monotonic() >= self.end else "已补试末图的不同直接缩法",
            接受数=self.step, 末框=self.p["父"]["框"], 试验数=self.count,
        ))


def accelerate(root, name, budget, native, exact, slice_seconds, polish):
    begin = monotonic()
    case = root / name
    if not (case / "基本" / "停止.json").is_file():
        raise ValueError("应先完成基本挤压，再接续同一案例")
    install(FIXTURE_SECONDS)
    construct.mixed_fixture = transfer.mixed_fixture = fixture_retry.mixed_fixture
    first = case / read(case / "首次.json")["目录"]
    settings = dict(
        总预算秒=budget, 单问原生秒=native, 单问精确秒=exact, 基础或加时单刀秒=slice_seconds,
        单叶压格秒=polish, 先删线秒=DELETE_SECONDS, 每叶删线见证数=DELETE_OPTIONS,
        投影格组=list(PIN_PROJECTIONS), 只补试直接缩法=True,
    )
    record(case / "挤加速启动.jsonl", settings)
    args = SimpleNamespace(root=root, name=name, branch="基本", budget=budget, seconds=exact,
                           min_seconds=polish, allow_interval=True, native=native, exact=exact,
                           slice=slice_seconds)
    experiment = FastPress(args, read(case / "分组.json"), first)
    previous = read(case / "挤汇总.json")
    parameters = previous["参数"]
    stages = list(parameters.get("直接缩法补试", []))
    stages.append(settings)
    experiment.deepen()
    result = finish_case(experiment, {**parameters, "直接缩法补试": stages}, begin)
    result["累计含复拼墙钟秒"] = round(
        previous.get("累计含复拼墙钟秒", previous["含复拼墙钟秒"]) + result["含复拼墙钟秒"], 3,
    )
    output(case / "挤汇总.json", result)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("case", choices=("44甲", "44甲细", "44丁"))
    parser.add_argument("--budget", type=float, default=160)
    parser.add_argument("--native", type=float, default=1.25)
    parser.add_argument("--exact", type=float, default=2.5)
    parser.add_argument("--slice", type=float, nargs=2, default=[5, 14])
    parser.add_argument("--polish", type=float, default=0.6)
    args = parser.parse_args()
    root = args.root.resolve()
    if root == RUN.resolve() or not root.is_relative_to(RUN.resolve()):
        parser.error("现场批必须在指定运行根下")
    if min(args.budget, args.native, args.exact, *args.slice) <= 0 or args.polish < 0:
        parser.error("预算与单问时限须为正，压格时限须非负")
    accelerate(root, args.case, args.budget, args.native, args.exact, args.slice, args.polish)


if __name__ == "__main__":
    main()
