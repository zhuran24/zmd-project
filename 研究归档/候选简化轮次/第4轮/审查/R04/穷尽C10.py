"""小地上求“某条切线上：至少要过的格边 + 被同一件刚体盖住的列 - 块宽”的最大值。比 C10 正文强（正文只算一件刚体，还取最省的落点），它不超过 0，C10 就一定成立。
两条独立加严：专带关、满载关、桥放开。用法 穷尽C10.py 核数 每题秒数"""
import sys; from pathlib import Path
H0 = Path(__file__).resolve().parent; sys.path[:0] = [str(H0.parents[1] / "00-Claude-检查方案与门禁"), str(H0)]
from 小格 import *; import 独立C10 as M
BIG = 4000
def encode(z):
    m, W, H, G = z.m, z.W, z.H, z.goods; new = lambda lo=-BIG, hi=BIG: m.new_int_var(lo, hi, "")
    def top(xs): v = new(); m.add_max_equality(v, xs); return v
    def low(xs): v = new(); m.add_min_equality(v, xs); return v
    def pos(x): v = new(0); m.add_max_equality(v, [x, 0]); return v
    def up(x): q = new(0); m.add(20 * q >= x); m.add(20 * q <= x + 19); return q
    def some(xs):
        if not xs: return 0
        b = m.new_bool_var(""); m.add_max_equality(b, xs); return b
    eat, make = {g: 0 for g in G}, {g: 0 for g in G}
    for (b, name, kind, x, y, w, h, o), t in zip(z.place, z.load):
        need, mk = RECIPE[name]
        for g, c in need.items(): eat[g] = eat[g] + c * t
        for g, c in mk.items():
            if c == .2: k = m.new_int_var(0, 4, ""); m.add(5 * k == t); make[g] = make[g] + k
            else: make[g] = make[g] + c * t
    def edge(c, s, io): return (c, s) if io == "出" else ((c[0] + STEP[s][0], c[1] + STEP[s][1]), OPP[s])
    over = []
    for a, (lo, hi, t1, t2, span, n) in {"Y": ("上", "下", "左", "右", W, H), "X": ("左", "右", "上", "下", H, W)}.items():
        at = lambda i, j: (i, j) if a == "Y" else (j, i); row = lambda s, j: [at(i, j) for i in range(span)]
        lane = {(s, io): [[z.on[(*edge(c, s, io), g)] for g in G if (*edge(c, s, io), g) in z.on] for c in row(s, j)] for s, j in ((lo, 0), (hi, n - 1)) for io in "进出"}
        P = {k: sum(some(v) for v in ls) for k, ls in lane.items()}; L = 0
        if not (lo in z.墙 or hi in z.墙):
            with_g = lambda s, io, j, g: some([z.on[(*edge(c, s, io), g)] for c in row(s, j) if (*edge(c, s, io), g) in z.on])
            def both(x, y): b = m.new_bool_var(""); m.add_min_equality(b, [x, y]); return b
            way = both(some([both(with_g(lo, "进", 0, g), with_g(hi, "出", n - 1, g)) for g in G]), some([both(with_g(hi, "进", n - 1, g), with_g(lo, "出", 0, g)) for g in G])); q = low([*P.values(), span]); L = new(0, span); m.add(L == q).only_enforce_if(way); m.add(L == 0).only_enforce_if(way.negated())
        f = lambda c, s, io, g: z.f.get((*edge(c, s, io), g), 0)
        for c in range(1, n):
            net = {g: z.过量(lo, "进", g) - z.过量(lo, "出", g) + sum(f(at(0, j) if s == t1 else at(span - 1, j), s, io, g) * (1 if io == "进" else -1) for j in range(c) for s in (t1, t2) for io in "进出") for g in G}
            d, u = up(sum(pos(net[g] - eat[g]) for g in G)), up(sum(pos(-net[g] - make[g]) for g in G)); need = top([d, u, d + u - L]); blk = sum(b * (w if a == "Y" else h) for b, _, _, x, y, w, h, _ in z.place if (y < c < y + h if a == "Y" else x < c < x + w)); over.append(need + blk - span)
    return top(over)
CASES = [(3, 3, "", {"精炼炉:蓝铁块": 0}), (4, 4, "", {"精炼炉:蓝铁块": 0}), (5, 4, "", {"研磨机:致密蓝铁粉末": 0}), (4, 3, "", {"精炼炉:蓝铁块": 1}), (4, 4, "", {"精炼炉:蓝铁块": 1}), (5, 4, "左", {"粉碎机:砂叶粉末": 1}), (4, 5, "", {"粉碎机:荞花粉末": 1}), (5, 5, "", {"精炼炉:钢块": 1}), (7, 4, "", {"研磨机:致密蓝铁粉末": 1}), (7, 4, "上", {"精炼炉:钢块": 2}), (4, 7, "", {"精炼炉:蓝铁块": 2}), (6, 5, "", {"种植机:砂叶": 1}), (4, 8, "右", {"精炼炉:钢块": 2})]
if __name__ == "__main__":
    n, sec = int(sys.argv[1]), float(sys.argv[2])
    for W, H, wall, types in CASES:
        z = 小格(W, H, 墙=wall, 型=types, 供="不管", 专带=False, 满载=False); k = sum(types.values())
        if k: z.m.add(z.台() == k)
        z.m.maximize(encode(z)); s = cp.CpSolver(); s.parameters.max_time_in_seconds, s.parameters.num_workers = sec, n; st = s.status_name(s.solve(z.m)); ok = st in ("OPTIMAL", "FEASIBLE"); r = z.记(s) if ok else None; print(W, H, wall or "无墙", types, "证到最优" if st == "OPTIMAL" else st, "最多超出", s.objective_value if ok else None, "上界", round(s.best_objective_bound, 1), "自核错", len(自核(r)) if r else None, "独立算", M.式(块(r)) if r else None, f"{s.wall_time:.0f}s", flush=True)
