"""候选脚本和另写的一份逐个比：真图窗、真图改写成合同（给准、整边；自供、借桩）、旧分块和死活题、五五七。转换用候选脚本的（已逐行读过），核心各算各的。
用法 比两份.py 进程 每图窗数"""
import sys, json, pickle, random; from collections import Counter, defaultdict; from multiprocessing import get_context; from pathlib import Path
B = Path(__file__).resolve().parents[2]; sys.dont_write_bytecode = True; sys.path[:0] = [str(Path(__file__).parent), str(B / "复算/C15"), str(B / "复算/C20"), str(B / "00-Claude-检查方案与门禁")]; import 扫, c15_check as V, c20_check as Q, 独立C15 as A, 独立C20 as C; from blocks.catalog import SPECS
G15, G20 = V.eval_c15_both_axes, Q.eval_c20_both; seen = []
def w15(*a): v = G15(*a); seen.append(("C15", v, A.both(*a), A.both(*a, limit=False))); return v
def w20(*a, **k): v = G20(*a, **k); seen.append(("C20", v, C.both(*a, k["check_self"], k["check_powered"]), None)); return v
V.eval_c15_both_axes, Q.eval_c20_both = w15, w20
def plain(k):
    """真图窗写成合同：机器按规格表，核心、箱、取货口在窗里的不要。"""
    if k.定 or not k.机 or any(m.规格 not in SPECS for m in k.机): return None
    dd = {"上": (0, -1), "右": (1, 0), "下": (0, 1), "左": (-1, 0)}; own = {(m.x + a, m.y + b): j for j, m in enumerate(k.机) for a in range(m.w) for b in range(m.h)}; got = defaultdict(Counter)
    for x, y, s, g, v, *_ in k.r["流"]:
        p = x - k.x0, y - k.y0; q = p[0] + dd[s][0], p[1] + dd[s][1]
        if v and p in own: got[own[p]]["出", g] += v
        if v and q in own: got[own[q]]["进", g] += v
    if any(dict(got[j]) != {(io, g): v for io, side in (("进", "进货"), ("出", "出货")) for g, v, _ in SPECS[m.规格][side]} for j, m in enumerate(k.机)): return None
    return dict(W=k.W, H=k.H, xy=(0 if k.墙["左"] else 20, 0 if k.墙["上"] else 20), root=((0 if k.墙["左"] else 20) + k.W if k.墙["右"] else 3000, (0 if k.墙["上"] else 20) + k.H if k.墙["下"] else 3000), 规格=dict(Counter(m.规格 for m in k.机)), 箱=0, 墙口=[], 配额={}, 核=None, 空地=[(x, y, 1, 1) for x, y in k.空地格]), [(t.边, t.向, t.货, t.速, t.格, t.格) for t in k.过 if t.速]
def work(job):
    kind, x, n = job; out = []
    def take(tag): out.extend((tag, *s) for s in seen); seen.clear()
    if kind == "图":
        for w in 扫.windows(x[1], n, random.Random(x[0] * 7 + 3)):
            k = 扫.块(x[1], w); V.式(k); Q.式(k); take(("窗", x[1]["src"], w)); p = plain(k)
            if p:
                for how in ("准", "整边"):
                    for mode in (["relaxed_shared_pool"] if k.有电 else []) + (["self_contained"] if k.自供 else []) or ["relaxed_ignore"]:
                        d = dict(p[0], 供电=mode, 过=p[1] if how == "准" else [(s, io, g, v, 0, (k.H if s in "左右" else k.W) - 1) for s, io, g, v, *_ in p[1]]); V.eval_contract_dict(d); Q.eval_contract_dict(d); take((how, x[1]["src"], w))
    else: V.eval_contract_dict(x); Q.eval_contract_dict(x); take(("题", x["号"], x.get("真", "")))
    return out
if __name__ == "__main__":
    n, each = int(sys.argv[1]), int(sys.argv[2]); D = B / "00-Claude-检查方案与门禁/底账"; jobs = [("图", (i, r), each) for i, r in enumerate(扫.load())] + [("题", d, 0) for d in pickle.load(open(D / "分块.pkl", "rb")) + pickle.load(open(D / "死题.pkl", "rb"))]; T = Counter(); diff = []; kill = []; dead = defaultdict(list)
    with get_context("fork").Pool(n) as p:
        for o in p.imap_unordered(work, jobs, chunksize=8):
            for tag, c, a, b, full in o:
                if a is None and b in (None, {}) or a == {} and b == {}: T[c, tag[0], "不适用"] += 1; continue
                T[c, tag[0], "同" if a == b else "不同"] += 1; low = min(a.values()) if isinstance(a, dict) else a; mine = min([v for v in (b.values() if isinstance(b, dict) else [b, full]) if v is not None], default=0)
                if a != b and len(diff) < 5: diff.append((tag, c, a, b))
                if tag[0] != "题": T[c, tag[0], "余量 0"] += low == 0; kill += [(tag, c, a, b, full)] if min(low, mine) < 0 else []
                elif low < 0: dead[c, tag[2] or "旧分块"].append(tag[1])
                if tag[0] == "题" and full is not None and full < 0 <= low: dead[c, "每台都问才多拦"].append(tag[1])
    for k in sorted(T): print(k, T[k])
    print("两份不同", diff); print("误杀", len(kill), kill[:4])
    for k, v in dead.items(): print(k, len(v), v[:12])
