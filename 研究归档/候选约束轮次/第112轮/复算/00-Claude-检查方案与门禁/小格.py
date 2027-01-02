"""小格反例机：在 W×H 的小地上，机器、桩、每一格放什么、每条格边走多少货全部放开，只守正式规则的静态部分，让求解器去找一张违反候选式的图。

和 blocks 的逐格模型互不引用：规则条文是从《游戏规则》重新写的，两边同错的机会小。守的是
  · 单位占满整格、不重叠；机器存货边全是进口、对边全是出口；传送带一进一出，分流器一进三出，汇流器三进一出，桥四格直穿各走各的
  · 货只在取货口正对存货口、且至少一头是运输单位的格边上走；每个运输物品格每 tick 至多 1 件（合 20 份），一格可以混走几种货
  · 机器按配方比例收料出货，负荷 1/20～1 任选（封装、灌装要整除）；每台都要在产
  · 供电：“自供”只认整个在地里的桩；“借桩”许可骑在开着的边上或整个在边外的桩；“不管”
  · 墙：封住的边不许过货，桩也不许越过
静态有解不等于真跑得起来。分流器实跑会均分、混货带会堵料序，所以找到的图要再看“专带”开关下还有没有、要不要进模拟器。
用法（在候选自己的脚本里）
  g = 小格(8, 6, 墙="下左", 型={"精炼炉:蓝铁块": 3}, 供="自供", 专带=True)
  g.m.add(g.台("精炼炉:蓝铁块") >= 3); g.m.maximize(...); r = g.解(20)      # r 是 扫.py 认的记录，块(r).画() 直接看
可写进式子的量：g.台(配方=None, 出边=None)  g.机格  g.运格  g.桩格  g.空格  g.过(边, 向, 货=None)=条数  g.过量(边, 向, 货=None)=份数  g.行占(y)  g.列占(x)
"""
import sys; from pathlib import Path
from ortools.sat.python import cp_model as cp
sys.path.insert(0, str(Path(__file__).resolve().parent)); from 扫 import STEP, OPP, 块
S = ("上", "右", "下", "左"); TURN = {s: S[(i + 1) % 4] for i, s in enumerate(S)}
SIZE = {**dict.fromkeys(("粉碎机", "精炼炉", "配件机", "塑形机"), (3, 3)), **dict.fromkeys(("采种机", "种植机"), (5, 5)), **dict.fromkeys(("研磨机", "封装机", "灌装机"), (6, 4))}
# 满负荷每 tick 的件数；封装、灌装一批 5 tick，已摊到每 tick
RECIPE = {"粉碎机:源石粉末": ({"源矿": 1}, {"源石粉末": 1}), "粉碎机:蓝铁粉末": ({"蓝铁块": 1}, {"蓝铁粉末": 1}), "粉碎机:荞花粉末": ({"荞花": 1}, {"荞花粉末": 2}), "粉碎机:砂叶粉末": ({"砂叶": 1}, {"砂叶粉末": 3}),
  "精炼炉:蓝铁块": ({"蓝铁矿": 1}, {"蓝铁块": 1}), "精炼炉:钢块": ({"致密蓝铁粉末": 1}, {"钢块": 1}), "精炼炉:回炼": ({"蓝铁粉末": 1}, {"蓝铁块": 1}),
  "研磨机:致密蓝铁粉末": ({"蓝铁粉末": 2, "砂叶粉末": 1}, {"致密蓝铁粉末": 1}), "研磨机:致密源石粉末": ({"源石粉末": 2, "砂叶粉末": 1}, {"致密源石粉末": 1}), "研磨机:细磨荞花粉末": ({"荞花粉末": 2, "砂叶粉末": 1}, {"细磨荞花粉末": 1}),
  "塑形机:钢质瓶": ({"钢块": 2}, {"钢质瓶": 1}), "配件机:钢制零件": ({"钢块": 1}, {"钢制零件": 1}), "种植机:荞花": ({"荞花种子": 1}, {"荞花": 1}), "种植机:砂叶": ({"砂叶种子": 1}, {"砂叶": 1}),
  "采种机:荞花种子": ({"荞花": 1}, {"荞花种子": 2}), "采种机:砂叶种子": ({"砂叶": 1}, {"砂叶种子": 2}), "封装机:高容谷地电池": ({"钢制零件": 2, "致密源石粉末": 3}, {"高容谷地电池": .2}), "灌装机:精选荞愈胶囊": ({"钢质瓶": 2, "细磨荞花粉末": 2}, {"精选荞愈胶囊": .2})}

class 小格:
    def __init__(z, W, H, 墙="", 型=None, 供="不管", 专带=True, 满载=False, 固定=(), 禁桥=False):
        """型：{配方名: 至多几台}。固定：[(x,y,w,h)] 不许用的格。"""
        z.W, z.H, z.墙, z.m = W, H, set(墙), cp.CpModel(); m = z.m; z.型 = 型 or {}; z.供 = 供; z.goods = sorted({g for r in z.型 for side in RECIPE[r] for g in side} or {"蓝铁块"}); z.cells = [(x, y) for x in range(W) for y in range(H)]
        full = lambda: m.new_bool_var(""); z.place, cover = [], {c: [] for c in z.cells}
        for name, most in z.型.items():
            kind = name.split(":")[0]; w0, h0 = SIZE[kind]; mine = []
            for o in S:
                w, h = (w0, h0) if o in "上下" else (h0, w0)
                for x in range(W - w + 1):
                    for y in range(H - h + 1):
                        b = full(); z.place.append((b, name, kind, x, y, w, h, o)); mine.append(b); [cover[x + a, y + c].append(b) for a in range(w) for c in range(h)]
            m.add(sum(mine) <= most)
        z.tile = {c: {} for c in z.cells}; z.pole = {}
        for c in z.cells:
            for a in S:
                for b in S:
                    if a != b: z.tile[c]["传送带", a, b] = full()
                z.tile[c]["分流器", a] = full(); z.tile[c]["汇流器", a] = full()  # 分流器记进边，汇流器记出边
            if not 禁桥: z.tile[c]["桥接器"] = full()
        if 供 != "不管":
            lo = lambda s: 0 if s in z.墙 or 供 == "自供" else -7; X = range(lo("左"), (W - 1 if "右" in z.墙 or 供 == "自供" else W + 6)); Y = range(lo("上"), (H - 1 if "下" in z.墙 or 供 == "自供" else H + 6))
            for x in X:
                for y in Y:
                    z.pole[x, y] = b = full()
                    for a in (0, 1):
                        for c in (0, 1):
                            if (x + a, y + c) in cover: cover[x + a, y + c].append(b)
            for b, _, _, x, y, w, h, _ in z.place: m.add_bool_or([v for (p, q), v in z.pole.items() if p - 5 < x + w and x < p + 7 and q - 5 < y + h and y < q + 7] + [b.negated()])
        z.T, O, I = {}, {}, {}
        for c in z.cells:
            z.T[c] = sum(z.tile[c].values()); m.add(z.T[c] + sum(cover[c]) <= 1); br = z.tile[c].get("桥接器", 0)
            if any(fx <= c[0] < fx + fw and fy <= c[1] < fy + fh for fx, fy, fw, fh in 固定): m.add(z.T[c] + sum(cover[c]) == 0)
            for s in S:
                O[c, s] = br + sum(v for k, v in z.tile[c].items() if k[0] == "传送带" and k[2] == s or k[0] == "分流器" and k[1] != s or k == ("汇流器", s)); I[c, s] = br + sum(v for k, v in z.tile[c].items() if k[0] == "传送带" and k[1] == s or k[0] == "汇流器" and k[1] != s or k == ("分流器", s))
        for b, _, _, x, y, w, h, o in z.place:
            for s, sink in ((o, O), (OPP[o], I)):
                for c in [(x + a, y if s == "上" else y + h - 1) for a in range(w)] if s in "上下" else [(x if s == "左" else x + w - 1, y + a) for a in range(h)]: sink[c, s] = sink[c, s] + b
        z.f, z.on = {}, {}                      # (格, 方向, 货) 离开这一格；边外的格也编号
        edges = [(c, s) for c in z.cells for s in S] + [((c[0] + STEP[s][0], c[1] + STEP[s][1]), OPP[s]) for c in z.cells for s in S if (c[0] + STEP[s][0], c[1] + STEP[s][1]) not in cover]
        for c, s in edges:
            d = c[0] + STEP[s][0], c[1] + STEP[s][1]; outside = c not in cover or d not in cover; wall = (s if d not in cover else OPP[s]) if outside else None
            if wall in z.墙: continue
            vs = []
            for g in z.goods:
                v = z.f[c, s, g] = m.new_int_var(0, 20, ""); u = z.on[c, s, g] = full(); m.add(v <= 20 * u); m.add(v >= u); vs.append(v)
            if c in cover: m.add(sum(vs) <= 20 * O[c, s])
            if d in cover: m.add(sum(vs) <= 20 * I[d, OPP[s]])
            if c in cover and d in cover: m.add(sum(vs) <= 20 * (z.T[c] + z.T[d]))
            if 专带: m.add(sum(z.on[c, s, g] for g in z.goods) <= 1)
        into = lambda c, s, g: z.f.get(((c[0] + STEP[s][0], c[1] + STEP[s][1]), OPP[s], g), 0)   # 从 s 边进 c
        out = lambda c, s, g: z.f.get((c, s, g), 0)
        for c in z.cells:
            br = z.tile[c].get("桥接器"); flat = full(); m.add(flat == z.T[c] - (br if br is not None else 0))
            for g in z.goods:
                m.add(sum(into(c, s, g) for s in S) == sum(out(c, s, g) for s in S)).only_enforce_if(flat)
                if br is not None: [m.add(into(c, s, g) == out(c, OPP[s], g)).only_enforce_if(br) for s in S]
            m.add(sum(into(c, s, g) for s in S for g in z.goods) <= 20).only_enforce_if(flat)
        z.load = []
        for b, name, kind, x, y, w, h, o in z.place:
            need, make = RECIPE[name]; t = m.new_int_var(0, 20, ""); m.add(t <= 20 * b); m.add(t >= (20 if 满载 else 1) * b); z.load.append(t); five = .2 in make.values()
            if five: k = m.new_int_var(0, 4, ""); m.add(t == 5 * k)
            edge = lambda s: [(x + a, y if s == "上" else y + h - 1) for a in range(w)] if s in "上下" else [(x if s == "左" else x + w - 1, y + a) for a in range(h)]
            for g in z.goods:
                inn, ex = sum(into(c, OPP[o], g) for c in edge(OPP[o])), sum(out(c, o, g) for c in edge(o))
                m.add(inn == (need.get(g, 0) * t if need.get(g) else 0)).only_enforce_if(b); m.add(ex == (k if five and g in make else make.get(g, 0) * t if g in make else 0)).only_enforce_if(b)
        z.机格 = sum(b * w * h for b, _, _, _, _, w, h, _ in z.place); z.运格 = sum(z.T.values()); z.桩格 = sum(v for (x, y), v in z.pole.items() for a in (0, 1) for c in (0, 1) if (x + a, y + c) in cover); z.空格 = W * H - z.机格 - z.运格 - z.桩格; z.cover = cover
    def 台(z, 配方=None, 出边=None, 型=None): return sum(b for b, n, k, *_, o in z.place if (配方 is None or n == 配方) and (出边 is None or o in 出边) and (型 is None or k == 型))
    def _cross(z, d, 边, 向, 货):
        cells = [c for c in z.cells if 边 == "上" and c[1] == 0 or 边 == "下" and c[1] == z.H - 1 or 边 == "左" and c[0] == 0 or 边 == "右" and c[0] == z.W - 1]; gs = [货] if 货 else z.goods
        return sum(d.get((c, 边, g) if 向 == "出" else ((c[0] + STEP[边][0], c[1] + STEP[边][1]), OPP[边], g), 0) for c in cells for g in gs)
    def 过(z, 边, 向, 货=None): return z._cross(z.on, 边, 向, 货)
    def 过量(z, 边, 向, 货=None): return z._cross(z.f, 边, 向, 货)
    def 行占(z, y): return sum(b * w for b, _, _, _, y0, w, h, _ in z.place if y0 <= y < y0 + h)
    def 列占(z, x): return sum(b * h for b, _, _, x0, _, w, h, _ in z.place if x0 <= x < x0 + w)
    def 解(z, 秒=20, 核=4, 种=1, 省=True):
        """返回记录；无解返回 '无解'，到时返回 '未定'。省：再解一遍把多余的货流和空带压到最少，去掉自己转圈的货。"""
        s = cp.CpSolver(); s.parameters.max_time_in_seconds, s.parameters.num_workers, s.parameters.random_seed = 秒, 核, 种; z.态 = s.status_name(s.solve(z.m)); z.秒 = s.wall_time
        if z.态 == "INFEASIBLE": return "无解"
        if z.态 not in ("OPTIMAL", "FEASIBLE"): return "未定"
        if 省:
            for b, *_ in z.place: z.m.add(b == s.value(b))
            for v in z.pole.values(): z.m.add(v == s.value(v))
            obj = z.m.proto.objective if z.m.has_objective() else None; best = s.objective_value if obj is not None else None
            if best is not None:
                e = sum(c * z.m.get_int_var_from_proto_index(v) for v, c in zip(list(obj.vars), list(obj.coeffs))); goal = sum(c * s.value(z.m.get_int_var_from_proto_index(v)) for v, c in zip(list(obj.vars), list(obj.coeffs))); z.m.add(e <= goal)
            z.m.minimize(sum(z.f.values()) + 5 * sum(z.T.values())); s2 = cp.CpSolver(); s2.parameters.max_time_in_seconds, s2.parameters.num_workers = 秒, 核
            if s2.solve(z.m) in (cp.OPTIMAL, cp.FEASIBLE): s = s2
        return z.记(s)
    def 记(z, s):
        v = s.value; mach = [(1000 + i, n, k, x, y, w, h, OPP[o], o) for i, (b, n, k, x, y, w, h, o) in enumerate(z.place) if v(b)]; trans = {}
        for i, c in enumerate(z.cells):
            for k, b in z.tile[c].items():
                if v(b):
                    kind = k if isinstance(k, str) else k[0]; ports = [(s_, io, 0) for s_ in S for io in ("进", "出")] if kind == "桥接器" else [(k[1], "进", 0), (k[2], "出", 0)] if kind == "传送带" else [(s_, ("进" if s_ == k[1] else "出") if kind == "分流器" else ("出" if s_ == k[1] else "进"), 0) for s_ in S]; trans[c] = (i, kind, tuple(ports))
        who = {c: ("件", t[0]) for c, t in trans.items()} | {(x + a, y + b): ("件", i) for i, _, _, x, y, w, h, *_ in mach for a in range(w) for b in range(h)}; flow = []
        for (c, d, g), f in z.f.items():
            if v(f): flow.append((*c, d, g, v(f), who.get(c, ("口", 0)), who.get((c[0] + STEP[d][0], c[1] + STEP[d][1]), ("口", 0)), 0, 0))
        big = 2000; xy = (0 if "左" in z.墙 else 900, 0 if "上" in z.墙 else 900); root = (xy[0] + z.W if "右" in z.墙 else big, xy[1] + z.H if "下" in z.墙 else big)
        return dict(src="小格", W=z.W, H=z.H, xy=xy, root=root, 供电=z.供, 机=mach, 运=trans, 定=[], 流=flow, 桩=[p for p, b in z.pole.items() if v(b)], 空地=[], 负荷={1000 + i: v(t) for i, t in enumerate(z.load) if v(t)})

def 自核(r):
    """不用求解器，照规则逐条重算这张记录。返回错处清单，空即合法。"""
    k, bad, own = 块(r), [], {}
    for m in k.机:
        for a in range(m.w):
            for b in range(m.h): bad += [f"重叠 {m}"] if (m.x + a, m.y + b) in own or not k.内(m.x + a, m.y + b) else []; own[m.x + a, m.y + b] = m
    bad += [f"压机器 {c}" for c in [*k.运, *k.桩格] if c in own]; bad += [f"桩压带 {c}" for c in k.运 if c in k.桩格]
    def port(c, s, io):
        if not k.内(*c): return not k.墙[OPP[s]]
        if c in k.运: return any(t[0] == s and t[1] == io for t in k.运[c][2])
        m = own.get(c); return bool(m) and s == (m.出边 if io == "出" else m.进边) and ((s == "上" and c[1] == m.y) or (s == "下" and c[1] == m.y + m.h - 1) or (s == "左" and c[0] == m.x) or (s == "右" and c[0] == m.x + m.w - 1))
    inn, out, edge = {}, {}, {}
    for x, y, s, g, v, *_ in r["流"]:
        d = x + STEP[s][0], y + STEP[s][1]; edge[(x, y), s] = edge.get(((x, y), s), 0) + v
        if not (port((x, y), s, "出") and port(d, OPP[s], "进")): bad.append(f"没口 {(x, y, s, g)}")
        if k.内(x, y) and k.内(*d) and (x, y) not in k.运 and d not in k.运: bad.append(f"两头都不是运输 {(x, y, s)}")
        out.setdefault((x, y), {}).setdefault((s, g), 0); out[x, y][s, g] += v; inn.setdefault(d, {}).setdefault((OPP[s], g), 0); inn[d][OPP[s], g] += v
    bad += [f"超速 {e}" for e, v in edge.items() if v > 20]
    for c, t in k.运.items():
        i, o = inn.get(c, {}), out.get(c, {})
        if t[1] == "桥接器": bad += [f"桥不直 {c}"] if {(OPP[s], g): v for (s, g), v in i.items()} != o else []
        else:
            sumg = lambda d: {g: sum(v for (_, h), v in d.items() if h == g) for g in {h for _, h in d}}; bad += [f"不守恒 {c}"] if sumg(i) != sumg(o) else []; bad += [f"一格超 1 件 {c}"] if sum(i.values()) > 20 else []
    for m in k.机:
        need, make = RECIPE[m.规格]; cells = [c for c, v in own.items() if v is m]; gi, go = {}, {}
        for c in cells:
            for (_, g), v in inn.get(c, {}).items(): gi[g] = gi.get(g, 0) + v
            for (_, g), v in out.get(c, {}).items(): go[g] = go.get(g, 0) + v
        t = gi.get(next(iter(need)), 0) / next(iter(need.values())); ok = 0 < t <= 20 and all(abs(gi.get(g, 0) - a * t) < 1e-9 for g, a in need.items()) and all(abs(go.get(g, 0) - a * t) < 1e-9 for g, a in make.items()) and set(gi) == set(need) and set(go) == set(make)
        bad += [] if ok else [f"配方不平 {m.规格} {gi} {go}"]
        if r["供电"] in ("自供", "借桩") and not any(k.盖(m, p) for p in (k.内桩 if r["供电"] == "自供" else k.桩)): bad.append(f"没电 {m.规格}")
    return bad
