"""照 C20 条文另写一份。参数和候选脚本的 eval_c20_both 一样。"""
from itertools import permutations, product
OPP = {"上": "下", "下": "上", "左": "右", "右": "左"}
def run(a, b, bad):
    best = n = 0
    for z in range(a, b + 1): n = 0 if z in bad else n + 1; best = max(best, n)
    return best
def box(W, H, res):
    F = [(x, y) for x in range(W) for y in range(H) if (x, y) not in res]; return (min(c[0] for c in F), max(c[0] for c in F), min(c[1] for c in F), max(c[1] for c in F), len(F)) if F else None
def rail(W, H, wall, res, S, M, L, core, mand):
    if S + M + L == 0: return None
    b = box(W, H, res)
    if not b: return -1
    x0, x1, y0, y1, _ = b
    if x1 - x0 + 1 > 8: return None
    body = {(0, st + i) for s, st, _ in mand if s == "左" for i in range(3)} | {(st + i, H - 1) for s, st, _ in mand if s == "下" for i in range(3)}; fr = {(1, st + 1) for s, st, v in mand if s == "左" and v > 0 and W >= 2} | {(st + 1, H - 2) for s, st, v in mand if s == "下" and v > 0 and H >= 2}; dead = lambda c, f: c in res or c in (f and fr or body)
    def dl(t): return 0 if not (x0 == 0 and wall.get("左") and run(y0, y1, {y for y in range(H) if dead((0, y), 0)}) < t) else 2 if W >= 2 and run(y0, y1, {y for y in range(H) if (1, y) in res or (1, y) in fr}) < t else 1
    def db(t): return 0 if not (y1 == H - 1 and wall.get("下") and run(x0, x1, {x for x in range(W) if dead((x, H - 1), 0)}) < t) else 2 if H >= 2 and run(x0, x1, {x for x in range(W) if (x, H - 2) in res or (x, H - 2) in fr}) < t else 1
    l3, l4 = x0 + dl(3), x0 + dl(4); W3, W4 = x1 - l3 + 1, x1 - l4 + 1
    if min(W3, W4) > 6: return None
    no = res | body | fr | core; P = [(x, y) for x in range(x0, x1) for y in range(y0, y1) if not {(x, y), (x + 1, y), (x, y + 1), (x + 1, y + 1)} & no]
    if not P: return -1
    a, b_, c, d = min(p[0] for p in P), max(p[0] for p in P), min(p[1] for p in P), max(p[1] for p in P); span = lambda t: max(y1 - db(t), d + 1) - min(y0, c) + 1; out = []
    if W3 <= 4:
        if W3 < 3: out.append(W3 - 3)
        elif W3 == 3 and M + L or W3 == 4 and M: out.append(-1)
        elif max(b_ - l3, x1 - a - 1) <= 2: out.append(span(3) - 3 * S - 6 * L - 2 * -(-(S + L) // 4))
    if W4 in (5, 6) and M + L and l3 == l4:
        side = max(b_ - l4, x1 - a - 1)
        if W4 == 5 and side <= 3: out.append(span(4) - 5 * M - 6 * L - 3 * S - 2 * max(0, -(-(M + L) // 2) - S))
        if W4 == 6 and M and side <= 4: out.append(span(4) - 5 * M - 4 * L - min(3 * (S - q) + 2 * max(0, -(-M // 2) - L - (S - 2 * q)) for q in range(S // 2 + 1)))
    return min(out) if out else None
def double(W, H, wall, res, flow, m3, m5, L, boxes, core, slots, own):
    M, S = len(m5), len(m3); b = box(W, H, res)
    if M < 4 or L or boxes or core or not b: return None
    x0, x1, y0, y1, n = b; Hf = y1 - y0 + 1
    if x1 - x0 != 9 or n != 10 * Hf: return None
    if any(s == "左" and x0 == 0 and st <= y1 and st + 2 >= y0 or s == "下" and y1 == H - 1 and st <= x1 and st + 2 >= x0 for s, st in slots): return None
    gap = {"上": y0, "下": H - 1 - y1, "左": x0, "右": W - 1 - x1}; op = {s: gap[s] == 0 and not wall.get(s) for s in gap}; no = {s: gap[s] == 0 and bool(wall.get(s)) or gap[s] >= 6 for s in gap}; eff = lambda s, io, g: flow.get((s, io, g), 0) if op[s] else 0
    if any(op[s] and (all(eff(s, "进", g) >= v for g, v in a.items()) or all(eff(s, "出", g) >= v for g, v in z.items())) for a, z in m5 for s in gap): return None
    I5 = {g for a, z in m5 for g in (*a, *z)}; G = I5 | {g for a, z in m3 for g in (*a, *z)} | {g for (_, _, g), v in flow.items() if v > 0}; out = []
    for t, r in (("上", "右"), ("上", "左"), ("下", "右"), ("下", "左")):
        if not (own or no[t] and no[r]): continue
        out.append(Hf - 14); bt, lf = OPP[t], OPP[r]
        if M >= 6: out.append(Hf - 19)
        elif M == 5 and S:
            if any(eff(s, io, g) for s in (bt, r) for io in "进出" for g in I5): continue
            if not any(sum(eff(s, a, g) for s in gap) == 0 and eff(bt, z, g) > 0 for g in G - I5 for a, z in (("进", "出"), ("出", "进"))): continue
            inn = lambda v, ss, g: -sum(eff(s, "进", g) for s in ss) <= v <= sum(eff(s, "出", g) for s in ss); part = lambda u, o, g: (u[1].get(g, 0), -u[0].get(g, 0)) if o else (-u[0].get(g, 0), u[1].get(g, 0)); N3 = {g: sum(z.get(g, 0) - a.get(g, 0) for a, z in m3) for g in G}; ok = False
            for i, j, k in permutations(range(5), 3):
                rest = [m5[q] for q in range(5) if q not in (i, j, k)]
                for o1, o2, o3, right in product((0, 1), repeat=4):
                    good = True
                    for g in G:
                        a, b2, c = part(m5[i], o1, g), part(m5[j], o2, g), part(m5[k], o3, g); top = sum(z.get(g, 0) - e.get(g, 0) for e, z in rest) + a[0] + b2[0]; R = b2[1] + c[0] + (N3[g] if right else 0); Lf = a[1] + c[1] + (0 if right else N3[g])
                        if not (inn(top, (t, lf), g) and inn(R, (r, bt), g) and inn(Lf, (lf, bt), g) and inn(top + Lf, (t, lf, bt), g) and inn(Lf + R, (lf, bt, r), g)): good = False; break
                    if good: ok = True; break
                if ok: break
            if not ok: out.append(Hf - 19)
    return min(out) if out else None
def both(W, H, wall, res, flow, m3, m5, L, boxes, has_core, core, mand, slots, own, powered):
    a = {"左": "下", "下": "左", "右": "上", "上": "右"}; f = lambda cs: {(H - 1 - y, W - 1 - x) for x, y in cs}; sp = lambda s: H if s == "左" else W; w2 = {a[s]: v for s, v in wall.items()}; out = {}
    if own:
        v = [rail(W, H, wall, res, len(m3), len(m5), L, core, mand), rail(H, W, w2, f(res), len(m3), len(m5), L, f(core), [(a[s], sp(s) - 3 - st, r) for s, st, r in mand])]; v = [x for x in v if x is not None]; out |= {"C20_单轨自供多桩跨度界": min(v)} if v else {}
    v = [double(W, H, wall, res, flow, m3, m5, L, boxes, has_core, slots, own), double(H, W, w2, f(res), {(a[s], io, g): q for (s, io, g), q in flow.items()}, m3, m5, L, boxes, has_core, [(a[s], sp(s) - 3 - st) for s, st in slots], own)]; v = [x for x in v if x is not None]; return out | ({"C20_双轨死角走廊与封闭袋跨度界": min(v)} if v else {})
