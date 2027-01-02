"""撞 C03：在真能跑的小图上随机加死支，得到改前图；把死支删掉就是改后图。B1～B5 在这里照条文重新写了一遍，没用对方的判定。
满足五条的应当逐步全同；不满足的拿来量检测力。用法 撞C03.py 进程 秒 种子起点 [步数]"""
import glob, json, os, random, subprocess, sys, time; from collections import Counter, defaultdict, deque; from multiprocessing import get_context; from pathlib import Path
H = Path(__file__).resolve().parent; D = H.parents[1] / "00-Claude-检查方案与门禁"; sys.path.insert(0, str(D)); from 简化对照 import units, STEP, OPP, MOVE, S as SIDES
LOCK = D / "压测/target/release/lockstep"; RUNS = Path("~/zmd-work/runs"); NEVER = "精选荞愈胶囊"
BASES = [(f, "源矿,蓝铁矿", "源石粉末,蓝铁粉末,蓝铁块,钢块") for f in sorted(glob.glob(str(RUNS / "堵后掉产实物-20261227/掉产图/bad_*.json")))] + [(str(H.parents[1] / "候选/scripts/c03_after.json"), "源矿,蓝铁矿", "源石粉末,蓝铁粉末,蓝铁块,钢块")]

class 网:
    """施工行列表 → 端口、通道、元件。节点 (行号, 槽)，桥的槽按进货边编。"""
    def __init__(n, rows):
        tmp = H / f"网{os.getpid()}.json"; tmp.write_text(json.dumps({"施工": rows}, ensure_ascii=False)); n.u = units(tmp); tmp.unlink(); n.rows = rows; n.at = {}; n.out, n.inn = {}, {}
        for i, (t, x, y, w, h, ps) in enumerate(n.u):
            for a in range(w):
                for b in range(h): n.at[x + a, y + b] = i
            for px, py, s, io in ps: (n.out if io == "出" else n.inn)[px, py, s] = (i, (OPP[s] if io == "出" else s) if t == "桥接器" else 0)
        n.ch = []
        for (x, y, s), a in n.out.items():
            b = n.inn.get((x + STEP[s][0], y + STEP[s][1], OPP[s]))
            if b and b[0] != a[0] and (n.t(a) in MOVE or n.t(b) in MOVE): n.ch.append((a, b))
        n.down, n.up = defaultdict(list), defaultdict(list)
        for a, b in n.ch: n.down[a].append(b); n.up[b].append(a)
    def t(n, v): return n.u[v[0]][0]
    def move(n, v): return n.t(v) in MOVE

def elements(n, keep):
    """keep(行号) 为真的部分里：节点 → 元件代表；首尾相接的普通带算一个。"""
    rep = {}
    for a in {v for c in n.ch for v in c if n.move(v)} | {(i, 0) for i, u in enumerate(n.u) if u[0] in MOVE and u[0] != "桥接器"}:
        if not keep(a[0]): continue
        v, seen = a, {a}
        while n.t(v) == "传送带":
            p = [q for q in n.up[v] if keep(q[0]) and n.t(q) == "传送带"]
            if not p or p[0] in seen: break
            v = p[0]; seen.add(v)
        rep[a] = v
    return rep

def lines(n, start, keep, first=None, cap=4000):
    """从元件 start 出发的运输带：[(终点, 元件数)]。first 限定第一跳。到上限返回 None。"""
    rep = elements(n, keep); nxt = defaultdict(set); ends = defaultdict(set)
    for a, b in n.ch:
        if not (keep(a[0]) and keep(b[0])) or not n.move(a): continue
        if n.move(b): rep[a] != rep[b] and nxt[rep[a]].add(rep[b])
        else: ends[rep[a]].add(("单位", b[0]))
    got, stack = [], [(rep[start], 1, frozenset([rep[start]]))]
    while stack:
        if len(got) + len(stack) > cap: return None
        e, k, seen = stack.pop()
        if ends[e]: got += [(("分", e), k)] if n.t(e) == "分流器" else [(x, k) for x in ends[e]]; continue
        for f in (nxt[e] if k > 1 or first is None else {rep[b] for b in first}):
            if f not in seen: stack.append((f, k + 1, seen | {f}))
    return got

def judge(n, dead, never):
    """返回违反了哪几条。dead 是待删行号集；never(行号) 为真表示这只准入口恒拒。"""
    keep = lambda i: i not in dead; all_ = lambda i: True; bad = set(); ch2 = [(a, b) for a, b in n.ch if keep(a[0]) and keep(b[0])]; down2, up2 = defaultdict(list), defaultdict(list)
    for a, b in ch2: down2[a].append(b); up2[b].append(a)
    idle = set()
    for a, b in n.ch:
        if keep(a[0]) == keep(b[0]): continue
        v = a if keep(a[0]) else b
        if n.t(v) in ("传送带", "物品准入口"): bad.add("B1.1")
        if n.t(v) == "桥接器": (bad.add("B1.2") if down2[v] or up2[v] else idle.add(v))
    def no_splitter_up(v):
        seen, todo = set(), list(up2[v])
        while todo:
            x = todo.pop()
            if x in seen or not n.move(x): continue
            if n.t(x) == "分流器": return False
            seen.add(x); todo += up2[x]
        return True
    for w, u in n.ch:
        if not (keep(w[0]) and not keep(u[0])) or w in idle: continue
        if n.t(w) == "汇流器" or not (n.t(u) == "物品准入口" and never(u[0])): bad.add("B2")
        if n.t(w) == "分流器":
            live = down2[w]
            if len(live) != 1: bad.add("B3.1"); continue
            z = live[0]; src = up2[w]
            if src and n.t(src[0]) == "分流器": bad.add("B3.2")
            if not n.move(z) or n.t(z) == "汇流器":
                if n.t(z) == "协议核心" or sum(1 for a, b in ch2 if b[0] == z[0]) != 1: bad.add("B3.2")
            if n.move(z):
                mine = lines(n, w, keep); gone = lines(n, w, all_, [x for x in n.down[w] if not keep(x[0])]); two = three = False
                if mine is not None and gone is not None and mine:
                    goal = {t for t, _ in mine}; two = len(goal) == 1 and all(t in goal and k >= min(k2 for _, k2 in mine) for t, k in gone) and not any(not keep(a[0]) and keep(b[0]) and not n.move(b) and n.t(a) != "分流器" and ("单位", b[0]) in goal for a, b in n.ch)
                v, ok = z, n.t(z) not in ("分流器", "汇流器")
                while ok and n.t(v) == "传送带" and down2[v] and n.t(down2[v][0]) == "传送带": v = down2[v][0]
                ok = ok and bool(down2[v]) and not n.move(down2[v][0]); v = w
                while ok and up2[v] and n.move(up2[v][0]):
                    v = up2[v][0]
                    if n.t(v) in ("分流器", "汇流器"): ok = False
                if ok and up2[v]: src = up2[v][0]; ok = not any(a[0] == src[0] and n.t(b) == "汇流器" for a, b in n.ch)
                if not (two or ok): bad.add("B3.3")
        elif not n.move(w):
            if n.t(u) == "汇流器": bad.add("B4")
            outs = [b for a, b in ch2 if a[0] == w[0]]
            if n.t(w) == "制造" and sum(n.t(b) != "汇流器" for b in outs) > 1: bad.add("B4.1")
            if any(n.t(b) == "汇流器" for b in outs): bad.add("B4.2")
    for u, v in n.ch:
        if keep(u[0]) or not keep(v[0]) or v in idle or n.t(u) == "分流器": continue
        ins = sum(1 for a, b in ch2 if b[0] == v[0])
        if n.t(v) == "协议核心" or ins > 1 or not all(no_splitter_up(b) for a, b in ch2 if b[0] == v[0]): bad.add("B5.2")
    return bad

def tags(n, dead):
    """满足五条的例子里，各种边界实际碰到了哪几种。"""
    keep = lambda i: i not in dead; out = set()
    for a, b in n.ch:
        if keep(a[0]) and not keep(b[0]):
            live = [y for x, y in n.ch if x[0] == a[0] and keep(y[0])]
            out.add(f"出：{n.t(a)}，保留活口 {len(live)}" + ("，活口接" + ("运输件" if n.move(live[0]) else n.t(live[0])) if n.t(a) == "分流器" and live else ""))
        if not keep(a[0]) and keep(b[0]): out.add(f"进：{'分流器' if n.t(a) == '分流器' else '非分流器'} → {n.t(b)}，保留进口 {sum(1 for x, y in n.ch if y[0] == b[0] and keep(x[0]))}")
    return out

def make(seed):
    """随机一例：(改前行, 待删下标, 恒拒准入口下标, 开局, 底图)。"""
    g = random.Random(seed); f, feed, goods = g.choice(BASES); doc = json.load(open(f)); rows = [dict(r) for r in doc["施工"]]; start = list(doc.get("开局", []))
    def free(n, c): return c not in n.at and 1 <= c[0] <= 68 and 1 <= c[1] <= 68
    def side(c, s): return c[0] + STEP[s][0], c[1] + STEP[s][1]
    for _ in range(g.randint(0, 6)):                                                    # 保留部分先变花样
        n = 网(rows); belts = [i for i, r in enumerate(rows) if r["种类"][0] == "传送带"]; i = g.choice(belts); a, b = rows[i]["种类"][1:]; c = tuple(rows[i]["位置"]); other = [s for s in SIDES if s not in (a, b)]; what = g.choice(("分流器", "分流器", "汇流器", "桥接器"))
        if what == "桥接器" and a != OPP[b]: continue
        if any(n.at.get(side(c, s)) is not None and (*side(c, s), OPP[s]) in {**n.out, **n.inn} for s in other): continue
        rows[i] = {"种类": [what, {"分流器": a, "汇流器": b, "桥接器": "上"}[what]], "位置": list(c)}
    dead, gate = [], []
    for _ in range(g.randint(1, 5)):
        n = 网(rows); src = [(k, n.t(v)) for k, v in n.out.items() if free(n, side(k[:2], k[2])) and n.t(v) != "供电桩"]; dst = {(*side(k[:2], k[2]), OPP[k[2]]): n.t(v) for k, v in n.inn.items() if free(n, side(k[:2], k[2]))}
        if not src or not dst: break
        loose = g.random() < .2; (x, y, s), kind = g.choice([p for p in src if p[1] in ("分流器", "桥接器")] or src) if g.random() < .6 else g.choice(src); first = side((x, y), s)
        if loose: first = g.choice([c for c in ((x + dx, y + dy) for dx in range(-3, 4) for dy in range(-3, 4)) if free(n, c)] or [first]); s = g.choice(SIDES)
        # 从 first 起，进边是 OPP[s]；宽搜到任一空着的进口前
        straight = not loose; todo, came, hit = deque([(first, OPP[s])]), {(first, OPP[s]): None}, None
        ends = {c: o for *c_, o in dst for c in [tuple(c_)]}; want = g.choice(sorted(dst)) if g.random() < .7 else None
        while todo:
            c, i = todo.popleft(); nx = [OPP[i]] if (c, i) == (first, OPP[s]) and straight else [o for o in SIDES if o != i]; g.shuffle(nx)
            for o in nx:
                if (*c, o) in dst and (want is None or (*c, o) == want): hit = (c, i, o); break
                d = side(c, o)
                if free(n, d) and (d, OPP[o]) not in came: came[d, OPP[o]] = (c, i, o); todo.append((d, OPP[o]))
            if hit: break
        if not hit: continue
        path = [hit]; k = came[hit[0], hit[1]]
        while k: path.append(k); k = came[k[0], k[1]]
        path.reverse()
        if len({p[0] for p in path}) < len(path): continue
        for j, (c, i, o) in enumerate(path):
            if j == 0 and not loose: name = f"死口{seed}_{len(gate)}"; gate.append(len(rows)); dead.append(len(rows)); rows.append({"种类": ["物品准入口", o], "位置": list(c), "名": name}); start.append(["放行", name, NEVER])
            else: last = j == len(path) - 1; kind2 = "分流器" if last and g.random() < .5 or g.random() < .05 else "汇流器" if g.random() < .05 else "传送带"; dead.append(len(rows)); rows.append({"种类": ["传送带", i, o] if kind2 == "传送带" else [kind2, i if kind2 == "分流器" else o], "位置": list(c)})
    return rows, set(dead), set(gate), start, (Path(f).name, feed, goods)

def one(job):
    seed, steps = job
    try: rows, dead, gate, start, (base, feed, goods) = make(seed)
    except Exception as e: return seed, "生成出错 " + repr(e)[:80], None, None
    if not dead: return seed, "没加上", None, None
    n = 网(rows); bad = judge(n, dead, lambda i: i in gate); g = random.Random(seed + 1); order = list(range(len(rows))); g.shuffle(order); order.sort(key=lambda i: rows[i]["种类"][0] == "传送带"); a, b = (H / f"临时/{seed}_{x}.json" for x in "前后"); a.parent.mkdir(exist_ok=True); names = {rows[i].get("名") for i in dead} - {None}
    a.write_text(json.dumps({"版本": 1, "施工": [rows[i] for i in order], "开局": start}, ensure_ascii=False)); b.write_text(json.dumps({"版本": 1, "施工": [rows[i] for i in order if i not in dead], "开局": [s for s in start if s[1] not in names]}, ensure_ascii=False))
    r = subprocess.run([str(LOCK), str(a), str(b), feed, goods, str(seed), str(steps)], capture_output=True, text=True); out = json.loads(r.stdout) if r.stdout.strip() else {"崩": r.stderr[-200:]}
    if not ("第几步不同" in out and not bad): a.unlink(); b.unlink()
    return seed, out, sorted(bad), (base, len(dead), len(gate), sorted(tags(n, dead)) if not bad else [])
if __name__ == "__main__":
    n, limit, s0 = int(sys.argv[1]), float(sys.argv[2]), int(sys.argv[3]); steps = int(sys.argv[4]) if len(sys.argv) > 4 else 3000; t0 = time.time(); T, why, hit, ex, cov = Counter(), Counter(), [], {}, Counter()
    with get_context("fork").Pool(n) as p:
        for seed, out, bad, info in p.imap_unordered(one, ((s, steps) for s in range(s0, s0 + 10**6))):
            if isinstance(out, str): T[out[:40]] += 1
            else:
                key = "同" if "同" in out else "不同" if "第几步不同" in out else "组装失败" if "组装失败" in out else "崩"; T["满足五条" if not bad else "违反", key] += 1
                if not bad and key == "同": cov.update(info[3])
                if bad and len(bad) == 1: why[bad[0], key] += 1
                if not bad and key == "不同": hit.append((seed, info, {k: v for k, v in out.items() if k != "动作"}))
                if key in ("组装失败", "崩"): ex.setdefault(str(out)[:160], seed)
            if time.time() - t0 > limit: p.terminate(); break
    print("秒", round(time.time() - t0)); [print(k, v) for k, v in sorted(T.items(), key=str)]; print("只违反一条的"); [print("  ", k, v) for k, v in sorted(why.items())]; print("满足五条且全同的例子碰到的边界"); [print("  ", v, k) for k, v in sorted(cov.items())]; print("满足五条却不同", len(hit)); [print("  ", h) for h in hit[:15]]; print("组装失败样例", list(ex.items())[:4])
