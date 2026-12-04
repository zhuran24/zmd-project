"""在同一上层时间片内比较尚未发过的矩形覆盖。已公布的编号永不换位。"""

import time
from geometry_master import Covers
from master import Master, cp
from policy import max_descendant


class RankedCovers(Covers):
    def __init__(self, engine, parent, n, threshold, movable, complete):
        super().__init__(parent, n, threshold, movable, complete)
        self.engine = engine
        self.node = engine.node
        self.parent = parent
        self.movable = movable
        self.published = -1

    def get(self, index, deadline):
        first = super().get(index, deadline)
        if first is None or index <= self.published:
            return first
        self.published = index
        # 在未编号的目录后缀取前三张。保留时间给胜者原模型、装箱和算术分离。
        shortlist = self.items[index : index + 3]
        e, args = self.engine, self.engine.a
        if len(shortlist) < 2:
            return first
        begin = time.monotonic()
        end = begin + 0.45 * max(0, deadline - begin)
        ranked = []
        soft, whole = e.books.get(self.node, ({}, []))
        for j, rs in enumerate(shortlist):
            if time.monotonic() >= end:
                break
            depth, limit = e.active[self.node]
            model = Master(
                self.parent,
                rs,
                self.movable,
                max_descendant(self.parent, args),
                args.cap,
                args.slots,
                args.one_way_tag,
                depth == 0 and args.spread_outer,
            )
            size = len(model.m.proto.variables)
            e.constrain(model, rs, soft, whole)
            s = cp.CpSolver()
            left = end - time.monotonic()
            if left <= 0:
                break
            s.parameters.num_workers = args.workers
            s.parameters.max_time_in_seconds = min(
                args.upper_seconds * max(1, limit / args.seconds),
                left / (len(shortlist) - j),
            )
            s.parameters.random_seed = args.seed + e.issued.get(self.node, 0)
            st = s.solve(model.m)
            if st == cp.MODEL_INVALID:
                raise ValueError(model.m.validate())
            if st not in (cp.OPTIMAL, cp.FEASIBLE):
                continue
            lanes = s.value(model.guide.seams)
            rung = sum(s.value(v) for v in model.guide.rungs)
            score = (
                (lanes,)
                if args.guide == "U1"
                else ((-rung,) if args.guide == "U2" else (lanes, -rung))
            )
            hint = list(s.response_proto.solution)[:size]
            ranked.append((score, j, hint))
        if ranked:
            _, j, hint = min(ranked, key=lambda item: item[:2])
            self.items[index], self.items[index + j] = (
                self.items[index + j],
                self.items[index],
            )
            e.hints[self.node, self.items[index]] = hint
        e.event(
            "覆盖比选",
            节点=self.node,
            起始编号=index,
            候选=shortlist,
            有解得分=[[j, list(score)] for score, j, _ in ranked],
            选用=self.items[index],
            耗秒=round(time.monotonic() - begin, 4),
        )
        return self.items[index]
