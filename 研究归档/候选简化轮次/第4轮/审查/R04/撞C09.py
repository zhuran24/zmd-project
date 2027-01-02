"""撞 C09：把真能跑的小图里几格直带换成不设限、不设放行的准入口当“改前”，原图当“改后”，逐步对拍。H3、H4 照条文重写；H1 天然满足，H2 因为没有保留的准入口也天然满足。
按 C09 第四步的对应：改前把准入口放在非带阶段最末，改后带子先后另排；离线用同一先后。用法 撞C09.py 进程 秒 种子起点 [步数]"""
import sys; from pathlib import Path; sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "R01")); from 撞C03 import *
H = Path(__file__).resolve().parent; ONE = ("传送带", "物品准入口")
def judge(n, gates):
    bad, seen = set(), set()
    def source(w):
        outs = [b for a, b in n.ch if a[0] == w[0]]; t = n.t(w)
        if t in ("制造", "协议储存箱") and len(outs) != 1: bad.add("H3 多出口")
        if t == "协议核心" and any(n.t(b) == "汇流器" for b in outs): bad.add("H3 核心接汇流器")
    for i in gates:
        v = (i, 0)
        while n.down[v] and n.t(n.down[v][0]) in ONE: v = n.down[v][0]
        if not n.down[v]: bad.add("断头"); continue
        w = n.down[v][0]; 
        if n.t(w) == "协议核心": bad.add("H4 进核心")
        if (len(n.up[w]) if n.move(w) else sum(b[0] == w[0] for _, b in n.ch)) != 1: bad.add("H4 出口端多进口")
        if n.move(w) and len(n.down[w]) > 1: seen.add("出口端是多支分流器")
        u = v; first = True; hops = 0
        while True:
            if n.move(u) and (len(n.up[u]) > 1 or len(n.down[u]) > 1): bad.add("H4 上游有分汇")
            if not n.move(u): source(u); seen.add("源头 " + n.t(u)); break
            if not n.up[u]: bad.add("断头"); break
            if n.t(u) == "分流器" and n.t(n.up[u][0]) == "分流器": bad.add("H3 分流器接分流器")
            u = n.up[u][0]; hops += 1
            if hops > 5000: bad.add("成环"); break
        seen.add("出口端 " + n.t(w))
    return bad, seen
def one(job):
    seed, steps = job; g = random.Random(seed); f, feed, goods = g.choice(BASES); doc = json.load(open(f)); rows = [dict(r) for r in doc["施工"]]; start = list(doc.get("开局", []))
    for _ in range(g.randint(0, 4)):                                    # 先让底图多几种分汇桥
        n = 网(rows); i = g.choice([i for i, r in enumerate(rows) if r["种类"][0] == "传送带"]); a, b = rows[i]["种类"][1:]; c = rows[i]["位置"]; what = g.choice(("分流器", "汇流器", "桥接器")); near = lambda s: (c[0] + STEP[s][0], c[1] + STEP[s][1])
        if what == "桥接器" and a != OPP[b] or any((*near(s), OPP[s]) in {**n.out, **n.inn} for s in SIDES if s not in (a, b)): continue
        rows[i] = {"种类": [what, {"分流器": a, "汇流器": b, "桥接器": "上"}[what]], "位置": c}
    n = 网(rows); line = [i for i, r in enumerate(rows) if r["种类"][0] == "传送带" and r["种类"][1] == OPP[r["种类"][2]]]
    good = [i for i in line if not judge(n, [i])[0]]; pool = good if good and g.random() < .6 else line; gates = g.sample(pool, min(len(pool), g.randint(1, 6))); bad, seen = judge(n, gates)
    solid, belt = [[i for i, r in enumerate(rows) if (r["种类"][0] == "传送带") == k] for k in (False, True)]; g.shuffle(solid); g.shuffle(belt); rest = [i for i in belt if i not in gates]; tmp = [H / f"临时/九{seed}_{x}.json" for x in "前后"]; tmp[0].parent.mkdir(exist_ok=True)
    swap = lambda i: {"种类": ["物品准入口", rows[i]["种类"][2]], "位置": rows[i]["位置"]}
    tmp[0].write_text(json.dumps({"版本": 1, "施工": [rows[i] for i in solid] + [swap(i) for i in belt if i in gates] + [rows[i] for i in rest], "开局": start}, ensure_ascii=False)); tmp[1].write_text(json.dumps({"版本": 1, "施工": [rows[i] for i in solid + belt], "开局": start}, ensure_ascii=False))
    r = subprocess.run([str(LOCK), *map(str, tmp), feed, goods, str(seed), str(steps)], capture_output=True, text=True, env=dict(os.environ, 同件="1")); o = json.loads(r.stdout) if r.stdout.strip() else {"崩": r.stderr[-300:]}; key = "同" if "同" in o else "不同" if "第几步不同" in o else str(o)[:150]
    if not (key == "不同" and not bad): [x.unlink() for x in tmp]
    return seed, key, sorted(bad), sorted(seen), sum(o.get("最后产出", [])) > 0, {k: v for k, v in o.items() if k != "动作"}
if __name__ == "__main__":
    n, limit, s0 = int(sys.argv[1]), float(sys.argv[2]), int(sys.argv[3]); steps = int(sys.argv[4]) if len(sys.argv) > 4 else 3000; t0 = time.time(); T, W, C, hit = Counter(), Counter(), Counter(), []
    with get_context("fork").Pool(n) as p:
        for seed, key, bad, seen, live, o in p.imap_unordered(one, ((s, steps) for s in range(s0, s0 + 10**6))):
            T["满足" if not bad else "违反", key, "有产出" if live else ""] += 1
            if len(bad) == 1: W[bad[0], key] += 1
            if not bad and key == "同": C.update(seen)
            if not bad and key == "不同": hit.append((seed, seen, o))
            if time.time() - t0 > limit: p.terminate(); break
    print("秒", round(time.time() - t0)); [print(k, v) for k, v in sorted(T.items(), key=str)]; print("只违反一条"); [print("  ", k, v) for k, v in sorted(W.items())]; print("满足且全同的碰到过"); [print("  ", v, k) for k, v in sorted(C.items())]; print("满足却不同", len(hit)); [print("  ", h) for h in hit[:12]]
