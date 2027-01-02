"""撞 C06 的（甲）类双口整圈：环长、支路元件随机，投种正好 L+3 或略多，乱堵乱换后应当每 tick 出 2 件荞花粉末。用法 撞整圈.py 进程 秒 种子起点 [少投几粒]"""
import sys; from 撞半圈 import *
def make(seed):
    g = random.Random(seed); cx, cy = 20, 24; a, e, b = g.randint(0, 8), g.randint(0, 6), g.randint(0, 6); r0 = g.randint(0, 3); r1 = g.randint(r0 + 1, 4); py = cy + 6 + g.randint(0, 5); p_in, r, c_in = g.randint(0, 4), g.randint(0, 4), g.randint(0, 4); start = []
    bx, by = cx + 5 + a + 2 + e, cy + r0 - 2; kx = bx + 5 + g.randint(1, 4); rows = [{"名": "C", "种类": ["制造", "采种机", "右"], "位置": [cx, cy]}, {"名": "A", "种类": ["制造", "种植机", "左"], "位置": [cx, py]}, {"名": "B", "种类": ["制造", "种植机", "右"], "位置": [bx, by]}, {"名": "K", "种类": ["制造", "粉碎机", "右"], "位置": [kx, by + 1]}, {"名": "核", "种类": ["协议核心", "上下"], "位置": [kx + 5, by - 2]}]
    CA = line((cx + 5, cy + r1), (cx + 5 + a, cy + r1), (cx + 5 + a, py + p_in), (cx + 5, py + p_in)); CB = line((cx + 5, cy + r0), (bx - 1, cy + r0)); AC = line((cx - 1, py + r), (cx - 1 - b, py + r), (cx - 1 - b, cy + c_in), (cx - 1, cy + c_in)) if b else line((cx - 1, py + r), (cx - 1, cy + c_in)); BK = line((bx + 5, by + 2), (kx - 1, by + 2)) if kx - 1 >= bx + 5 else None
    parts = [(CA, "左", "左", "荞花种子"), (CB, "左", "右", "荞花种子"), (AC, "右", "右", "荞花"), (BK, "左", "右", "荞花")] + [(line((kx + 3, by + 1 + j), (kx + 4, by + 1 + j)), "左", "右", "荞花粉末") for j in (0, 2)]; cells_all = [c for p in parts for c in p[0]]
    if len(set(cells_all)) < len(cells_all): return None
    used, n = set(cells_all), 0; rect = {"C": (cx, cy, 5), "A": (cx, py, 5), "B": (bx, by, 5), "K": (kx, by + 1, 3), "核": (kx + 5, by - 2, 9)}; body = {(x + i, y + j) for x, y, s in rect.values() for i in range(s) for j in range(s)}
    if body & used or len(body) < 75 + 9 + 81 or max(x for x, _ in body) > 69: return None
    for cells, f, l, item in parts:
        for t in lay(cells, f, l):
            x, y = t["位置"]; i, o = t["种类"][1:]; side = [s for s in STEP if s not in (i, o)]
            if i == OPP[o] and g.random() < .5:
                if g.random() < .5 and not any((x + STEP[s][0], y + STEP[s][1]) in used | body for s in side): t = {"种类": ["桥接器", "上"], "位置": [x, y]}
                else: t = {"种类": ["物品准入口", o], "位置": [x, y], "名": f"准{n}"}; start.append(["放行", f"准{n}", item]); n += 1
            rows.append(t)
    full = body | used
    for mx, my, s in [rect[k] for k in "CABK"]:
        spots = [(x, y) for x in range(mx - 6, mx + s + 5) for y in range(my - 6, my + s + 5) if not {(x + i, y + j) for i in (-1, 0, 1, 2) for j in (-1, 0, 1, 2)} & full and x - 5 < mx + s and mx < x + 7 and y - 5 < my + s and my < y + 7 and 0 <= x < 68 and 0 <= y < 68]
        if not spots: return None
        p = g.choice(spots); rows.append({"种类": ["供电桩"], "位置": list(p)}); full |= {(p[0] + i, p[1] + j) for i in (0, 1) for j in (0, 1)}
    return len(CA) + len(AC), rows, start
def one(job):
    seed, less = job; got = make(seed)
    if not got: return seed, "摆不下", None
    L, rows, start = got; extra = random.Random(seed).choice((0, 0, 1, 3)) if not less else -less; n = L + 3 + extra
    if n > 50: return seed, "门槛超 50 粒", None
    f = H / f"整_{seed}.json"; f.write_text(json.dumps({"版本": 1, "施工": rows, "开局": start + [["放货", "A", "荞花种子", n]]}, ensure_ascii=False)); r = subprocess.run([str(RUN), str(f), "", "荞花粉末=40", str(seed), "6"], capture_output=True, text=True); f.unlink(); R = [json.loads(x) for x in r.stdout.splitlines()]
    if not R or "合计" not in R[-1]: return seed, "没跑成", r.stderr[-200:]
    return seed, "坏" if R[-1]["合计"]["不达标"] or R[0]["起步"][0] < 40 - 1e-9 else "好", (L, extra, R[0]["起步"], R[-1]["最差每160步"])
if __name__ == "__main__":
    k, limit, s0 = int(sys.argv[1]), float(sys.argv[2]), int(sys.argv[3]); less = int(sys.argv[4]) if len(sys.argv) > 4 else 0; t0 = time.time(); T, ex = Counter(), []
    with get_context("fork").Pool(k) as p:
        for s, key, info in p.imap_unordered(one, ((s, less) for s in range(s0, s0 + 10**6))):
            T[key] += 1
            if key in ("坏", "没跑成") and len(ex) < 5: ex.append((s, key, info))
            if time.time() - t0 > limit: p.terminate(); break
    print("少投", less, dict(T)); [print("   ", e) for e in ex]
