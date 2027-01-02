"""撞 C05：候选自带的胶囊厂见证图，把分汇包络以外的直带随机换成准入口（不设放行）或桥（两侧没有端口贴着时），格数不变。
条文许可这两种件，门槛不看元件数，所以应当仍然每 160 步 3 个。另有一档专门换分流器到汇流器之间的直带，使各支元件数不等，当对照。
用法 撞C05.py 进程 秒 种子起点 [坏]"""
import json, os, random, subprocess, sys, time; from collections import Counter; from multiprocessing import get_context; from pathlib import Path
H = Path(__file__).resolve().parent; B = H.parents[1]; RUN = B / "00-Claude-检查方案与门禁/压测/target/release/stress"; SIM = "~/zmd-work/local-native-bins/endfield-sim"; SRC = B / "候选/scripts/c05_witness_70x70.json"
STEP = {"上": (0, -1), "右": (1, 0), "下": (0, 1), "左": (-1, 0)}; OPP = {"上": "下", "下": "上", "左": "右", "右": "左"}
def expand():
    d = json.load(open(SRC)); o = json.loads(subprocess.run([SIM, str(SRC)], capture_output=True, text=True).stdout)["摆件"]; named = {r["名"]: r for r in d["施工"] if r.get("名") and "种类" in r}; rows = []
    for u in o:
        if u.get("名") in named: rows.append(dict(named[u["名"]], 位置=u["矩形"][:2])); continue
        k = u["种类"]; p = {(("出" if q["出"] else "进")): q["边"] for q in u["端口"]} if k in ("传送带", "物品准入口") else {}
        if k == "传送带": kind = ["传送带", p["进"], p["出"]]
        elif k == "供电桩": kind = ["供电桩"]
        elif k == "桥接器": kind = ["桥接器", "上"]
        elif k == "物品准入口": kind = [k, p["出"]]
        elif k == "分流器": kind = [k, next(q["边"] for q in u["端口"] if not q["出"])]
        elif k == "汇流器": kind = [k, next(q["边"] for q in u["端口"] if q["出"])]
        else: raise ValueError(k)
        rows.append({"种类": kind, "位置": u["矩形"][:2]})
    ports = {(*q["格"], q["边"]) for u in o for q in u["端口"]}; return rows, d.get("开局", []), ports
ROWS, START, PORTS = expand(); AT = {tuple(r["位置"]): i for i, r in enumerate(ROWS)}
def env():
    """分流器到汇流器之间的带子下标。从每个分流器出口顺着走，走到汇流器的才算。"""
    got = set()
    for r in ROWS:
        if r["种类"][0] != "分流器": continue
        for s in STEP:
            if s == r["种类"][1]: continue
            x, y = r["位置"]; c, walk = (x + STEP[s][0], y + STEP[s][1]), []
            while c in AT and ROWS[AT[c]]["种类"][0] == "传送带": walk.append(AT[c]); o = ROWS[AT[c]]["种类"][2]; c = (c[0] + STEP[o][0], c[1] + STEP[o][1])
            if c in AT and ROWS[AT[c]]["种类"][0] == "汇流器": got |= set(walk)
    return got
INNER = env()
def one(job):
    seed, bad = job; g = random.Random(seed); rows = [dict(r) for r in ROWS]; rate = g.choice((.1, .3, .6)); n = 0
    for i, r in enumerate(rows):
        k = r["种类"]
        if k[0] != "传送带" or k[1] != OPP[k[2]] or (i in INNER) != bad or g.random() > (rate if not bad else .4): continue
        x, y = r["位置"]; side = [s for s in STEP if s not in k[1:]]; free = not any((x + STEP[s][0], y + STEP[s][1], OPP[s]) in PORTS for s in side); rows[i] = {"种类": ["桥接器", "上"] if free and g.random() < .5 else ["物品准入口", k[2]], "位置": [x, y]}; n += 1
    f = H / f"厂_{seed}.json"; f.write_text(json.dumps({"版本": 1, "施工": rows, "开局": START}, ensure_ascii=False)); r = subprocess.run([str(RUN), str(f), "蓝铁矿", "精选荞愈胶囊=3", str(seed), "4"], capture_output=True, text=True); f.unlink(); L = [json.loads(x) for x in r.stdout.splitlines()]
    if not L or "合计" not in L[-1]: return seed, "没跑成 " + (r.stderr[-120:] if not L else str(L[-1])[:80]), n, None
    return seed, "坏" if L[-1]["合计"]["不达标"] or L[0]["起步"][0] < 3 - 1e-9 else "好", n, (L[0]["起步"], L[-1]["最差每160步"])
if __name__ == "__main__":
    k, limit, s0, bad = int(sys.argv[1]), float(sys.argv[2]), int(sys.argv[3]), len(sys.argv) > 4; t0 = time.time(); T, ex = Counter(), []; print("件", len(ROWS), "分汇包络内的带", len(INNER))
    with get_context("fork").Pool(k) as p:
        for s, key, n, info in p.imap_unordered(one, ((s, bad) for s in range(s0, s0 + 10**6))):
            T[key[:70]] += 1
            if key == "坏" and len(ex) < 6: ex.append((s, n, info))
            if time.time() - t0 > limit: p.terminate(); break
    print("换在分汇包络里（元件数不等）" if bad else "换在普通专路上", dict(T)); [print("   坏例", e) for e in ex]
