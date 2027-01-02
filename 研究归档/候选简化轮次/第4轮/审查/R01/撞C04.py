"""撞 C04：同一张图，改前给准入口加“每 5 tick 上限 = k”，改后不加，逐步比对。k=5 应当全同；k=4 是对照，应当经常不同。
用法 撞C04.py 进程 秒 种子起点 k"""
import sys; from 撞C03 import *; import 撞C03 as M
def one(job):
    seed, k = job; g = random.Random(seed); f, feed, goods = g.choice(BASES); doc = json.load(open(f)); rows, start = [dict(r) for r in doc["施工"]], list(doc.get("开局", [])); belts = [i for i, r in enumerate(rows) if r["种类"][0] == "传送带" and r["种类"][1] == OPP[r["种类"][2]]]; g.shuffle(belts)
    for j, i in enumerate(belts[:g.randint(1, 6)]): rows[i] = {"种类": ["物品准入口", rows[i]["种类"][2]], "位置": rows[i]["位置"], "名": f"限{j}"}; start.append(["放行", f"限{j}", g.choice(("源矿", "源石粉末", "源石粉末"))])
    a = H / f"临时/四_{seed}.json"; a.parent.mkdir(exist_ok=True); order = sorted(g.sample(range(len(rows)), len(rows)), key=lambda i: rows[i]["种类"][0] == "传送带"); a.write_text(json.dumps({"版本": 1, "施工": [rows[i] for i in order], "开局": start}, ensure_ascii=False))
    r = subprocess.run([str(LOCK), str(a), str(a), feed, goods, str(seed), "3000"], capture_output=True, text=True, env=dict(os.environ, 限速=str(k))); a.unlink(); o = json.loads(r.stdout) if r.stdout.strip() else {"崩": r.stderr[-200:]}; return seed, "同" if "同" in o else "不同" if "第几步不同" in o else str(o)[:80], sum(o.get("最后产出", [])) > 0
if __name__ == "__main__":
    n, limit, s0, k = int(sys.argv[1]), float(sys.argv[2]), int(sys.argv[3]), int(sys.argv[4]); t0 = time.time(); T = Counter()
    with get_context("fork").Pool(n) as p:
        for seed, key, live in p.imap_unordered(one, ((s, k) for s in range(s0, s0 + 10**6))):
            T[key, "有产出" if live else ""] += 1
            if time.time() - t0 > limit: p.terminate(); break
    print("上限", k, dict(T))
