"""把两批“题”（没有图，只有框、台数、四边货流、设施）转成中性格式，给 咬合.py 用。留出件不碰。
分块.pkl  866 张不重复整厂分法里有机器的 4,169 块，带压扁倍率（大于 1 即现行横竖压扁判死；浮点诊断）
死题.pkl  A5 里有独立证明的死题和活题，带 V7 有没有拦住"""
import json, pickle, sys; from pathlib import Path
H = Path(__file__).resolve().parent; C = Path("~/zmd-work/runs/约束与任务制-20261230"); sys.dont_write_bytecode = True
sys.path[:0] = [str(C / "C1/密块诊断")]
from 普查 import R, D as DD
from blocks.contract import BlockContract
def plain(c, **more):
    f = c.frame; return dict(W=f.w, H=f.h, xy=(f.x, f.y), root=tuple(c.root), 规格=dict(c.specs), 箱=len(c.boxes), 供电=c.power.mode, 过=[(p.side, p.io, p.item, p.rate, p.window[0] - (f.y if p.side in "左右" else f.x), p.window[1] - (f.y if p.side in "左右" else f.x)) for p in c.pins],
        墙口=[(w.side, w.start, w.ore) for w in c.walls], 配额=dict(c.quota or ()), 核=None if not c.core else (c.core.xy, c.core.axis, [tuple(o) for o in c.core.outputs], [tuple(l) for l in c.core.inputs]), 空地=[(r.x - f.x, r.y - f.y, r.w, r.h) for r in c.reserves], **more)
rows = pickle.load(open(DD / "普查.pkl", "rb")); out = [plain(R[x["卷"]]["分法"].children[x["块"]], 号=f"{x['卷']}/{x['块']}", 批=R[x["卷"]]["批"], 占=x["占"], 空=x["空"], 压=max([v for v in (x["横"], x["竖"], x["合"]) if v is not None], default=0)) for x in rows]
pickle.dump(out, open(H / "底账/分块.pkl", "wb")); print("分块", len(out), "压扁判死", sum(x["压"] > 1 + 1e-7 for x in out))
import csv
J = json.load(open(C / "A/局部否证/结果/逐层.json")); true = {r["题"]: r for r in csv.DictReader(open(C / "A/局部否证/逐条逐层表.tsv"), delimiter="\t")}; dead = []
def contract(v):
    if isinstance(v, dict):
        if "框" in v and "规格" in v: return v
        for x in v.values():
            got = contract(x)
            if got: return got
items = J["题"].items()
for name, v in items:
    q, t = contract(v), true.get(name)
    if q and t: dead.append(plain(BlockContract.from_dict(q), 号=name, 真={"死": "死", "活": "活"}.get(t["真值"], "未"), 拦=t["V7 总判"].startswith(("真否", "V7 自判死"))))
pickle.dump(dead, open(H / "底账/死题.pkl", "wb")); print("死题库", len(dead), "／", len(true), "死", sum(d["真"] == "死" for d in dead), "漏", sum(d["真"] == "死" and not d["拦"] for d in dead), "没接上", set(true) - {d["号"] for d in dead})
