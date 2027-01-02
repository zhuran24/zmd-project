"""C07 常数表独立核。没看对方的枚举和求解代码。桩占 (0,0)～(1,1)，照 [-5,6]²。
机器：碰到供电范围、机身合法；进、出两面各至少有一格能放运输件而且没被别的机身或桩占。写法和对方不同：每格一个“空着”变量，机器选中就要求两面各有一格空着。
对每个表值问两次：能不能再多 1（必须无解）、能不能取到（至少有一种偏移取到）。用法 单桩核表.py 并行 每题线程"""
import sys, time; from collections import defaultdict; from multiprocessing import get_context; from ortools.sat.python import cp_model as cp
FAR = 99; SHAPES = [(3, 3, "纵", 2), (3, 3, "横", 2), (5, 5, "纵", 3), (5, 5, "横", 3), (6, 4, "纵", 3), (4, 6, "横", 3)]    # 纵：口在上下；横：口在左右
def options(body_ok, in_ok, out_ok):
    """body_ok(格)；in_ok(格, 小机?)、out_ok(格)：那格能不能给这台机器送货、收货。"""
    out = []
    for w, h, way, wt in SHAPES:
        for x in range(-5 - w + 1, 7):
            for y in range(-5 - h + 1, 7):
                cells = [(x + a, y + b) for a in range(w) for b in range(h)]
                if any(0 <= a <= 1 and 0 <= b <= 1 for a, b in cells) or not all(map(body_ok, cells)): continue
                one, two = ([(x + a, y - 1) for a in range(w)], [(x + a, y + h) for a in range(w)]) if way == "纵" else ([(x - 1, y + b) for b in range(h)], [(x + w, y + b) for b in range(h)])
                for i, o in ((one, two), (two, one)):
                    I, O = [c for c in i if in_ok(c, wt == 2)], [c for c in o if out_ok(c)]
                    I, O = ([c for c in s if not (0 <= c[0] <= 1 and 0 <= c[1] <= 1)] for s in (I, O))
                    if I and O: out.append((wt, cells, I, O))
    return list({(w, tuple(c), frozenset((tuple(I), tuple(O)))): (w, c, I, O) for w, c, I, O in out}.values())     # 进出对调以后一样的只留一份
def ask(opts, what, least, threads, sec=900):
    m = cp.CpModel(); u = [m.new_bool_var("") for _ in opts]; on = defaultdict(list); free = {}
    for v, (_, cells, *_) in zip(u, opts):
        for c in cells: on[c].append(v)
    for v, (_, _, I, O) in zip(u, opts):
        for s in (I, O): m.add_bool_or([v.negated(), *(free.setdefault(c, m.new_bool_var("")) for c in s)])
    for v, (_, _, I, O) in zip(u, opts):
        for s in (I, O): m.add(v + sum(x for c in s for x in on.get(c, [])) <= len(s))       # 冗余，只为快
    for c in set(on) | set(free): m.add_at_most_one([*on.get(c, []), *([free[c]] if c in free else [])])
    m.add(sum(v if what == "台" else o[0] * v for v, o in zip(u, opts)) >= least); s = cp.CpSolver(); s.parameters.num_workers, s.parameters.max_time_in_seconds = threads, sec; return s.status_name(s.solve(m))
def wall(gx=None, gy=None):
    """左边（上边）死墙，离桩 gx（gy）格。"""
    ok = lambda c: (gx is None or c[0] >= -gx) and (gy is None or c[1] >= -gy); return options(ok, lambda c, s: ok(c), ok)
def land(g, long=False):
    """左边隔 g 格一块深 6 的空地，纵向盖供电范围 12 行（long 时 22 行）。"""
    lo, hi = (-10, 11) if long else (-5, 6); ok = lambda c: not (-g - 6 <= c[0] <= -g - 1 and lo <= c[1] <= hi); return options(ok, lambda c, s: ok(c), ok)
def ore(g, hole, dy, top=False):
    """左墙整列满速矿口。口前那列 x=-g（g=0 时桩就压在这一列上，所以桩不能压着口心）；墙列 x=-g-1。hole 为真时有一格空隙在第 dy 行，口从空隙两边各按 3 格排开；否则口心在 dy+3k。"""
    f = -g; lo = 0 if top else -99
    def centre(y): return ((y - dy) % 3 == 2 if y > dy else (dy - y) % 3 == 2 if y < dy else False) if hole else (y - dy) % 3 == 0
    if f == 0 and (centre(0) or centre(1)): return []
    body = lambda c: c[0] >= f and c[1] >= lo and not (c[0] == f and centre(c[1])); take = lambda c, s: c[0] >= f and c[1] >= lo and (s or not (c[0] == f and centre(c[1]))); give = lambda c: c[0] >= f and c[1] >= lo and not (c[0] == f and centre(c[1])); return options(body, take, give)
JOBS = [("墙", g, None) for g in range(7)] + [("空", g, None) for g in range(7)] + [("空长", g, None) for g in range(7)] + [("角", a, b) for a, b in ((0, 0), (0, 1), (1, 1))] + [("矿无隙", g, d) for g in range(6) for d in range(3)] + [("矿隙", g, d) for g in range(6) for d in range(-12, 13)] + [("矿角", 0, d) for d in range(3)] + [("矿角隙", 0, d) for d in range(0, 13)]     # 顶墙在第 0 行，取货口 3 格一座，所以只有 d 是 3 的倍数才真能排出来；别的 d 多出一格空隙，不在条文里
T = {"墙": ((13, 14, 14, 17, 18, 19, 22), (29, 33, 33, 38, 41, 44, 47)), "空": ((13, 14, 14, 17, 18, 19, 22), (29, 33, 34, 38, 41, 45, 48)), "矿无隙": ((10, 13, 14, 14, 17, 19), (25, 29, 33, 34, 39, 43)), "矿隙": ((11, 13, 14, 15, 18, 19), (27, 31, 33, 36, 40, 43))}; T["空长"] = T["墙"]; C = {(0, 0): (7, 15), (0, 1): (7, 17), (1, 1): (8, 18)}
def run(job):
    kind, g, d = job; t = time.time(); opts = wall(g) if kind == "墙" else land(g) if kind == "空" else land(g, True) if kind == "空长" else wall(g, d) if kind == "角" else ore(g, kind.endswith("隙") and kind != "矿无隙", d, kind.startswith("矿角")); n, w = C[g, d] if kind == "角" else (6, 14) if kind.startswith("矿角") else (T[kind][0][g], T[kind][1][g])
    if not opts: return job, n, w, *['INFEASIBLE'] * 4, 0, 0
    th = THREADS; return job, n, w, ask(opts, "台", n + 1, th), ask(opts, "权", w + 1, th), ask(opts, "台", n, th), ask(opts, "权", w, th), len(opts), time.time() - t
if __name__ == "__main__":
    THREADS = int(sys.argv[2]); hit = defaultdict(lambda: [False, False]); bad = []
    JOBS = [j for j in JOBS if len(sys.argv) < 4 or j[0].startswith(sys.argv[3])]
    with get_context("fork").Pool(int(sys.argv[1])) as p:
        for job, n, w, a, b, c, e, k, s in p.imap_unordered(run, JOBS):
            print(*job, "表", n, w, "再多1台", a, "再多1权", b, "取到台", c, "取到权", e, "摆法", k, f"{s:.0f}s", flush=True); hit[job[:2]][0] |= c in ("OPTIMAL", "FEASIBLE"); hit[job[:2]][1] |= e in ("OPTIMAL", "FEASIBLE")
            if a != "INFEASIBLE" or b != "INFEASIBLE": bad.append((job, a, b))
    print("超表或没定论", bad); print("没取到的表值", [(k, v) for k, v in hit.items() if not all(v)])
