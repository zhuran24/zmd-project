"""C20 只留占格和供电（双轨那半再加“每面口前至少一格空、不许直顶”），问放得下放不下。比正式规则宽，放不下才算证到。
一、单轨：随机窄条、空地、贴墙取货口，随机台数，凡 C20 判死的都问。二、双轨：宽 10，四台问高 13，六台问高 18。用法 撞C20.py 进程 题数 种子"""
import sys, random; from collections import Counter, defaultdict; from multiprocessing import get_context; from pathlib import Path; from ortools.sat.python import cp_model as cp
sys.path.insert(0, str(Path(__file__).parent)); import 独立C20 as C; SH = {3: [(3, 3)], 5: [(5, 5)], 4: [(6, 4), (4, 6)]}
def fit(W, H, no, want, poles, face=False, sec=60, threads=1, seed=0):
    """want = {3: 台, 5: 台, 4: 台}；poles 可用桩位。face：每台两对边口前各至少一格空地、且不许贴框边。"""
    m = cp.CpModel(); at = defaultdict(list); M = []; P = {p: m.new_bool_var("") for p in poles}
    for kind, n in want.items():
        mine = []
        for w, h in SH[kind]:
            for x in range(W - w + 1):
                for y in range(H - h + 1):
                    cs = [(x + i, y + j) for i in range(w) for j in range(h)]
                    if no & set(cs): continue
                    for up in ((1, 0) if face and w == h else (int(w >= h),)):
                        if face and (up and (y == 0 or y + h == H) or not up and (x == 0 or x + w == W)): continue
                        v = m.new_bool_var(""); mine.append(v); M.append((v, x, y, w, h, up)); [at[c].append(v) for c in cs]
        m.add(sum(mine) == n)
    for (x, y), v in P.items(): [at[x + i, y + j].append(v) for i in (0, 1) for j in (0, 1)]
    for c, vs in at.items(): m.add_at_most_one(vs)
    for v, x, y, w, h, up in M:
        m.add_bool_or([v.negated(), *(b for (p, q), b in P.items() if p - 5 < x + w and x < p + 7 and q - 5 < y + h and y < q + 7)])
        if face:
            for side in ([[(x + i, y - 1) for i in range(w)], [(x + i, y + h) for i in range(w)]] if up else [[(x - 1, y + i) for i in range(h)], [(x + w, y + i) for i in range(h)]]): side = [c for c in side if c not in no]; m.add(sum(1 - sum(at[c]) for c in side) >= 1).only_enforce_if(v)
    s = cp.CpSolver(); s.parameters.num_workers, s.parameters.max_time_in_seconds, s.parameters.random_seed = threads, sec, seed; return s.status_name(s.solve(m))
def rail(seed):
    g = random.Random(seed); W, H = g.randint(3, 8), g.randint(4, 26); wall = {"左": g.random() < .5, "下": g.random() < .5, "上": g.random() < .5, "右": g.random() < .5}; res, mand = set(), []
    for _ in range(g.choice((0, 0, 1, 2))): a, b = g.choice(((W, g.randint(1, 3)), (g.randint(1, 2), H), (1, 1), (2, 2))); x, y = g.choice((0, W - a)), g.choice((0, H - b)); res |= {(x + i, y + j) for i in range(a) for j in range(b)}
    if wall["左"] and g.random() < .6: y = g.randint(0, 2); mand += [("左", y + 3 * i, g.choice((20, 20, 0))) for i in range((H - y) // 3) if g.random() < .9]
    if wall["下"] and g.random() < .6: x = g.randint(0, 2); mand += [("下", x + 3 * i, g.choice((20, 0))) for i in range((W - x) // 3)]
    body = {(0, st + i) for s, st, _ in mand if s == "左" for i in range(3)} | {(st + i, H - 1) for s, st, _ in mand if s == "下" for i in range(3)}; fr = {(1, st + 1) for s, st, v in mand if s == "左" and v} | {(st + 1, H - 2) for s, st, v in mand if s == "下" and v}
    if body & res or fr & res or fr & body or len({c for s, st, _ in mand for c in ([(0, st + i) for i in range(3)] if s == "左" else [(st + i, H - 1) for i in range(3)])}) < 3 * len(mand): return "不成题", None
    area = W * H - len(res | body | fr); S, M, L = g.randint(0, 6), g.randint(0, 4), g.randint(0, 3)
    if not S + M + L or 9 * S + 25 * M + 24 * L > area: return "面积就不够", None
    v = C.both(W, H, wall, res, {}, [({}, {})] * S, [({}, {})] * M, L, 0, True, set(), mand, [], True, True).get("C20_单轨自供多桩跨度界")
    if v is None: return "不适用", None
    if v > 0: return "余量大于 0，没问", None
    no = res | body | fr; P = [(x, y) for x in range(W - 1) for y in range(H - 1) if not {(x, y), (x + 1, y), (x, y + 1), (x + 1, y + 1)} & no]; r = fit(W, H, no, {3: S, 5: M, 4: L}, P); return f"{'判死' if v < 0 else '正好取等'}→{r}", (seed, W, H, wall, sorted(res), mand, S, M, L, v)
if __name__ == "__main__":
    n, N, s0 = map(int, sys.argv[1:4]); T, ex = Counter(), []
    for M, H in ((4, 11), (4, 12), (4, 13), (4, 14), (6, 17), (6, 18), (6, 19)):
        P = [(x, y) for x in range(-7, 9) for y in range(0, H + 6) if not (0 <= x + 1 and 0 <= y < H and x > 8)]; print("双轨 宽 10 高", H, "台", M, "上、右封死，左、下可借：", fit(10, H, set(), {5: M}, P, True, 300, n), flush=True)
    with get_context("fork").Pool(n) as p:
        for k, info in p.imap_unordered(rail, range(s0, s0 + N), chunksize=16):
            T[k] += 1
            if k.startswith("判死→") and not k.endswith("INFEASIBLE") and len(ex) < 4: ex.append((k, info))
    print(dict(T)); [print("可疑", e) for e in ex]
