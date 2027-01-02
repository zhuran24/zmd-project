"""C15 判死、而现行初筛和连续压扁没判死的块，和手上别的检查比：取整压扁（每向定额 30）、二维格边价。都记秒数。
用法 比最强.py 线程"""
import sys, os, json, time, pickle; from pathlib import Path
B = Path(__file__).resolve().parents[2]; RUN = Path("~/zmd-work/runs"); G = RUN / "约束与任务制-20261230/C1/密块诊断"; sys.dont_write_bytecode = True; sys.path[:0] = [str(B / "审查/R04"), str(B / "复算/C15"), str(G), str(G / "格边价")]
from 强筛 import price; from blocks.rows.fixed import refute_whole; from blocks.contract import BlockContract; from 题 import rolls
import c15_check as V
def plain(q):
    f = q.frame; off = lambda p: f.y if p.side in "左右" else f.x
    return dict(W=f.w, H=f.h, xy=(f.x, f.y), root=tuple(q.root), 规格=dict(q.specs), 箱=len(q.boxes), 供电=q.power.mode, 过=[(p.side, p.io, p.item, p.rate, p.window[0] - off(p), p.window[1] - off(p)) for p in q.pins], 墙口=[(w.side, w.start, w.ore) for w in q.walls], 配额=dict(q.quota or ()), 核=None if not q.core else (q.core.xy,), 空地=[(r.x - f.x, r.y - f.y, r.w, r.h) for r in q.reserves])
def others(q):
    out = {}
    for turn in (False, True): t = time.time(); v = refute_whole(q, turn, (0, 0), 600, work=30); out["取整竖" if turn else "取整横"] = ("死" if v.dead else "没定论" if v.undecided else "放得下", round(time.time() - t, 2))
    if "死" not in (out["取整横"][0], out["取整竖"][0]):
        try: d, low, room, sec, done = price(q, int(sys.argv[1]), 3); out["格边价"] = ("死" if d else "没判死", low, room, sec)
        except Exception as e: out["格边价"] = repr(e)[:80]
    return out
old = {}
for l in open(RUN / "约束与任务制-20261230/B2/初筛与证明/3b/新_五五七.jsonl"): d = json.loads(l); old[d["键"]] = {k: v["死"] for k, v in d["层"].items()}
T = RUN / "约束与任务制-20261230/B2/初筛与证明"
for name in ("五五七", "场次"):
    hit = []
    for l in open(T / f"题/{name}.jsonl"):
        d = json.loads(l); q = BlockContract.from_dict(d["题"]); v = V.eval_contract_dict(plain(q))
        if v is not None and v < 0: hit.append((d["键"], q))
    print(name, "C15 判死", len(hit), flush=True)
    for k, q in hit: print("  ", k, tuple(q.frame), q.machines, "台 连续各层", old.get(k), others(q), flush=True)
q = rolls()[241]["分法"].children[3]; print("241/3", tuple(q.frame), q.machines, V.eval_contract_dict(plain(q)), others(q), flush=True)
