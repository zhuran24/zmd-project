"""撞 C09_v2 的情形 B：整张图随机分成 1～3 张蓝图，准入口在后一张才换掉早先那张的直带；改后只留早先那格带。
模拟器不收“同格先放带再放准入口”，所以改前把旧带略去、准入口直接放在它被换上的那一刻：旧带的通道在换掉时全部消失，两侧都是单通道，不留痕迹。
情形 A（同张空格新建）也混着抽。守卫判定沿用 R04/撞C09.py 的 judge。用法 撞C09乙.py 进程 秒 种子起点 [步数]"""
import sys; from pathlib import Path; sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "R04")); import 撞C09; from 撞C09 import *
H = Path(__file__).resolve().parent
def one(job):
    seed, steps = job; g = random.Random(seed); f, feed, goods = g.choice(BASES); doc = json.load(open(f)); rows = [dict(r) for r in doc["施工"]]; start = list(doc.get("开局", []))
    for _ in range(g.randint(0, 4)):
        n = 网(rows); i = g.choice([i for i, r in enumerate(rows) if r["种类"][0] == "传送带"]); a, b = rows[i]["种类"][1:]; c = rows[i]["位置"]; what = g.choice(("分流器", "汇流器", "桥接器")); near = lambda s: (c[0] + STEP[s][0], c[1] + STEP[s][1])
        if what == "桥接器" and a != OPP[b] or any((*near(s), OPP[s]) in {**n.out, **n.inn} for s in SIDES if s not in (a, b)): continue
        rows[i] = {"种类": [what, {"分流器": a, "汇流器": b, "桥接器": "上"}[what]], "位置": c}
    n = 网(rows); line = [i for i, r in enumerate(rows) if r["种类"][0] == "传送带" and r["种类"][1] == OPP[r["种类"][2]]]
    good = [i for i in line if not judge(n, [i])[0]]; pool = good if good and g.random() < .6 else line; gates = g.sample(pool, min(len(pool), g.randint(1, 6))); bad, seen = judge(n, gates)
    m = g.randint(2, 3); sheet = {i: g.randrange(m) for i in range(len(rows))}; late = {}
    for i in gates:
        if g.random() < .75: sheet[i] = g.randrange(m - 1); late[i] = g.randrange(sheet[i] + 1, m)
    seen = set(seen) | ({"有跨张替换"} if late else set()) | ({"有同张新建"} if len(late) < len(gates) else set())
    swap = lambda i: {"种类": ["物品准入口", rows[i]["种类"][2]], "位置": rows[i]["位置"]}; before, after = [], []
    for s in range(m):
        solid, belt = [[i for i in range(len(rows)) if sheet[i] == s and (rows[i]["种类"][0] == "传送带") == k] for k in (False, True)]; g.shuffle(solid); g.shuffle(belt)
        now = [i for i in gates if late.get(i, sheet[i]) == s]; g.shuffle(now)
        before += [rows[i] for i in solid] + [swap(i) for i in now] + [rows[i] for i in belt if i not in gates]; after += [rows[i] for i in solid + belt]
    assert len(before) == len(after) == len(rows); tmp = [H / f"临时/乙{seed}_{x}.json" for x in "前后"]; tmp[0].parent.mkdir(exist_ok=True)
    for p, v in zip(tmp, (before, after)): p.write_text(json.dumps({"版本": 1, "施工": v, "开局": start}, ensure_ascii=False))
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
