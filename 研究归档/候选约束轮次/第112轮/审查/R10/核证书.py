"""C18 的证书另写一遍核算。只认题面和价格场，不用候选脚本的任何函数：地租直接切块相加，端口面用按公约数分份的小规划，固定口用指派，背包按价从高到低装。
许可放到最宽：直顶一律许，口位禁令一律不理。这样判死只靠条文，不靠求解器自己加的规矩。另算三档：不封顶（M=20）、闭厂、开放。
用法 核证书.py 进程"""
import sys, json, gzip, pickle; from math import gcd; from collections import Counter, defaultdict; from multiprocessing import get_context; from pathlib import Path; import numpy as np; from scipy.optimize import linear_sum_assignment
RUN = Path("~/zmd-work/runs"); sys.path[:0] = ["~/zmd-work/约束与任务制-20261230/求解器/分块法"]
from blocks.catalog import SPECS, ORES, size; from blocks.contract import BlockContract
S = "上右下左"; DX = {"上": (0, -1), "右": (1, 0), "下": (0, 1), "左": (-1, 0)}; OP = dict(zip("上右下左", "下左上右")); BIG = 10**15
def panel(cost, need):
    """cost[g] 形状 (..., 口数)；每口一共 20，每种货 need[g]。按公约数分份，一个口一个口地加。"""
    need = [(g, n) for g, n in enumerate(need) if n]
    if not need: return 0
    d = 20
    for _, n in need: d = gcd(d, n)
    cap = 20 // d; size_ = [n // d for _, n in need]; shape = cost[0].shape[:-1]; best = {(0,) * len(need): np.zeros(shape, dtype=np.int64)}
    loads = [()]
    for _ in need: loads = [a + (b,) for a in loads for b in range(cap + 1) if sum(a) + b <= cap]
    for p in range(cost[0].shape[-1]):
        new = {}
        for st, v in best.items():
            for ld in loads:
                t = tuple(a + b for a, b in zip(st, ld))
                if any(a > b for a, b in zip(t, size_)): continue
                z = v
                for (g, _), b in zip(need, ld):
                    if b: z = z + np.where(cost[g][..., p] >= BIG, BIG, cost[g][..., p] * b * d)
                new[t] = np.minimum(new[t], z) if t in new else z
        best = new
    return np.minimum(best.get(tuple(size_), np.full(shape, BIG)), BIG)
def knap(dv, M):
    """dv (..., 货)，每种最多 M[g]，合计 20"""
    o = np.argsort(-dv, axis=-1, kind="stable"); v = np.maximum(0, np.take_along_axis(dv, o, -1)); left = np.full(dv.shape[:-1], 20, dtype=np.int64); tot = np.zeros(dv.shape[:-1], dtype=np.int64)
    for i in range(dv.shape[-1]): take = np.minimum(left, M[o[..., i]]); tot += take * v[..., i]; left = left - take
    return tot
def check(q, I, O, h, goods, scale):
    f = q.frame; W, H = f.w, f.h; n = len(goods); gi = {g: i for i, g in enumerate(goods)}; U, V = (np.rint(np.asarray(a, dtype=float).reshape(W, H, 4, n) * scale).astype(np.int64) if scale != 1 else np.asarray(a, dtype=np.int64).reshape(W, H, 4, n).copy() for a in (I, O)); R = np.maximum(0, np.rint(np.asarray(h, dtype=float).reshape(W, H) * scale).astype(np.int64) if scale != 1 else np.asarray(h, dtype=np.int64).reshape(W, H).copy()) * 20
    ok = np.ones((W, H), bool); inside = lambda c: 0 <= c[0] < W and 0 <= c[1] < H; loc = lambda c: (c[0] - f.x, c[1] - f.y)
    def block(cs): [ok.__setitem__(loc(c), False) for c in cs if inside(loc(c))]
    for r in q.reserves: block(r.cells())
    for x, y in q.power.fixed: block((x + a, y + b) for a in (0, 1) for b in (0, 1))
    must = set(); full = sum(c for _, c in q.quota) == len(q.walls) if q.quota is not None else False; mouths = []
    for w in q.walls:
        block(w.rect(q.root).cells()); fr = w.front(q.root); d = DX[w.side]; c = loc((fr[0] + d[0], fr[1] + d[1])); mouths.append((c, OP[w.side], w.ore))
        if (full or w.ore) and inside(loc(fr)): must.add(loc(fr))
    cin, cout = [], []
    if q.core:
        x0, y0 = loc(q.core.xy); block((q.core.xy[0] + a, q.core.xy[1] + b) for a in range(9) for b in range(9))
        line = {"上": [(x0 + i, y0) for i in range(9)], "下": [(x0 + i, y0 + 8) for i in range(9)], "左": [(x0, y0 + i) for i in range(9)], "右": [(x0 + 8, y0 + i) for i in range(9)]}
        for s in S: (cout if s in q.core.axis else cin).extend((line[s][i], s) for i in ((1, 4, 7) if s in q.core.axis else range(1, 8)))
        if sum(o.count for o in q.core.outputs) == 6: must |= {c for p, s in cout for c in [(p[0] + DX[s][0], p[1] + DX[s][1])] if inside(c)}
    R[~ok] = 0
    for a, s in enumerate(S):                      # 相邻两格：离开价不高过进入价
        dx, dy = DX[s]
        for x in range(W):
            for y in range(H):
                c = x + dx, y + dy
                if inside(c) and ok[x, y] and ok[c]: b = (a + 2) % 4; bad = V[x, y, a] > U[c][b]; mid = (V[x, y, a] + U[c][b]) // 2; V[x, y, a] = np.where(bad, mid, V[x, y, a]); U[c[0], c[1], b] = np.where(bad, mid, U[c][b])
    openside = [s for s, w in zip("左上右下", (f.x == 0, f.y == 0, f.x + W == q.root[0], f.y + H == q.root[1])) if not w]; pins = [p for p in q.pins if p.rate > 0]; at = defaultdict(dict)
    for p in pins:
        for z in range(p.window[0], p.window[1] + 1): at[(*loc(f.cell(p.side, z)), p.side, p.io, p.item)][p.id] = p.rate
    F = {}
    def front(io, s, g):
        """刚体格 c 朝 s 的口收／发 g 的单价"""
        if (io, s, g) not in F:
            z = np.full((W, H), BIG, dtype=np.int64); a, b = S.index(s), (S.index(s) + 2) % 4; i = gi[g]
            for x in range(W):
                for y in range(H):
                    c = x + DX[s][0], y + DX[s][1]
                    if inside(c): z[x, y] = (U[c[0], c[1], b, i] if io == "出" else -V[c[0], c[1], b, i]) if ok[c] else BIG
                    elif s in openside and at.get((x, y, s, io, g)): z[x, y] = V[x, y, a, i] if io == "出" else -U[x, y, a, i]
            F[io, s, g] = z
        return F[io, s, g]
    solid = {(*c, s, "出") for c, s, _ in mouths} | {(*c, s, "出") for c, s in cout} | {(*c, s, "进") for c, s in cin}; ext = 0
    for p in pins:
        a, i = S.index(p.side), gi[p.item]; opts = [(U[c][a, i] if p.io == "进" else -V[c][a, i]) for z in range(p.window[0], p.window[1] + 1) for c in [loc(f.cell(p.side, z))] if ok[c] or (*c, p.side, p.io) in solid]; ext += p.rate * int(min(opts))
    def assign(rows):
        if not rows: return 0
        a = np.array(rows, dtype=float); i, j = linear_sum_assignment(np.where(a >= BIG, 1e18, a)); return sum(int(rows[x][y]) for x, y in zip(i, j))
    fix = 0
    if q.quota is not None: fix += assign([[min(BIG, 20 * int(front("出", s, g)[c])) if inside(c) else BIG for c, s, _ in mouths] for g, k in q.quota for _ in range(k)])
    else: fix += sum(20 * int(front("出", s, g)[c]) for c, s, g in mouths if g)
    if q.core:
        fix += assign([[min(BIG, 20 * int(front("出", s, o.ore)[c])) if o.side in (None, s) else BIG for c, s in cout] for o in q.core.outputs for _ in range(o.count)]); need = Counter()
        for o in q.core.inputs: need[o.item] += o.rate
        if need: gs = sorted(need); fix += int(panel([np.array([[int(front("进", s, g)[c]) for c, s in cin]]) for g in gs], [need[g] for g in gs])[0])
    land = ok.copy()
    for c in must: land[c] = False
    pref = np.zeros((W + 1, H + 1), dtype=np.int64); bad = pref.copy(); pref[1:, 1:] = R.cumsum(0).cumsum(1); bad[1:, 1:] = (~land).astype(np.int64).cumsum(0).cumsum(1); box = lambda P, w, hh: P[w:, hh:] - P[:-w, hh:] - P[w:, :-hh] + P[:-w, :-hh]
    units = [(SPECS[s]["机型"], size(s), c, [(g, r) for g, r, *_ in SPECS[s]["进货"]], [(g, r) for g, r, *_ in SPECS[s]["出货"]]) for s, c in q.specs if c] + [("箱", (3, 3), 1, [(b.item, sum(b.rates))], []) for b in q.boxes]; pay = area = 0; sup = Counter()
    for kind, (a, b), c, inn, out in units:
        area += a * b * c; best = BIG
        for g, r in out: sup[g] += r * c
        for o in S:
            w, hh = (a, b) if a == b else (6, 4) if o in "上下" else (4, 6)
            if w > W or hh > H: continue
            tot = box(pref, w, hh) + np.where(box(bad, w, hh) > 0, BIG, 0); nx, ny = tot.shape
            for s, io, want in ((OP[o], "进", inn), (o, "出", out)):
                if not want: continue
                pts = [(i, 0 if s == "上" else hh - 1) for i in range(w)] if s in "上下" else [(0 if s == "左" else w - 1, i) for i in range(hh)]; z = panel([np.stack([front(io, s, g)[x:x + nx, y:y + ny] for x, y in pts], -1) for g, _ in want], [r for _, r in want])
                if s in openside:                      # 整面贴着开放边：这些货全得从这几格过界，够不着这么多的位置不许
                    for p in range(ny if s in "左右" else nx):
                        px, py = (0 if s == "左" else nx - 1, p) if s in "左右" else (p, 0 if s == "上" else ny - 1)
                        if any(sum({k: v for a, b in pts for k, v in at.get((a + px, b + py, s, io, g), {}).items()}.values()) < r for g, r in want): z[px, py] = BIG
                tot = tot + z
            best = min(best, int(tot.min()))
        if best >= BIG: return dict(死="放不下 " + kind)
        pay += best * c
    for p in pins: sup[p.item] += p.rate if p.io == "进" else 0
    for g, c in (q.quota if q.quota is not None else [(w.ore, 1) for w in q.walls if w.ore]): sup[g] += 20 * c
    for o in (q.core.outputs if q.core else ()): sup[o.ore] += 20 * o.count
    free = int(ok.sum()); room = free - area; out = {"可供": room, "地": free}
    for name, M in (("不封顶", np.full(n, 20)), ("封顶", np.array([min(20, sup[g]) if sup[g] else 20 for g in goods]))):
        M = M.astype(np.int64); ax = {(a, b): knap(U[:, :, S.index(a)] - V[:, :, S.index(b)], M) for a, b in ("上下", "下上", "左右", "右左")}; flat = knap(np.max([U[:, :, i] - V[:, :, j] for i in range(4) for j in range(4) if i != j], axis=0), M); one = np.maximum(flat, np.maximum(ax["左", "右"], ax["右", "左"]) + np.maximum(ax["上", "下"], ax["下", "上"])); w = np.sort(np.maximum(0, one - R)[ok])[::-1]; E = 0
        act = Counter((p.side, p.io) for p in pins); rows = [y for y in range(H) if ok[:, y].all()]; cols = [x for x in range(W) if ok[x].all()]
        LX = 0 if not {"左", "右"} <= set(openside) else min(len(rows), *(act[s, io] for s in "左右" for io in "进出")); LY = 0 if not {"上", "下"} <= set(openside) else min(len(cols), *(act[s, io] for s in "上下" for io in "进出"))
        E += sum(sorted((int(np.minimum(ax["左", "右"], ax["右", "左"])[:, y].sum()) for y in rows), reverse=True)[:LX]) + sum(sorted((int(np.minimum(ax["上", "下"], ax["下", "上"])[x].sum()) for x in cols), reverse=True)[:LY])
        for tag, e in (("闭厂", 0), ("开放", E)):
            due = ext + fix + pay - int(R.sum()) - e; c = np.cumsum(w); need = 0 if due <= 0 else int(np.searchsorted(c, due) + 1) if c[-1] >= due else None; out[name + tag] = ("死" if due > int(w[:room].sum()) else "没死", "全给也不够" if need is None else need)
    return out
def goods_of(q): g = {it for s, n in q.specs if n > 0 for it, *_ in SPECS[s]["进货"] + SPECS[s]["出货"]} | {b.item for b in q.boxes} | {p.item for p in q.pins} | (set(ORES) if q.walls else set()); g |= ({o.ore for o in q.core.outputs} | {i.item for i in q.core.inputs}) if q.core else set(); return sorted(g)
def jobs():
    base = RUN / "lbbd-双线攻坚-20261229/02-GPT-机位与回割/证据/08798a66d4e6/整数地价"
    for t, s in (("a36_b0", "a36b0-h8-d1-s1-i8192"), ("a1_b1", "a1b1-h8-d1-s1-i12288"), ("a56_b2", "a56b2-h8-d1-s1-i12288")): yield "三块", t, ("dir", base / s)
    C = RUN / "约束与任务制-20261230/C1/分段实测"
    for l in (C / "零死名单.txt").read_text().split():
        p = Path(l)
        for i in range(8):
            z = C / "强筛价" / f"{p.parent.name}_{p.stem}_b{i}.npz"
            if z.exists(): yield "十九张", f"{p.parent.name}/{p.stem} b{i}", ("plan", p, i, z)
    sys.path.insert(0, str(RUN / "约束与任务制-20261230/C1/密块诊断")); from 题 import rolls
    D = Path(__file__).resolve().parents[2] / "复算/C18/certs"
    for r in rolls():
        if r["没退"]:
            for z in D.glob(f"{r['场']}_{r['路'].replace('.', '_')}_b*.npz"): yield "九张", f"{r['场']} {r['路']} {z.stem.split('_')[-1]}", ("q", r["分法"].children[int(z.stem.split("_b")[-1])], z)
def work(job):
    grp, name, src = job
    if src[0] == "dir": q = BlockContract.from_dict(json.loads((src[1] / "题.json").read_text())); c = json.loads(gzip.decompress((src[1] / "整数10000000.json.gz").read_bytes())); r = check(q, c["I"], c["O"], c["h"], c["货表"], 1)
    else:
        q = pickle.load(open(src[1], "rb")).children[src[2]] if src[0] == "plan" else src[1]; z = np.load(src[-1]); r = check(q, z["I"], z["O"], z["h"], goods_of(q), 10**7)
    return grp, name, (q.frame.w, q.frame.h, q.machines, q.rules.direct_mode, len(q.rules.forbid_mouth_cells), q.root), r
if __name__ == "__main__":
    dead = defaultdict(lambda: defaultdict(set))
    with get_context("fork").Pool(int(sys.argv[1])) as p:
        for g, name, info, r in p.imap(work, list(jobs())):
            print(g, name, info, r, flush=True)
            for k in ("不封顶闭厂", "封顶闭厂", "封顶开放"):
                if r.get(k, ("",))[0] == "死": dead[g][k].add(name.rsplit(" b", 1)[0])
    for g in dead: print(g, {k: len(v) for k, v in dead[g].items()})
