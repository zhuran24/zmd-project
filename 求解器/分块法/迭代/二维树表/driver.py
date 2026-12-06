"""按真实叶合同问二维表，从同一父尺寸内的多个切法中逐次选根。"""
import argparse
from dataclasses import dataclass
from pathlib import Path
from time import monotonic
import json
import sys

HERE = Path(__file__).resolve().parent
from runspace import RUN
sys.path.insert(0, str(HERE.parent / "树表"))
from grouping import output, read, key, body_area
from leaf import model_key, record, translate, run
from frontier import signature
from fixture_budget import install
from construct import search_leaf
from transfer import try_extend
from routing import group_for, materialize
from shape_table import ShapeTable, frames_for, proposals
from repeat2d import proposals as repeated_proposals


def lines(path):
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines()]


def ident(q):
    return (signature(q), *q["框"][2:])


class Journal:
    """原求解器写逐次记录时保留目标合同及实际条件，供独立复核。"""

    def __init__(self, path, q, segments):
        self.path = path
        self.target = {"目标合同": q, "目标条件": model_key(q, segments)}

    @property
    def parent(self):
        return self.path.parent

    def open(self, mode):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        pass

    def write(self, string):
        record(self.path, {**json.loads(string), **self.target})


class LeafTable:
    def __init__(self, root, case):
        self.root = root
        self.log = case / "宽高表.jsonl"
        self.known = {ident(r["合同"]): r for r in lines(self.log)}

    def ask(self, folder, k, q, seg, seed, seconds, epoch):
        free = not seg and not any("格" in r for r in q["过界带"])
        tok = ident(q)
        log = Journal(folder / "叶调用.jsonl", q, seg)
        row = self.known.get(tok) if free else None
        if row and (row["状态"] != "没结论" or row["档"] >= epoch):
            record(log, dict(叶=k, 框=q["框"], 阶段="自由二维表", 复用=True,
                             结果=row["状态"], 记录=row["记录"]))
            if row["状态"] == "摆出":
                s = translate(read(self.root / row["记录"] / "见证.json"),
                              row["见证原框"], q["框"])
                return row, s
            return row, None

        r = sol = None
        # 钢叶也是本批从自由/定格合同冷算的实物。跨题共享只在逐字段相符时允许。
        if not q.get("墙口") and (self.root / "钢叶").is_dir():
            from steel import lookup
            pool = lookup(self.root, q, segments=seg)
            if pool:
                r, sol = pool[0]
                record(log, dict(叶=k, 框=q["框"], 阶段="钢叶实物", 复用=True,
                                 结果="摆出", 记录=r["记录"]))
        if not sol and self.known:
            lifted = try_extend(self.root, log, q, k, self.known, seg)
            if lifted:
                r, sol = lifted
        if not sol:
            r, sol = search_leaf(self.root, log, k, q, min(seconds * 0.40, 3),
                                 seed, segments=seg)
        if not sol:
            r, sol = run(self.root, log, k, q, seconds, segments=seg, seed=seed)
        if free:
            row = dict(合同=q, 状态=r["状态"], 档=epoch, 记录=r["记录"],
                       见证原框=r["框"], CP=r.get("CP"))
            self.known[tok] = row
            record(self.log, row)
        return r, sol


@dataclass
class Proposal:
    tree: object
    plan: dict
    routes: list
    transits: dict
    cells: list
    prior: float
    geom: str


def estimate(q, transit):
    w, h = q["框"][2:]
    area = body_area(q)
    walls = len(q.get("墙口", []))
    lanes = len(q["过界带"])
    target = 1.42 * area + 3 * walls + 3 + lanes + transit * (3 + min(w, h) * 0.3)
    return max(0, target - w * h)


def prepare(group, stream):
    for tree, frames in stream:
        try:
            p, paths, visits = materialize(group, frames)
        except ValueError:
            continue
        qs = p["叶"]
        deficit = sum(estimate(q, visits.get(k, 0)) for k, q in qs.items())
        w, h = p["父"]["框"][2:]
        seam = sum(n for a, b, _, n in p["线路"] if a in qs and b in qs)
        score = w * h + 4 * deficit + 5 * seam + 3 * sum(visits.values())
        yield Proposal(tree, p, paths, visits, [ident(q) for q in qs.values()],
                       score, key(sorted((k, v["框"]) for k, v in qs.items())))


def broad_estimate(c):
    penalties = []
    for k, q in c.plan["叶"].items():
        w, h = q["框"][2:]
        w -= int(bool(q.get("墙口")))
        area = body_area(q)
        transit = c.transits.get(k, 0)
        lanes = len(q["过界带"])
        target = area * 1.78 + 5 + lanes * 1.7 + transit * 4 + len(q.get("墙口", [])) * 3
        penalty = max(0, target - w * h)
        # 细长合同有足够面积仍可能被机身封住过道。
        if any("砂叶" in name for name in q["规格"]):
            penalty += max(0, 8 - min(w, h)) * 9
        if len(q.get("墙口", [])) and h == 6 and w < 23:
            penalty += (23 - w) * 4
        penalties.append(penalty)
    w, h = c.plan["父"]["框"][2:]
    return w * h * 0.30 + 5 * sum(penalties) + 9 * max(penalties) + 8 * sum(c.transits.values())


def build_pool(g, tier, wide=False):
    catalog = {}
    for cand in prepare(g, proposals(g, tier=tier)):
        catalog.setdefault(cand.geom, cand)
    if wide and g["父"].get("墙口"):
        trees = {}
        for c in prepare(g, repeated_proposals(g, tier=tier)):
            catalog.setdefault(c.geom, c)
            trees.setdefault(key(c.tree), c.tree)
        for c in catalog.values():
            trees.setdefault(key(c.tree), c.tree)
        table = ShapeTable(g, tier=tier)
        def extra():
            for width in (35, 38, 41, 45, 49, 53):
                for tree in trees.values():
                    for entry in table.best(tree, width, 36, True):
                        yield tree, frames_for(tree, width, 36, entry)
        for c in prepare(g, extra()):
            catalog.setdefault(c.geom, c)
        for c in catalog.values():
            c.prior = broad_estimate(c)
    return list(catalog.values())


def rank(c, table, epoch):
    bad = misses = good = 0
    for token in c.cells:
        r = table.known.get(token)
        if r:
            if r["状态"] == "证无解":
                bad += 1
            elif r["状态"] == "没结论":
                misses += 1 if r["档"] >= epoch else 0.08
            else:
                good += 1
    return bad, 110 * misses - 30 * good + c.prior, c.geom


def find(root, n, mode, tiers, rounds, seconds, budget, wide, *, pool_builder=None):
    if pool_builder is None:
        pool_builder = build_pool
    case = root / f"{n}{mode}"
    case.mkdir(parents=True, exist_ok=True)
    g = group_for(n, mode)
    previous = case / "分组.json"
    if previous.exists() and read(previous) != g:
        raise ValueError("本目录的成员或题目已改变")
    output(previous, g)
    if (case / "首次.json").exists():
        return
    table = LeafTable(root, case)
    history = lines(case / "逐轮.jsonl")
    ix = max([0, *(int(d.name.split("-")[1]) for d in case.glob("轮-*"))])
    start = monotonic()
    seen = {(r["档"], r["几何"]) for r in history}
    for tier in tiers:
        candidates = pool_builder(g, tier, wide)
        if n in (18, 24):
            from steel import pool_dir
            seeded = {}
            for c in candidates:
                for token, q in zip(c.cells, c.plan["叶"].values()):
                    if token not in seeded:
                        seeded[token] = pool_dir(root, q).is_dir()
                c.prior -= 120 * sum(seeded[t] for t in c.cells)
        print(case.name, "档", tier, "可路由根提案", len(candidates), flush=True)
        deadline = min(start + budget, monotonic() + budget / len(tiers))
        for _ in range(rounds):
            if monotonic() >= deadline:
                break
            options = [c for c in candidates if (tier, c.geom) not in seen]
            if not options:
                break
            c = min(options, key=lambda e: rank(e, table, tier))
            if rank(c, table, tier)[0]:
                break
            seen.add((tier, c.geom))
            ix += 1
            d = case / f"轮-{ix:05d}"
            p = c.plan
            output(d / "提案.json", p)
            output(d / "选树.json", dict(树=c.tree, 路由=c.routes, 路过=c.transits))
            free = {}
            failures = []
            for k, q in p["叶"].items():
                r, s = table.ask(d, k, q, (), 17 + tier, seconds, tier)
                if s:
                    free[k] = s
                else:
                    failures.append(dict(叶=k, 状态=r["状态"], 记录=r["记录"]))
            chosen = None
            if len(free) == len(p["叶"]):
                def fetch(k, q, seg, seed):
                    return table.ask(d, k, q, seg, seed, seconds * 2, tier)
                from join2d import join_candidate
                chosen, notes = join_candidate(p, d, fetch, free, deadline)
                output(d / "对格.json", notes)
            event = dict(轮=ix, 档=tier, 几何=c.geom, 父框=p["父"]["框"], 自由通过=len(free),
                         叶数=len(p["叶"]), 失败=failures, 拼成=chosen is not None)
            record(case / "逐轮.jsonl", event)
            print(case.name, ix, event["父框"][2:], len(free), "/", len(p["叶"]), event["拼成"], flush=True)
            if chosen:
                # 对格器成功时必须已经有落盘的叶、施工和正式零步。
                for f in ("分法.json", "叶见证.json", "施工.json", "零步.json"):
                    if not (d / f).exists():
                        raise ValueError("未封口 " + f)
                output(case / "首次.json", dict(轮=ix, 目录=d.name, 父框=p["父"]["框"]))
                return
    output(case / "搜索停止.json", dict(轮=ix, 状态="没结论"))


def main(*, pool_builder=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("n", type=int, choices=(18, 24, 44))
    ap.add_argument("mode", choices=("甲", "甲细", "丁"))
    ap.add_argument("--wide", action="store_true", help="配额分行与较宽根框补试")
    ap.add_argument("--batch", default="主试")
    ap.add_argument("--tiers", type=int, nargs="+", default=[0, 1, 2])
    ap.add_argument("--rounds", type=int, default=40)
    ap.add_argument("--seconds", type=float, default=5)
    ap.add_argument("--budget", type=float, default=900)
    a = ap.parse_args()
    root = (RUN / a.batch).resolve()
    if not root.is_relative_to(RUN.resolve()) or root == RUN.resolve():
        ap.error("批必须位于指定运行根内")
    if a.n != 44 and a.mode != "甲":
        ap.error("18、24 仅跑甲")
    if min(a.seconds, a.budget, a.rounds) <= 0 or min(a.tiers) < 0:
        ap.error("预算、轮数必须为正，档号非负")
    install()
    # 原生叶构造和扩框函数持有的试箱引用也必须经过限时器。
    import fixture_retry, construct, transfer
    construct.mixed_fixture = transfer.mixed_fixture = fixture_retry.mixed_fixture
    find(root, a.n, a.mode, a.tiers, a.rounds, a.seconds, a.budget, a.wide, pool_builder=pool_builder)


if __name__ == "__main__":
    main()
