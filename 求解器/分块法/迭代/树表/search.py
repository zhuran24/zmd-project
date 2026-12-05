"""由自由合同与对格回话更新切割树，记录每次采用的实际提案。"""

import argparse
import json
import hashlib
from pathlib import Path
from types import SimpleNamespace
from time import monotonic
from collections import defaultdict
from grouping import make, regroup, key, read, output, HERE
from geometry import templates
from frontier import contexts, signature
from leaf import run, translate, record
from contracts import external_work
from fit import contracts_for, good_segments, satisfies, seal
from plans import segments
from press import Experiment


class Trial:
    def __init__(self, root, name, group, args):
        self.root, self.name, self.group, self.args = root, name, group, args
        self.base = root / name
        self.base.mkdir(parents=True, exist_ok=True)
        self.known = {}
        self.round = 0
        self.first_epoch = 0
        self.previous = {}
        self.tablelog = self.base / "宽高表.jsonl"
        for line in (
            self.tablelog.read_text().splitlines() if self.tablelog.exists() else ()
        ):
            row = json.loads(line)
            q = row["合同"]
            self.known[signature(q), *q["框"][2:]] = row

    def ask(self, d, k, q, seconds, seed, **kwargs):
        if self.args.transfer:
            from transfer import try_extend

            lifted = try_extend(
                self.root,
                d / "叶调用.jsonl",
                q,
                k,
                self.known,
                kwargs.get("segments", ()),
            )
            if lifted:
                return lifted
        if self.args.broad:
            from construct import search_leaf

            r, s = search_leaf(
                self.root,
                d / "叶调用.jsonl",
                k,
                q,
                min(4, seconds * 0.28),
                seed,
                **kwargs,
            )
            if s:
                return r, s
        return run(self.root, d / "叶调用.jsonl", k, q, seconds, seed=seed, **kwargs)

    def free(self, q, k, d, seconds, epoch, deltas):
        ident = (signature(q), *q["框"][2:])
        row = self.known.get(ident)
        if row and (row["状态"] != "没结论" or row["档"] >= epoch):
            s = None
            if row["状态"] == "摆出":
                s = translate(
                    read(self.root / row["记录"] / "见证.json"),
                    row["见证原框"],
                    q["框"],
                )
            record(
                d / "查表.jsonl",
                dict(叶=k, 宽高=q["框"][2:], 状态=row["状态"], 记录=row["记录"]),
            )
            return row, s
        r, s = self.ask(d, k, q, seconds, 17 + epoch)
        row = dict(
            合同=q,
            状态=r["状态"],
            档=epoch,
            记录=r["记录"],
            见证原框=r["框"],
            CP=r.get("CP"),
        )
        self.known[ident] = row
        record(self.tablelog, row)
        deltas.append(
            dict(
                叶=k,
                宽高=q["框"][2:],
                范围="自由合同",
                原=self.previous_status(ident),
                新=r["状态"],
                记录=r["记录"],
            )
        )
        return row, s

    def previous_status(self, ident):
        return self.previous.get(ident, "未问")

    def join(self, p, free, d, sec, epoch, deadline):
        leaves = p["叶"]
        orders = [
            sorted(
                leaves,
                key=lambda k: (-len(segments(p, k)), -len(leaves[k]["过界带"]), k),
            )
        ]
        orders += [orders[0][::-1], list(leaves), list(leaves)[::-1]]
        tried = set()
        failures = []
        calls = {}
        for order in orders:
            if tuple(order) in tried:
                continue
            tried.add(tuple(order))
            chosen = {}
            for k in order:
                q = contracts_for(p, k, chosen)
                fixed = sum("格" in r for r in q["过界带"])
                s = free[k]
                if not (good_segments(p, k, s) and satisfies(q, s)):
                    if monotonic() >= deadline:
                        return None, failures + [
                            dict(叶=k, 状态="没结论", 原因="本档到时")
                        ]
                    seg = segments(p, k)
                    token = key([q, seg])
                    if token not in calls:
                        r, s = self.ask(d, k, q, sec, 23 + epoch, segments=seg)
                        calls[token] = (r, s)
                    else:
                        r, s = calls[token]
                        record(
                            d / "查表.jsonl",
                            dict(叶=k, 阶段="定格", 记录=r["记录"], 状态=r["状态"]),
                        )
                    if not s:
                        failures.append(
                            dict(
                                叶=k,
                                顺序=order,
                                钉格=fixed,
                                状态=r["状态"],
                                记录=r["记录"],
                            )
                        )
                        break
                chosen[k] = s
            else:
                try:
                    seal(d, p, chosen)
                except (AssertionError, RuntimeError, ValueError, StopIteration) as e:
                    failures.append(dict(状态="拼验未过", 原因=repr(e)))
                    continue
                except Exception as e:
                    from assemble import Rejected
                    from common import FixtureFailure, InvalidCandidate

                    if not isinstance(e, (Rejected, FixtureFailure, InvalidCandidate)):
                        raise
                    failures.append(dict(状态="拼验未过", 原因=repr(e)))
                    continue
                return chosen, failures
        return None, failures

    def recover_partial(self, cc):
        """中断时没有下层回话的叶继续记未知，之前完成的表项和提案原样保留。"""
        from measure import rows

        history = rows(self.base / "逐轮.jsonl")
        for d in sorted(self.base.glob("轮-*")):
            if (d / "回话.json").exists() or not (d / "提案.json").exists():
                continue
            ix = int(d.name.split("-")[1])
            p = read(d / "提案.json")
            prior = next((u for u in reversed(history) if u["轮"] < ix), None)
            old = (
                read(self.base / f"轮-{prior['轮']:05d}" / "提案.json")
                if prior
                else None
            )
            for c in cc:
                if c.span != p["父"]["框"][3 - c.axis]:
                    continue
                ds = tuple(p["叶"][band[0]]["框"][2 + c.axis] for band in c.bands)
                if c.materialize(ds) == p:
                    break
            else:
                raise ValueError("未能还原中断提案所用切割树")
            looked = rows(d / "查表.jsonl")
            sent = rows(d / "叶调用.jsonl")
            done = {
                v["叶"] for v in looked + sent if v.get("结果", v.get("状态")) == "摆出"
            }
            missing = [k for k in p["叶"] if k not in done]
            fail = [
                dict(
                    叶=k,
                    状态="没结论" if i == 0 else "未完成",
                    原因="旧进程中止，无完整叶回话",
                )
                for i, k in enumerate(missing)
            ]
            if not fail:
                fail = [dict(状态="没结论", 原因="旧进程在接口或父级验收时中止")]
            refs = {v["记录"] for v in sent + looked}
            changes = []
            for k, q in p["叶"].items():
                row = self.known.get((signature(q), *q["框"][2:]))
                if (
                    row
                    and row["记录"] in refs
                    and any(u["记录"] == row["记录"] and u["叶"] == k for u in sent)
                ):
                    changes.append(
                        dict(
                            叶=k,
                            宽高=q["框"][2:],
                            范围="自由合同",
                            原="依原轮账",
                            新=row["状态"],
                            记录=row["记录"],
                        )
                    )
            event = dict(
                轮=ix,
                档=prior["档"] if prior else 0,
                树号=c.idx,
                树=c.layout["树"],
                跨度=c.span,
                带厚=ds,
                父框=p["父"]["框"][2:],
                切断=self.group["组间切断"],
                过缝=c.adjacency,
                路过=sum(c.transit.values()),
                分组数=len(p["叶"]),
                分法变动={
                    k: q["框"]
                    for k, q in p["叶"].items()
                    if not old or old["叶"][k]["框"] != q["框"]
                },
                线路变化=p["线路"] if not old or p["线路"] != old["线路"] else [],
                改表=changes,
                失败=fail,
                结果="中断，下一档续问",
            )
            output(d / "回话.json", event)
            record(self.base / "逐轮.jsonl", event)
            history.append(event)

    def search(self):
        a = self.args
        g = self.group
        layouts = (
            self.layouts
            if hasattr(self, "layouts")
            else templates(g, a.seed, a.layouts, a.broad)
        )
        output(self.base / "切割树目录.json", layouts)
        cc = contexts(g, layouts, a.broad)
        if self.first_epoch:
            self.recover_partial(cc)
        print("树数", len(layouts), "跨度合同组", len(cc), flush=True)
        start = monotonic()
        end = start + a.budget
        last = None
        for epoch, (limit, allocation) in enumerate(
            zip(a.seconds, (0.20, 0.34, 1.0)), self.first_epoch
        ):
            deadline = min(end, start + a.budget * allocation)
            skips = defaultdict(set)
            for c in cc:
                c.context_bans.clear()
            while monotonic() < deadline and self.round < a.rounds:
                self.previous = {k: r["状态"] for k, r in self.known.items()}
                best = None
                for i, c in enumerate(cc):
                    hit = c.best(self.known, epoch, 8, skips[i])
                    if hit:
                        score, area, ds, shape = hit
                        rank = (score, i, ds)
                        if best is None or rank < best[0]:
                            best = (rank, c, shape)
                if not best:
                    break
                (_, i, ds), c, shape = best
                p = c.materialize(ds)
                self.round += 1
                d = self.base / f"轮-{self.round:05d}"
                output(d / "提案.json", p)
                output(d / "路由.json", c.routes)
                free = {}
                deltas = []
                failures = []
                # Ask every selected leaf so a failed sibling still enriches the table.
                for k, q in p["叶"].items():
                    if monotonic() >= deadline:
                        failures.append(dict(叶=k, 状态="未调用", 原因="本档到时"))
                        continue
                    row, s = self.free(q, k, d, limit, epoch, deltas)
                    if not s:
                        failures.append(dict(叶=k, 状态=row["状态"], 记录=row["记录"]))
                    else:
                        free[k] = s
                found = None
                if len(free) == len(p["叶"]):
                    found, failures = self.join(p, free, d, limit * 2, epoch, deadline)
                    if not found:
                        skips[i].add(ds)
                        for f in failures:
                            k = f.get("叶")
                            if not k:
                                continue
                            bi = next(j for j, b in enumerate(c.bands) if k in b)
                            c.context_bans.add((k, ds[bi]))
                            deltas.append(
                                dict(
                                    叶=k,
                                    宽高=p["叶"][k]["框"][2:],
                                    范围="本树本跨度本档对格暂避",
                                    新="没结论",
                                    格组回话=f,
                                )
                            )
                        if not failures:
                            raise AssertionError("漏记回话")
                geom = {k: q["框"] for k, q in p["叶"].items()}
                summary = dict(
                    轮=self.round,
                    档=epoch,
                    树号=c.idx,
                    跨度=c.span,
                    带厚=ds,
                    父框=shape,
                    切断=g["组间切断"],
                    过缝=c.adjacency,
                    路过=sum(c.transit.values()),
                    分组数=len(geom),
                    树=c.layout["树"],
                    分法变动={
                        k: v
                        for k, v in geom.items()
                        if not last or v != last["叶"][k]["框"]
                    },
                    线路变化=(
                        p["线路"] if not last or last["线路"] != p["线路"] else []
                    ),
                    改表=deltas,
                    失败=failures,
                    结果="正式零步通过" if found else "未拼成",
                )
                output(d / "回话.json", summary)
                record(self.base / "逐轮.jsonl", summary)
                print(
                    self.round,
                    shape,
                    summary["结果"],
                    [(f.get("叶"), f["状态"]) for f in failures],
                    flush=True,
                )
                if found:
                    output(
                        self.base / "首次.json",
                        dict(轮=self.round, 目录=d.name, 父框=p["父"]["框"]),
                    )
                    return p, found
                last = p
        return None

    def squeeze(self, p, ss):
        a = self.args
        args = SimpleNamespace(
            root=self.root,
            name=self.name,
            branch="基本",
            budget=a.squeeze_budget,
            seconds=a.squeeze_seconds,
            min_seconds=a.min_seconds,
            allow_interval=True,
            adjust=a.adjust,
        )
        ex = Experiment(args)
        if not (ex.base / "接受.jsonl").exists():
            ex.accept(p, ss, "自动切割树首次拼成")
        ex.main()


def cli():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("n", type=int, choices=[18, 24, 44])
    ap.add_argument("mode", choices=["甲", "乙", "丙"])
    ap.add_argument(
        "--root",
        type=external_work,
        default=Path.home() / "zmd-work/runs/分块迭代-树表",
    )
    ap.add_argument(
        "--resume",
        action="store_true",
        help="保留既有搜索轮账，撤回未知和格组暂避，继续问表",
    )
    ap.add_argument(
        "--transfer",
        action="store_true",
        help="允许从较小实物铺直带到新边并重新零步验收",
    )
    ap.add_argument(
        "--pair-locally",
        action="store_true",
        help="先配齐组内可交换口，甲联合优化分组和配对",
    )
    ap.add_argument(
        "--cycle-retry",
        type=external_work,
        help="从已退回的本程序提案追线消去孤环，改配后重合",
    )
    ap.add_argument(
        "--repeat", action="store_true", help="按机数和外口的公因子另生成等高横行切割树"
    )
    ap.add_argument(
        "--regular",
        action="store_true",
        help="保持原成员，只在整行整列的无丁字边树中安排相邻关系",
    )
    ap.add_argument(
        "--quantity-rows",
        action="store_true",
        help="只把数量公因子用于树形，保持原分组，按第一棵网格跳数重新配口",
    )
    ap.add_argument(
        "--only-squeeze",
        action="store_true",
        help="只读本案例首次合格实物，按本批叶台数上限从接受图复挤",
    )
    ap.add_argument("--seed", type=int, default=17)
    ap.add_argument(
        "--broad",
        action="store_true",
        help="按较宽的先验面积排队，精确求解前增加短时原生搜图",
    )
    ap.add_argument("--feedback", type=external_work, help="用上一批的逐轮回话重新分组")
    ap.add_argument("--through-round", type=int, default=80)
    ap.add_argument("--cap", type=int, default=6)
    ap.add_argument("--layouts", type=int, default=12)
    ap.add_argument("--rounds", type=int, default=2400)
    ap.add_argument("--seconds", type=float, nargs=3, default=[5, 14, 35])
    ap.add_argument("--budget", type=float, default=7600)
    ap.add_argument("--squeeze-budget", type=float, default=3900)
    ap.add_argument("--squeeze-seconds", type=float, default=9)
    ap.add_argument("--min-seconds", type=float, default=12)
    ap.add_argument("--adjust", type=int, default=36)
    a = ap.parse_args()
    if not 1 <= a.cap <= 6 or not 1 <= a.layouts or a.rounds <= 0:
        ap.error("叶上限为 1–6，候选树数和轮数须为正")
    if (
        not all(v > 0 for v in a.seconds)
        or a.budget <= 0
        or min(a.squeeze_budget, a.adjust) < 0
    ):
        ap.error("每档时间和搜索预算须为正，挤压预算与调整次数须非负")
    return a


if __name__ == "__main__":
    from fixture_budget import install

    install()
    a = cli()
    if a.only_squeeze:
        base = a.root / f"{a.n}{a.mode}"
        trial = Trial(a.root, base.name, read(base / "分组.json"), a)
        first = base / read(base / "首次.json")["目录"]
        trial.squeeze(read(first / "分法.json"), read(first / "叶见证.json"))
        raise SystemExit(0)
    if a.cycle_retry:
        from salvage import run as retry_cycles

        retry_cycles(a, Trial)
        raise SystemExit(0)
    g = (
        regroup(a.n, a.mode, a.seed, a.cap, a.feedback, a.through_round)
        if a.feedback
        else make(a.n, a.mode, a.seed, a.cap)
    )
    if a.pair_locally or a.feedback:
        from pairing import jointly

        g = jointly(a.n, a.mode, a.seed, g["叶上限"], g)
    layouts = None
    if a.repeat:
        from repeated import generate

        g, layouts = generate(a.n, a.mode, a.seed, a.cap, a.layouts)
    if a.regular or a.quantity_rows:
        from repeated import regular

        layouts = regular(g, a.seed, a.layouts, a.quantity_rows)
        if a.quantity_rows:
            from repeated import rematch

            g = rematch(g, layouts[0])
            layouts = regular(g, a.seed, a.layouts, True)
    trial = Trial(a.root, f"{a.n}{a.mode}", g, a)
    if layouts:
        trial.layouts = layouts
    previous_group = trial.base / "分组.json"
    if previous_group.exists() and read(previous_group) != g:
        raise ValueError("既有成员、配对或种子不同，请选独立批根")
    output(previous_group, g)
    settings = {k: v for k, v in vars(a).items() if k not in ("root", "feedback")}
    sources = {
        p.name: hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(HERE.glob("*.py"))
    }
    record(trial.base / "启动.jsonl", dict(参数=settings, 源码校验=sources))
    first = trial.base / "首次.json"
    if first.exists():
        d = trial.base / read(first)["目录"]
        result = read(d / "分法.json"), read(d / "叶见证.json")
    else:
        prior = list(trial.base.glob("轮-*"))
        if prior:
            if not a.resume:
                raise SystemExit("已有搜索记录。续算加 --resume，另起批次请换目录")
            trial.round = max(int(d.name.split("-")[1]) for d in prior)
            trial.first_epoch = 1 + max(
                (r["档"] for r in trial.known.values()), default=0
            )
        result = trial.search()
    if result and a.squeeze_budget > 0:
        trial.squeeze(*result)
    if not result:
        output(trial.base / "搜索停止.json", dict(轮数=trial.round, 状态="没结论"))
