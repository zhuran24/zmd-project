"""撞 C06 的（乙）类：双口直出 H1、二分流 H2。环长、支路元件随机（直带随机换成放行本物品的准入口或桥），投种恰好取到门槛 L+4 或略多，
乱堵乱换先后之后应当仍满产。用法 撞半圈.py 进程 秒 种子起点 [少投几粒，默认 0；大于 0 是对照]"""
import json, os, random, subprocess, sys, time; from collections import Counter; from multiprocessing import get_context; from pathlib import Path
H = Path(__file__).resolve().parent; RUN = H.parents[1] / "00-Claude-检查方案与门禁/压测/target/release/stress"; STEP = {"上": (0, -1), "右": (1, 0), "下": (0, 1), "左": (-1, 0)}; OPP = {"上": "下", "下": "上", "左": "右", "右": "左"}
def lay(cells, first, last):
    """一串相邻格铺直带。first 是从哪边进第一格，last 是从哪边出最后一格。"""
    out = []
    for i, c in enumerate(cells):
        way = lambda a, b: next(s for s, (dx, dy) in STEP.items() if (a[0] + dx, a[1] + dy) == b); a = first if i == 0 else way(c, cells[i - 1]); b = last if i == len(cells) - 1 else way(c, cells[i + 1]); out.append({"种类": ["传送带", a, b], "位置": list(c)})
    return out
def line(*pts):
    out = [pts[0]]
    for q in pts[1:]:
        p = out[-1]; dx, dy = (q[0] > p[0]) - (q[0] < p[0]), (q[1] > p[1]) - (q[1] < p[1])
        while out[-1] != q: out.append((out[-1][0] + dx, out[-1][1] + dy))
    return out
def make(seed):
    g = random.Random(seed); kind = g.choice(("H1", "H2")); cx, cy = 34, 20; py = cy + 6 + g.randint(0, 5); a = g.randint(0, 9); c_out, p_in = g.randint(0, 4), g.randint(0, 4); c_in = g.randint(0, 4); rows = [{"名": "C", "种类": ["制造", "采种机", "右"], "位置": [cx, cy]}, {"名": "P", "种类": ["制造", "种植机", "左"], "位置": [cx, py]}]; start = []
    CP = line((cx + 5, cy + c_out), (cx + 5 + a, cy + c_out), (cx + 5 + a, py + p_in), (cx + 5, py + p_in)); b = g.randint(0, 6); r = g.randint(0, 2); d = g.randint(1, 6)
    if kind == "H2":
        PS = line((cx - 1, py + r), (cx - b, py + r)) if b else []; sx = cx - 1 - b; ret = line((sx, py + r - 1), (sx, cy + c_in), (cx - 1, cy + c_in)); ext = line((sx - 1, py + r), (sx - d, py + r)); rows.append({"名": "S", "种类": ["分流器", "右"], "位置": [sx, py + r]}); parts = [(CP, "左", "左", "荞花种子"), (PS, "右", "左", "荞花"), (ret, "下", "右", "荞花"), (ext, "右", "左", "荞花")]; L = len(CP) + len(PS) + 1 + len(ret); xrow, xcol = py + r, sx - d
    else:
        sx = cx - 1 - b; ret = line((cx - 1, py + r), (sx, py + r), (sx, cy + c_in), (cx - 1, cy + c_in)) if b else line((cx - 1, py + r), (cx - 1, cy + c_in)); r2 = g.randint(r + 1, 4); ext = line((cx - 1, py + r2), (cx - 1 - b - d, py + r2)); parts = [(CP, "左", "左", "荞花种子"), (ret, "右", "右", "荞花"), (ext, "右", "左", "荞花")]; L = len(CP) + len(ret); xrow, xcol = py + r2, cx - 1 - b - d
    rows.append({"名": "X", "种类": ["制造", "粉碎机", "左"], "位置": [xcol - 3, xrow - 1]}); rows.append({"名": "核", "种类": ["协议核心", "上下"], "位置": [xcol - 14, xrow - 4]}); parts.append((line((xcol - 4, xrow), (xcol - 5, xrow)), "右", "左", "荞花粉末")); used = {c for cells, *_ in parts for c in cells}; n = 0
    for cells, f, l, item in parts:
        for t in lay(cells, f, l) if cells else []:
            x, y = t["位置"]; i, o = t["种类"][1:]; side = [s for s in STEP if s not in (i, o)]
            if i == OPP[o] and g.random() < .5:
                if g.random() < .5 and not any((x + STEP[s][0], y + STEP[s][1]) in used for s in side): t = {"种类": ["桥接器", "上"], "位置": [x, y]}
                else: t = {"种类": ["物品准入口", o], "位置": [x, y], "名": f"准{n}"}; start.append(["放行", f"准{n}", item]); n += 1
            rows.append(t)
    body = {(x + i, y + j) for r_ in rows for (x, y), (w, h) in [(r_["位置"], {"采种机": (5, 5), "种植机": (5, 5), "粉碎机": (3, 3)}.get(r_["种类"][1] if len(r_["种类"]) > 1 else "", (9, 9) if r_["种类"][0] == "协议核心" else (1, 1)))] for i in range(w) for j in range(h)}
    for m, (mx, my, s) in {"C": (cx, cy, 5), "P": (cx, py, 5), "X": (xcol - 3, xrow - 1, 3)}.items():
        spots = [(x, y) for x in range(mx - 6, mx + s + 5) for y in range(my - 6, my + s + 5) if not {(x + i, y + j) for i in (-1, 0, 1, 2) for j in (-1, 0, 1, 2)} & body and x - 5 < mx + s and mx < x + 7 and y - 5 < my + s and my < y + 7 and 0 <= x < 68 and 0 <= y < 68]
        if not spots: return None
        p = g.choice(spots); rows.append({"种类": ["供电桩"], "位置": list(p)}); body |= {(p[0] + i, p[1] + j) for i in (0, 1) for j in (0, 1)}
    return kind, L, rows, start
def one(job):
    seed, less = job; got = make(seed)
    if not got: return seed, "没处立桩", None, None
    kind, L, rows, start = got; g = random.Random(seed + 9); need = L + 4; extra = g.choice((0, 0, 0, 1, 2, 5)) if not less else -less
    if need + extra > 50: return seed, "门槛超 50 粒", None, None
    f = H / f"临时_{seed}.json"; f.write_text(json.dumps({"版本": 1, "施工": rows, "开局": start + [["放货", "P", "荞花种子", need + extra]]}, ensure_ascii=False)); r = subprocess.run([str(RUN), str(f), "", "荞花粉末=20", str(seed), "6"], capture_output=True, text=True); L_ = [json.loads(x) for x in r.stdout.splitlines()]; f.unlink()
    if not L_: return seed, "组装失败", None, None
    if "合计" not in L_[-1]: return seed, str(L_[-1])[:60], kind, L
    bad = L_[-1]["合计"]["不达标"] or L_[0]["起步"][0] < 20 - 1e-9; return seed, "坏" if bad else "好" if not L_[-1]["合计"]["未入环"] else "有未入环", kind, (L, extra, L_[0]["起步"], L_[-1]["最差每160步"])
if __name__ == "__main__":
    n, limit, s0 = int(sys.argv[1]), float(sys.argv[2]), int(sys.argv[3]); less = int(sys.argv[4]) if len(sys.argv) > 4 else 0; t0 = time.time(); T, ex = Counter(), []
    with get_context("fork").Pool(n) as p:
        for s, key, kind, info in p.imap_unordered(one, ((s, less) for s in range(s0, s0 + 10**6))):
            T[kind, key[:60]] += 1
            if key == "坏" and len(ex) < 8: ex.append((s, kind, info))
            if time.time() - t0 > limit: p.terminate(); break
    print("少投", less); [print("  ", k, v) for k, v in sorted(T.items(), key=str)]; [print("   坏例", e) for e in ex]
