"""C15 报的旧分块独有新增 241/3：按底账的号找回原块，问取整压扁（定额加到 120）和二维格边价。另把 R10 之后换上的另一稿报的 10 块只报尺寸。"""
import sys, pickle; sys.argv = ["比最强.py", "8"]
src = open(__file__.replace("独有块", "比最强")).read().split("old = {}")[0]; exec(src.replace("work=30", "work=120"))
D = {d["号"]: d for d in pickle.load(open(B / "00-Claude-检查方案与门禁/底账/分块.pkl", "rb"))}; d = D["241/3"]; print({k: v for k, v in d.items() if k != "过"}, V.eval_contract_dict(d), flush=True); print(d["过"])
key = lambda e: (e["W"], e["H"], tuple(e["xy"]), tuple(sorted(e["规格"].items())), tuple(sorted(map(repr, e["过"])))); hit = None
for i, r in enumerate(rolls()):
    for j, q in enumerate(r["分法"].children):
        if (q.frame.w, q.frame.h, q.frame.x, q.frame.y) == (d["W"], d["H"], *d["xy"]) and key(plain(q)) == key(d): hit = hit or (i, j, q)
print("对应", hit and hit[:2], flush=True)
if hit: print(V.eval_contract_dict(plain(hit[2])), others(hit[2]), flush=True)
