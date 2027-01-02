"""不用 C20 的任何一句，另证花田几道题。模型比正式规则宽，证到无解就是真无解：
- 留：机身不叠、桩占格和照射、每台机器四种朝向、每种货单独守恒、带子只走空格、两台机器的口不许直接对接、外口按每边总量。
- 放：不同的货互不抢格、不抢带（各走各的），同一格随便交叉，外口位置和条数不管。每种货单独看是普通单货流，量和容量都是 10 的倍数，所以按 10 取整不丢解。
用法 花田另证.py 线程 秒"""
import sys, pickle, time; from collections import Counter, defaultdict; from pathlib import Path; from ortools.sat.python import cp_model as cp
B = Path(__file__).resolve().parents[2]; sys.dont_write_bytecode = True; sys.path.insert(0, str(B / "00-Claude-检查方案与门禁")); from 小格 import RECIPE, SIZE
import ortools; ROT = {"上": (0, -1), "下": (0, 1), "左": (-1, 0), "右": (1, 0)}; OPP = {"上": "下", "下": "上", "左": "右", "右": "左"}
SPEC = {"荞花整圈种植": (5, {"荞花种子": 2}, {"荞花": 2}), "荞花满载采种": (5, {"荞花": 2}, {"荞花种子": 4}), "荞花满载粉碎": (3, {"荞花": 2}, {"荞花粉末": 4})}
def solve(W, H, num, pins, power, walls, n, sec, seed=0):
    m = cp.CpModel(); at = defaultdict(list); M = []; goods = {g for r in num for d in SPEC[r][1:] for g in d} | {g for _, _, g, _ in pins}
    for r, k in num.items():
        z, a, b = SPEC[r]; mine = []
        for x in range(W - z + 1):
            for y in range(H - z + 1):
                for face in ROT: v = m.new_bool_var(""); mine.append(v); M.append((v, r, x, y, z, face)); [at[x + i, y + j].append(v) for i in range(z) for j in range(z)]
        m.add(sum(mine) == k)
    inside = [(x, y) for x in range(W - 1) for y in range(H - 1)]; out = [] if power != "借" else [(x, y) for x in range(-7, W + 6) for y in range(-7, H + 6) if (x + 1 < 0 or x >= W or y + 1 < 0 or y >= H) and not ("左" in walls and x < 0) and not ("右" in walls and x + 1 >= W) and not ("上" in walls and y < 0) and not ("下" in walls and y + 1 >= H)]
    P = {p: m.new_bool_var("") for p in inside + out} if power != "不看" else {}
    for (x, y), v in P.items(): [at[x + i, y + j].append(v) for i in (0, 1) for j in (0, 1)]
    free = {}
    for c in [(x, y) for x in range(W) for y in range(H)]: free[c] = m.new_bool_var(""); m.add(sum(at[c]) + free[c] == 1)
    if P: [m.add_bool_or([v.negated(), *(b for (p, q), b in P.items() if p - 5 < x + z and x < p + 7 and q - 5 < y + z and y < q + 7)]) for v, r, x, y, z, f in M]
    edge = {s: {(x, y) for x, y in free if not (0 <= x + d[0] < W and 0 <= y + d[1] < H)} for s, d in ROT.items()}; tot = Counter()
    for s, io, g, v in pins: tot[s, io, g] += v // 10
    for g in goods:
        f = {(c, s): m.new_int_var(0, 2, "") for c in free for s, d in ROT.items() if (c[0] + d[0], c[1] + d[1]) in free}; net = defaultdict(list); drop = defaultdict(list)
        for (c, s), v in f.items(): d = (c[0] + ROT[s][0], c[1] + ROT[s][1]); m.add(v <= 2 * free[c]); m.add(v <= 2 * free[d]); net[c].append(-v); net[d].append(v)
        for s in ROT:
            for io in "进出":
                t = tot[s, io, g]; vs = []
                for c in edge[s]:
                    if t: v = m.new_int_var(0, 2 * len([1]), ""); m.add(v <= 2 * free[c]); net[c].append(v if io == "进" else -v); vs.append(v)
                if t: drop[s, io] += vs
        for v, r, x, y, z, face in M:                                            # face = 出货朝向，进货在对边
            for io, amt, s in (("出", SPEC[r][2].get(g, 0), face), ("进", SPEC[r][1].get(g, 0), OPP[face])):
                if not amt: continue
                d = ROT[s]; row = [(x + i, y if s == "上" else y + z - 1) for i in range(z)] if s in "上下" else [(x if s == "左" else x + z - 1, y + i) for i in range(z)]; take = []
                for c in row:
                    o = (c[0] + d[0], c[1] + d[1]); u = m.new_int_var(0, 2, ""); m.add(u <= 2 * v)
                    if o in free: m.add(u <= 2 * free[o]); net[o].append(u if io == "出" else -u); take.append(u)
                    elif tot[s, io, g]: drop[s, io].append(u); take.append(u)     # 贴着开放边，直接顶到框外
                m.add(sum(take) == amt * v)
        for c in free: m.add(sum(net[c]) == 0)
        for s in ROT:
            for io in "进出":
                if tot[s, io, g]: m.add(sum(drop[s, io]) == tot[s, io, g])
    q = cp.CpSolver(); q.parameters.num_workers, q.parameters.max_time_in_seconds, q.parameters.random_seed = n, sec, seed; t = time.time(); r = q.status_name(q.solve(m)); pic = ""
    if r in ("OPTIMAL", "FEASIBLE"):
        G = [["."] * W for _ in range(H)]
        for v, k, x, y, z, face in M:
            if q.value(v): [G[y + j].__setitem__(x + i, {"荞花整圈种植": "种", "荞花满载采种": "采", "荞花满载粉碎": "粉"}[k]) for i in range(z) for j in range(z)]
        for (x, y), v in P.items():
            if q.value(v): [G[y + j].__setitem__(x + i, "电") for i in (0, 1) for j in (0, 1) if 0 <= x + i < W and 0 <= y + j < H]
        pic = "\n" + "\n".join("".join(l) for l in G)
    return r, round(time.time() - t, 1), pic
if __name__ == "__main__":
    n, sec = int(sys.argv[1]), float(sys.argv[2]); print("ortools", ortools.__version__, flush=True); D = {d["号"]: d for d in pickle.load(open(B / "00-Claude-检查方案与门禁/底账/死题.pkl", "rb"))}
    def go(name, want, H=None, power=None, seed=0):
        d = D[name]; X, Y = d["xy"]; walls = {s for s, t in (("左", X == 0), ("上", Y == 0), ("右", X + d["W"] == 70), ("下", Y + d["H"] == 70)) if t}; pins = [p[:4] for p in d["过"]]; pw = power or {"self_contained": "自", "relaxed_shared_pool": "借", "relaxed_ignore": "不看"}[d["供电"]]
        r, t, pic = solve(d["W"], H or d["H"], d["规格"], pins, pw, walls, n, sec, seed); print(f"{name} 高 {H or d['H']} 供电 {pw} 种子 {seed}｜应为 {want}｜{r} {t} 秒{pic}", flush=True)
    go("花田 左移两列 可借桩", "有解（有实图）"); go("花田 原位 不看电", "有解（有实图）"); go("花田 左移两列 自供", "有解（C20 说高 19 打得通）", 19)
    go("花田 原位 自供", "无解（A5 另有证明）"); go("花田 左移两列 自供", "待证"); go("花田 左移两列 自供", "待证", None, None, 7); go("花田 左移两列 自供", "待证", 17)
