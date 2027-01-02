"""随机小合同：外口一条条给定速率、只给窗口，不可拆。C15 判死的，逐个问小格反例机摆不摆得出；摆出来就是误杀。没判死又靠近边界的也抽着问，看它松不松。
用法 撞C15.py 进程 秒 种子起点"""
import sys, random, time; from collections import Counter; from multiprocessing import get_context; from pathlib import Path
B = Path(__file__).resolve().parents[2]; sys.dont_write_bytecode = True; sys.path[:0] = [str(Path(__file__).parent), str(B / "00-Claude-检查方案与门禁")]; import 独立C15 as A; from 小格 import 小格, 自核, RECIPE, SIZE, STEP, OPP
REC = [r for r in RECIPE if r.split(":")[0] not in ("封装机", "灌装机")]
def make(g):
    W, H = g.randint(3, 7), g.randint(3, 10); wall = {s: g.random() < .35 for s in "上下左右"}; op = [s for s in wall if not wall[s]]; n = g.choice((1, 1, 2, 2, 3)); ms = [g.choice(REC) for _ in range(n)]
    if not op: return None
    net = Counter()
    for r in ms:
        for a, v in RECIPE[r][0].items(): net[a] -= round(20 * v)
        for a, v in RECIPE[r][1].items(): net[a] += round(20 * v)
    pins = []
    def put(io, it, v):
        while v > 0: q = min(v, g.choice((20, 20, 20, 15, 10, 5))); pins.append((g.choice(op), io, it, q)); v -= q
    for it, v in net.items(): put("出" if v > 0 else "进", it, abs(v))
    for it in g.sample(sorted({x for r in ms for side in RECIPE[r] for x in side} | {"源矿", "砂叶粉末"}), g.choice((0, 1, 1, 2))): v = g.choice((5, 10, 20, 20, 40)); put("进", it, v); put("出", it, v)
    out = []
    for i, (s, io, it, v) in enumerate(pins): span = H if s in "左右" else W; a = g.randrange(span); wide = g.random() < .6; out.append((s, io, it, v, 0 if wide else a, span - 1 if wide else min(span - 1, a + g.randint(0, 3)), i))
    return W, H, wall, ms, out
def ask(W, H, wall, ms, pins, sec):
    """每条外口整条落在自己窗口里的一格。"""
    n = Counter(ms); z = 小格(W, H, 墙="".join(s for s in wall if wall[s]), 型=dict(n), 供="不管", 专带=False, 满载=True, 禁桥=False); extra = {it for *_, it, _, _, _, _ in [(0, p[2], 0, 0, 0, 0) for p in pins]} - set(z.goods)
    if extra: return None
    for r, k in n.items(): z.m.add(z.台(r) == k)
    at = {}
    for s, io, it, v, lo, hi, i in pins:
        row = []
        for p in range(lo, hi + 1): b = z.m.new_bool_var(""); row.append(b); at.setdefault((s, io, it, p), []).append((b, v))
        z.m.add_exactly_one(row)
    for s in "上下左右":
        if wall[s]: continue
        for p in range(H if s in "左右" else W):
            c = {"上": (p, 0), "下": (p, H - 1), "左": (0, p), "右": (W - 1, p)}[s]; o = (c[0] + STEP[s][0], c[1] + STEP[s][1])
            for it in z.goods:
                for io, var in (("出", z.f.get((c, s, it), 0)), ("进", z.f.get((o, OPP[s], it), 0))): z.m.add(var == sum(b * v for b, v in at.get((s, io, it, p), [])))
    r = z.解(sec, 1, 省=False); return r if isinstance(r, str) else ("有解", 自核(r))
def work(seed):
    g = random.Random(seed); q = make(g)
    if not q: return "不成题", None
    W, H, wall, ms, pins = q; units = [(r, *((6, 4) if SIZE[r.split(":")[0]] == (6, 4) else SIZE[r.split(":")[0]]), {a: round(20 * v) for a, v in RECIPE[r][0].items()}, {a: round(20 * v) for a, v in RECIPE[r][1].items()}) for r in ms]; v = A.both(W, H, wall, set(), pins, units, 0, [], [], None, limit=False)
    if v is None: return "不适用", None
    if any(p[2] not in {x for r in ms for side in RECIPE[r] for x in side} for p in pins): return "过路货不在机型里", None      # 反例机只认机型里的货
    if v >= 0 and g.random() > .15: return "没判死，没问", None
    r = ask(W, H, wall, ms, pins, 20); return f"{'判死' if v < 0 else '没判死'}→{r if isinstance(r, str) else r[0] if not r[1] else '有解但自核不过'}", (seed, q, v, r)
if __name__ == "__main__":
    n, limit, s0 = int(sys.argv[1]), float(sys.argv[2]), int(sys.argv[3]); T, ex, t = Counter(), [], time.time()
    with get_context("fork").Pool(n) as p:
        for k, info in p.imap_unordered(work, range(s0, s0 + 10**7), chunksize=4):
            T[k] += 1
            if k.startswith("判死→有解") and len(ex) < 4: ex.append(info)
            if time.time() - t > limit: p.terminate(); break
    print(dict(T)); [print("误杀", e) for e in ex]
