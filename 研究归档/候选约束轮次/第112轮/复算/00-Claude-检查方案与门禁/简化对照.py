"""保最优简化的前后对照：给改前、改后两份施工清单，查会不会偷偷变差。
用法 简化对照.py 改前.json 改后.json [成品=每160步件数,..] [轮数=12]
1 空矩形   最大空矩形的 (面积, 短边) 不许降；新占了哪些格全列出来（只删不加才自动安全）
2 通道     端口正对紧贴自动成通道。列出消失的和新冒出来的；新冒出来的每条都要在证明里交代
3 建造     准入口要有依靠：同一张蓝图里带子最后建，只靠带子撑着的准入口要分张先建带子。整图大于 50×50 时，跨张的依靠另查
4 运行     两份各跑同一批种子的乱堵乱换（甲乙丙丁），比最差产率。改后更差就是反例；没更差不算证明
这四项是找反例用的。简化要过关，靠的是“任意合格布局都能这样改、改完仍合格”的证明。"""
import json, subprocess, sys; from collections import Counter; from pathlib import Path
H = Path(__file__).resolve().parent; RUN = H / "压测/target/release/stress"; S = ("上", "右", "下", "左"); STEP = dict(zip(S, ((0, -1), (1, 0), (0, 1), (-1, 0)))); OPP = dict(zip(S, ("下", "左", "上", "右"))); N = 70
SIZE = {**dict.fromkeys(("粉碎机", "精炼炉", "配件机", "塑形机"), (3, 3)), **dict.fromkeys(("采种机", "种植机"), (5, 5)), **dict.fromkeys(("研磨机", "封装机", "灌装机"), (6, 4))}
def units(path):
    """[(种类, x, y, w, h, 端口集 {(x,y,边,进出)})]"""
    out = []
    for u in json.load(open(path))["施工"]:
        k = u["种类"]; x, y = u["位置"]; t = k[0]; w = h = 1; ports = set(); edge = lambda s: [(x + a, y if s == "上" else y + h - 1, s) for a in range(w)] if s in "上下" else [(x if s == "左" else x + w - 1, y + a, s) for a in range(h)]
        if t == "制造": w, h = SIZE[k[1]] if k[2] in "上下" else SIZE[k[1]][::-1]; ports = {(*e, "出") for e in edge(k[2])} | {(*e, "进") for e in edge(OPP[k[2]])}
        elif t == "协议储存箱": w = h = 3; ports = {(*e, "出") for e in edge(k[1])} | {(*e, "进") for e in edge(OPP[k[1]])}
        elif t == "供电桩": w = h = 2
        elif t == "仓库取货口": w, h = (3, 1) if k[1] == "上" else (1, 3); ports = {(*edge(k[1])[1], "出")}
        elif t == "协议核心":
            w = h = 9; a, b = (("上", "下"), ("左", "右"))[k[1] == "左右"], (("左", "右"), ("上", "下"))[k[1] == "左右"]; ports = {(*edge(s)[i], "出") for s in a for i in (1, 4, 7)} | {(*edge(s)[i], "进") for s in b for i in range(1, 8)}
        elif t == "传送带": ports = {(x, y, k[1], "进"), (x, y, k[2], "出")}
        elif t == "桥接器": ports = {(x, y, s, io) for s in S for io in "进出"}
        elif t == "分流器": ports = {(x, y, s, "进" if s == k[1] else "出") for s in S}
        elif t == "汇流器": ports = {(x, y, s, "出" if s == k[1] else "进") for s in S}
        elif t == "物品准入口": ports = {(x, y, OPP[k[1]], "进"), (x, y, k[1], "出")}  # 参数是出货方向
        out.append((t, x, y, w, h, frozenset(ports)))
    return out
cells = lambda us: {(x + a, y + b) for _, x, y, w, h, _ in us for a in range(w) for b in range(h)}
MOVE = {"传送带", "桥接器", "分流器", "汇流器", "物品准入口"}
def biggest(us):
    full, best = cells(us), (0, 0, None); up = [0] * N
    for y in range(N):
        up = [0 if (x, y) in full else up[x] + 1 for x in range(N)]
        for x in range(N):
            h = up[x]
            for w in range(1, N - x + 1):
                h = min(h, up[x + w - 1])
                if h < 6: break
                if w >= 6 and (w * h, min(w, h)) > best[:2]: best = (w * h, min(w, h), (x, y - h + 1, w, h))
    return best
def links(us):
    who = {(px, py, s, io): (i, t) for i, (t, *_, ps) in enumerate(us) for px, py, s, io in ps}; out = set()
    for (x, y, s, io), (i, t) in who.items():
        if io == "出":
            d = who.get((x + STEP[s][0], y + STEP[s][1], OPP[s], "进"))
            if d and d[0] != i and (t in MOVE or d[1] in MOVE): out.add((x, y, s, t, d[1]))
    return out
def gates(us):
    who = {(px, py, s, io): t for t, *_, ps in us for px, py, s, io in ps}; bad = []
    for t, x, y, *_, ps in us:
        if t == "物品准入口":
            near = [who.get((a + STEP[s][0], b + STEP[s][1], OPP[s], "进" if io == "出" else "出")) for a, b, s, io in ps]
            if not any(n and n != "传送带" for n in near): bad.append((x, y, [n for n in near if n]))
    return bad
def stress(path, goods, rounds):
    r = subprocess.run([str(RUN), path, "源矿,蓝铁矿", goods, "1", str(rounds)], capture_output=True, text=True); L = [json.loads(x) for x in r.stdout.splitlines()]; return (L[0], L[-1]) if L else r.stderr[-300:]
if __name__ == "__main__":
    a, b = sys.argv[1:3]; A, B = units(a), units(b); ea, eb = biggest(A), biggest(B)
    print("1 空矩形", ea, "→", eb, "没降" if eb[:2] >= ea[:2] else "降了！"); new, gone = cells(B) - cells(A), cells(A) - cells(B); print("  新占", len(new), sorted(new)[:30], "腾出", len(gone))
    la, lb = links(A), links(B); print("2 通道 消失", len(la - lb), "新冒出", len(lb - la), sorted(lb - la)[:12]); print("3 只靠带子撑的准入口 前", gates(A), "后", gates(B))
    xs = [c[0] for c in cells(B)]; ys = [c[1] for c in cells(B)]; print("  整图", max(xs) - min(xs) + 1, "×", max(ys) - min(ys) + 1, "须分张" if max(max(xs) - min(xs), max(ys) - min(ys)) >= 50 else "一张放得下")
    if len(sys.argv) > 3:
        n = int(sys.argv[4]) if len(sys.argv) > 4 else 12
        for t, p in (("前", a), ("后", b)): print("4 运行", t, *map(str, stress(p, sys.argv[3], n)))
