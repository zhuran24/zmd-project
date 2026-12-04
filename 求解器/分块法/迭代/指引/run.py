"""在原循环的候选检查、分法下发和轮账三个接口上附加指引与协商。"""

import argparse
from collections import defaultdict
import hashlib
from pathlib import Path
import sys
import time
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import loop
from contracts import cases, geometry_class, key, normalized, output, read
from proofs import variants
from guide import Guide, features, THRESHOLDS
from align import Align
from covers import RankedCovers


def catalog():
    for name, q in cases():
        yield name, q
        if name == "乙26x36":
            yield "乙30x36", dict(q, 框=[0, 0, 30, 36])


class GuidedLoop(loop.Loop):
    def __init__(self, args, work, options):
        super().__init__(args, work)
        args.guide, args.coord = options.guide, options.coord
        if getattr(args, "case", None) == "乙30x36" and not args.opening:
            args.wide_opening = {"砂叶整圈种植": ["砂叶种子", 40]}
        args.h2, args.align_tries = options.h2, options.align_tries
        if args.coord == "C1":
            # 上层产生最初的格位仍然沿用 packed；协商后的发送合同可有间隔。
            args.upper_slots = args.slots
            if args.slots != "packed":
                raise ValueError("本实验 C1 以 packed 初始提案起步")
            args.slots = "协商"
        self.active = {}
        self.books = {}
        self.hints = {}
        self.issued = {}
        self.proposed = {}
        self.prepared = {}
        self.extra_cuts = defaultdict(list)
        output(
            work / "指引源码校验.json",
            {
                p.name: hashlib.sha256(p.read_bytes()).hexdigest()
                for p in sorted(HERE.glob("*.py"))
            },
        )

    def constrain(self, model, rs, soft, whole):
        node = next(reversed(self.active))
        self.books[node] = (soft, whole)
        hint = self.hints.pop((node, rs), None)
        if hint is not None:
            for idx, value in enumerate(hint):
                model.m.add_hint(model.m.get_int_var_from_proto_index(idx), value)
        super().constrain(model, rs, soft, whole)
        model.guide = Guide(model, self.a.guide, self.a.h2)
        model.round_whole = whole

    def check_candidate(self, model, candidate, node, k, pack_seconds):
        # C1 尚未选实际格位；算术分离只可用定边下界。原模型产出的
        # 具体格仅用于表达邻接边段和父题已定口，随后重新协商。
        coarse = (
            [normalized(q, True) for q in candidate]
            if self.a.coord == "C1"
            else candidate
        )
        result = super().check_candidate(model, coarse, node, k, pack_seconds)
        if result == loop.YES:
            if self.a.coord == "C1":
                self.proposed[node] = (model.p, candidate, model.rs, model.round_whole)
            if self.a.guide != "U0":
                fs = [features(q) for q in candidate]
                ratio = min((s / m for m, s, _ in fs if m), default=None)
                cross = sum(
                    sum(r["向"] == "进" for r in q["过界带"]) for q in candidate
                )
                cross -= sum(r["向"] == "进" for r in model.p["过界带"])
                self.event(
                    "指引取值",
                    节点=node,
                    公共边条数=cross,
                    最低余格比=ratio,
                    达到档数=sum(
                        all(100 * s >= t * m for m, s, _ in fs if m) for t in THRESHOLDS
                    ),
                )
        return result

    def learn_trial(self, node, number, i, q, result):
        cq = normalized(result.get("割题", q))
        fixed = sum("格" in r for r in cq["过界带"])
        scope = (
            "定边"
            if not fixed
            else ("定格" if fixed == len(cq["过界带"]) else "部分格")
        )
        digest = key([scope, cq])
        bucket = self.proofs.setdefault(tuple(q["框"]), {})
        if digest in bucket:
            return
        cut = dict(
            题=cq,
            范围=scope,
            依据=result["依据"],
            类别="证明",
            证据文件=result.get("文件"),
            局部格位组合上界=variants(cq),
        )
        bucket[digest] = cut
        self.translations.setdefault(geometry_class(q["框"]), {})[digest] = cut
        self.extra_cuts[node, number].append(
            dict(序=i, 题号=digest, 来源="协商试题", **cut)
        )

    def drive(self, p, depth, limit, movable=False, factory=False):
        if depth == 0 and hasattr(self.a, "wide_opening"):
            self.a.opening = self.a.wide_opening
        node = self.node + 1
        self.active[node] = (depth, limit)
        try:
            if self.a.guide == "U0":
                r = super().compute(p, depth, limit, movable, factory)
            else:
                with patch.object(
                    loop, "Covers", lambda *params: RankedCovers(self, *params)
                ):
                    r = super().compute(p, depth, limit, movable, factory)
        finally:
            self.active.pop(node)
            self.books.pop(node, None)
            self.issued.pop(node, None)
            for item in [i for i in self.hints if i[0] == node]:
                self.hints.pop(item)
        if self.a.coord == "C1":
            r["实测节点"] = node
        return r

    def compute(self, p, depth, limit, movable=False, factory=False):
        if id(p) in self.prepared:
            return self.prepared.pop(id(p))[1].copy()
        return self.drive(p, depth, limit, movable, factory)

    def event(self, kind, **row):
        if kind == "子块结果" and "实测节点" in row:
            row["子节点"] = row["实测节点"]
        if kind == "分法":
            self.issued[row["节点"]] = row["轮"]
        super().event(kind, **row)
        if kind == "分法" and self.a.coord == "C1":
            node, number = row["节点"], row["轮"]
            parent, children, rects, whole = self.proposed.pop(node)
            depth, limit = self.active[node]
            dest = self.work / row["文件"]
            blind = children.copy()
            output(dest.with_name("上层原格.json"), blind)
            align = Align(self, parent, children, node, depth, number, limit)
            end = self.deadline
            if depth == 0:
                # 给原循环留出收取已算完子题及写轮账的时间。
                self.deadline -= min(3, max(0, end - time.monotonic()))
            try:
                results = align.run()
            finally:
                self.deadline = end
            if align.attempts and any(r["状态"] != loop.YES for r in results):
                reason = "相邻块有限次协商未拼成"
                whole.append((rects, blind, reason))
                self.extra_cuts[node, number].append(
                    dict(类别="暂用", 范围="整张分法", 依据=reason)
                )
            output(dest, children)
            for q, r, loose in zip(children, results, align.free):
                if "实测节点" not in r and "实测节点" in loose:
                    r = dict(r, 实测节点=loose["实测节点"])
                self.prepared[id(q)] = ((node, number), r)

    def record(self, node, depth, number, rd, rows, cuts, start):
        for row in rows:
            if "实测节点" in row:
                row["子节点"] = row["实测节点"]
        for ident in [
            k for k, (parent, _) in self.prepared.items() if parent == (node, number)
        ]:
            self.prepared.pop(ident)
        cuts.extend(self.extra_cuts.pop((node, number), []))
        super().record(node, depth, number, rd, rows, cuts, start)


def main():
    ap = argparse.ArgumentParser(add_help=False)
    ap.add_argument("--guide", choices=["U0", "U1", "U2", "U3"], default="U0")
    ap.add_argument("--coord", choices=["C0", "C1"], default="C0")
    ap.add_argument("--h2", action="store_true")
    ap.add_argument("--align-tries", type=int, default=4)
    options, other = ap.parse_known_args()
    if options.align_tries < 1:
        ap.error("--align-tries 须至少为 1")
    default_runs = Path.home() / "zmd-work/runs/分块迭代-指引/单题"
    with patch.object(loop, "ROOT", default_runs), patch.object(
        loop, "cases", catalog
    ), patch.object(loop, "Loop", lambda a, w: GuidedLoop(a, w, options)), patch.object(
        sys, "argv", [sys.argv[0], *other]
    ):
        loop.main()


if __name__ == "__main__":
    main()
