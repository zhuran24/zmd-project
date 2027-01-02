"""正例扫描：把候选必要条件写成“余量 >= 0”，在真图和真图里切出来的窗上逐个算。

窗：真图里任意一个不切断机器、核心、取货口、箱子的矩形。整图合法，窗里就是一块摆得出来的真地，所以对“任意矩形块”说的必要条件必须在每个窗上成立。
候选文件里写一个函数  式(k)，k 是下面的 块；返回余量（数），不适用返回 None，几条一起核就返回 {名: 余量}。
用法  扫.py 候选文件.py [每图窗数=24] [进程=11] [源,源…]     退出码 1 = 有真图违反
输出  每条：适用几个窗、最小余量、违反几个、余量 0～1 的有几个。最小余量离 0 很远，说明这批真图碰不到它的边，“零违反”几乎不算证据，报告里要照写。
单窗重看  扫.py 候选文件.py --看 源键 x,y,w,h
"""
import importlib.util, os, pickle, random, sys, time
from collections import Counter, defaultdict, namedtuple
from functools import cached_property
from multiprocessing import get_context
from pathlib import Path
H = Path(__file__).resolve().parent; BOOK = H / "底账"; SOURCES = ("A1", "角格", "大图", "密图", "难例")
STEP = {"上": (0, -1), "右": (1, 0), "下": (0, 1), "左": (-1, 0)}; OPP = {"上": "下", "下": "上", "左": "右", "右": "左"}
机器 = namedtuple("机器", "号 规格 型 x y w h 进边 出边"); 设施 = namedtuple("设施", "号 类 x y w h")
过带 = namedtuple("过带", "边 格 向 货 速 里 外")      # 速单位 1/20 件每 tick，0 表示接通但没货；里、外是两端类别：机、运、定、口
内流 = namedtuple("内流", "x y 向 货 速 起 止")         # (x,y) 是送出那一格，起、止是两端类别
def honest(r):
    """部件题常把框画在基地原点，带子却从“厂界”那边穿出去，说明那边并不是真厂界。这种图整张按四面开放算。"""
    (x, y), (W, Ht) = r["xy"], r["root"]; wall = dict(左=x == 0, 上=y == 0, 右=x + r["W"] == W, 下=y + r["H"] == Ht)
    def crosses(f):
        dx, dy = STEP[f[2]]; a, b = (f[0], f[1]), (f[0] + dx, f[1] + dy); i, o = (0 <= p[0] < r["W"] and 0 <= p[1] < r["H"] for p in (a, b)); return i != o and wall[f[2] if i else OPP[f[2]]]
    return dict(r, xy=(900, 900), root=(3000, 3000)) if any(map(crosses, r["流"])) else r
def load(names=SOURCES): return [honest(r) for n in names if (BOOK / f"{n}.pkl").exists() for r in pickle.load(open(BOOK / f"{n}.pkl", "rb"))]

class 块:
    """真图 r 里的矩形窗 (x,y,w,h)，坐标换成窗内的。"""
    def __init__(k, r, win=None):
        k.r, (k.x0, k.y0, k.W, k.H) = r, win or (0, 0, r["W"], r["H"]); k.源, k.窗, k.面积 = r["src"], (k.x0, k.y0, k.W, k.H), k.W * k.H
    def 内(k, x, y): return 0 <= x < k.W and 0 <= y < k.H
    def _in(k, b): return b[0] < k.x0 + k.W and k.x0 < b[0] + b[2] and b[1] < k.y0 + k.H and k.y0 < b[1] + b[3]
    @cached_property
    def 机(k): return [机器(m[0], m[1], m[2], m[3] - k.x0, m[4] - k.y0, *m[5:]) for m in k.r["机"] if k._in(m[3:7])]
    @cached_property
    def 定(k): return [设施(f[0], f[1], f[2] - k.x0, f[3] - k.y0, f[4], f[5]) for f in k.r["定"] if k._in(f[2:6])]
    @cached_property
    def 运(k): return {(x - k.x0, y - k.y0): v for (x, y), v in k.r["运"].items() if k._in((x, y, 1, 1))}
    @cached_property
    def 桩(k): return [(x - k.x0, y - k.y0) for x, y in k.r["桩"]]  # 全部已知的桩，含窗外的
    @cached_property
    def 内桩(k): return [p for p in k.桩 if 0 <= p[0] <= k.W - 2 and 0 <= p[1] <= k.H - 2]
    @cached_property
    def 桩格(k): return {(x + a, y + b) for x, y in k.桩 for a in (0, 1) for b in (0, 1) if k.内(x + a, y + b)}
    @cached_property
    def 空地格(k): return {(x - k.x0, y - k.y0) for a, b, w, h in k.r["空地"] for x in range(a, a + w) for y in range(b, b + h) if k.内(x - k.x0, y - k.y0)}
    def 盖(k, m, p): return p[0] - 5 < m.x + m.w and m.x < p[0] + 7 and p[1] - 5 < m.y + m.h and m.y < p[1] + 7
    @cached_property
    def 自供(k): return all(any(k.盖(m, p) for p in k.内桩) for m in k.机)
    @cached_property
    def 有电(k): return all(any(k.盖(m, p) for p in k.桩) for m in k.机)   # 借桩题里的桩可能没录全，False 不代表图错
    @cached_property
    def 墙(k):
        x, y = k.r["xy"]; W, Ht = k.r["root"]; return {"左": x + k.x0 == 0, "上": y + k.y0 == 0, "右": x + k.x0 + k.W == W, "下": y + k.y0 + k.H == Ht}
    def _class(k, end): return {"口": "口"}.get(end[0]) or k._kinds[end[1]]
    @cached_property
    def _kinds(k): return {**{m[0]: "机" for m in k.r["机"]}, **{f[0]: "定" for f in k.r["定"]}, **{v[0]: "运" for v in k.r["运"].values()}}
    @cached_property
    def _flows(k):
        over, inner = [], []
        for x, y, s, it, v, a, b, *_ in k.r["流"]:
            dx, dy = STEP[s]; p, q = (x - k.x0, y - k.y0), (x + dx - k.x0, y + dy - k.y0); i, o = k.内(*p), k.内(*q)
            if i and o: inner.append(内流(*p, s, it, v, k._class(a), k._class(b)))
            elif i: over.append(过带(s, p[1] if s in "左右" else p[0], "出", it, v, k._class(a), k._class(b)))
            elif o: over.append(过带(OPP[s], q[1] if s in "左右" else q[0], "进", it, v, k._class(b), k._class(a)))
        return over, inner
    @cached_property
    def 过(k): return k._flows[0]
    @cached_property
    def 流(k): return k._flows[1]
    @cached_property
    def 机格(k): return sum(m.w * m.h for m in k.机)
    @cached_property
    def 占格(k): return {(x, y) for b in [*k.机, *k.定] for x in range(b.x, b.x + b.w) for y in range(b.y, b.y + b.h)} | set(k.运) | k.桩格
    @cached_property
    def 空格(k): return k.面积 - len(k.占格)
    def 型数(k): return Counter(m.型 for m in k.机)
    def 画(k):
        g = [["·"] * k.W for _ in range(k.H)]
        for x, y in k.空地格: g[y][x] = "□"
        for x, y in k.桩格: g[y][x] = "桩"
        for b in k.定:
            for x in range(max(b.x, 0), min(b.x + b.w, k.W)):
                for y in range(max(b.y, 0), min(b.y + b.h, k.H)): g[y][x] = b.类[-1]
        for (x, y), v in k.运.items():
            out = [t[0] for t in v[2] if t[1] == "出"]; g[y][x] = {"传送带": dict(上="↑", 下="↓", 左="←", 右="→")[out[0]]}.get(v[1], {"分流器": "分", "汇流器": "汇", "桥接器": "＋", "物品准入口": "准"}.get(v[1], "?"))
        for m in k.机:
            for x in range(m.x, m.x + m.w):
                for y in range(m.y, m.y + m.h): g[y][x] = m.规格[0] if (x, y) != (m.x + m.w // 2, m.y + m.h // 2) else dict(上="⇑", 下="⇓", 左="⇐", 右="⇒")[m.出边]
        return "\n".join("".join(c if ord(c) > 0x2E80 or c in "＋" else c + " " if ord(c) < 0x2190 else c for c in row) for row in g) + "\n过边 " + "  ".join(f"{t.边}{t.格}{t.向}{t.货}{t.速}" for t in sorted(k.过))

def windows(r, n, rng):
    """整图一个，外加 n 个不切断刚体的窗：一半偏密，一半随便。"""
    W, Ht = r["W"], r["H"]; solid = [m[3:7] for m in r["机"]] + [f[2:6] for f in r["定"]]; seen = {(0, 0, W, Ht)}; yield (0, 0, W, Ht)
    cut = lambda x, y, w, h: any((a < x < a + p or a < x + w < a + p) and b < y + h and y < b + q or (b < y < b + q or b < y + h < b + q) and a < x + w and x < a + p for a, b, p, q in solid)
    load_ = lambda w: sum(p * q for a, b, p, q in solid if w[0] <= a and a + p <= w[0] + w[2] and w[1] <= b and b + q <= w[1] + w[3]) / (w[2] * w[3]); got = []
    for _ in range(n * 30):
        if len(got) >= 3 * n: break
        x, X = sorted(rng.sample(range(W + 1), 2)); y, Y = sorted(rng.sample(range(Ht + 1), 2)); w = (x, y, X - x, Y - y)
        if W > 20 and rng.random() < .8: w = (x, y, min(X - x, rng.randint(5, 30)), min(Y - y, rng.randint(5, 30)))
        if w in seen or cut(*w): continue
        seen.add(w); got.append(w)
    got.sort(key=load_, reverse=True); yield from got[:n - n // 2]; rest = got[n - n // 2:]; yield from rng.sample(rest, min(n // 2, len(rest)))

def read(path):
    sys.path.insert(0, str(H)); sys.modules.setdefault("扫", sys.modules[__name__]); spec = importlib.util.spec_from_file_location("候选式", path); m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m); return m
def _work(job):
    i, n, path = job; r = ROWS[i]; f = CAND.式; out = []; big = 12 if len(r["机"]) > 30 else 1
    for w in windows(r, n * big, random.Random(i * 7 + 1)):
        try: v = f(块(r, w))
        except Exception as e: v = {"出错 " + repr(e)[:80]: -9e9}
        if v is None: continue
        for name, s in (v.items() if isinstance(v, dict) else [("式", v)]):
            if s is not None: out.append((name, s, r["src"], w))
    return out
ROWS = CAND = None
def scan(path, n=24, procs=11, names=SOURCES):
    global ROWS, CAND
    ROWS, CAND, t0 = load(names), read(path), time.monotonic(); tab = defaultdict(list)
    with get_context("fork").Pool(procs) as p:
        for out in p.imap_unordered(_work, [(i, n, path) for i in range(len(ROWS))], chunksize=32):
            for name, *rest in out: tab[name].append(rest)
    print(f"真图 {len(ROWS)}，窗合计 {max(map(len, tab.values()), default=0)} 起，秒 {time.monotonic() - t0:.0f}"); bad = 0
    for name, rows in sorted(tab.items()):
        rows.sort(key=lambda t: (t[0], t[1])); neg = [t for t in rows if t[0] < -1e-9]; bad += len(neg)
        print(f"{name}：适用 {len(rows)} 窗（{len({t[1] for t in rows})} 图），最小余量 {rows[0][0]:g}，违反 {len(neg)}，余量 0～1 的 {sum(-1e-9 <= t[0] <= 1 for t in rows)}"); [print("   ", f"{t[0]:g}", t[1], ",".join(map(str, t[2]))) for t in rows[:5]]
    return bad
if __name__ == "__main__":
    a = sys.argv[1:]
    if "--看" in a:
        i = a.index("--看"); r = next(r for r in load() if r["src"] == a[i + 1] or r["src"].startswith(a[i + 1])); k = 块(r, tuple(map(int, a[i + 2].split(",")))) if len(a) > i + 2 else 块(r)
        print(k.源, k.窗, "墙", [s for s, v in k.墙.items() if v], "自供", k.自供, "内桩", k.内桩); print(k.画()); print("式", read(a[0]).式(k)); sys.exit()
    sys.exit(bool(scan(a[0], int(a[1]) if len(a) > 1 else 24, int(a[2]) if len(a) > 2 else 11, tuple(a[3].split(",")) if len(a) > 3 else SOURCES)))
