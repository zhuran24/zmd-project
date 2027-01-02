"""一、自己写的和候选脚本在真图窗上逐个比。二、真图窗改写成合同再问中线推论，判死就是误杀。三、每根桩在真图里实际照到几台、几权。
用法 比真图.py 进程 每图窗数"""
import sys, random; from collections import Counter; from multiprocessing import get_context; from pathlib import Path
B = Path(__file__).resolve().parents[2]; sys.dont_write_bytecode = True; sys.path[:0] = [str(Path(__file__).parent), str(B / "候选/scripts"), str(B / "00-Claude-检查方案与门禁")]
import 扫, verify_c16 as V, 独立C16 as M; from 咬合 import 题; from blocks.catalog import SPECS
def work(job):
    i, r, n = job; diff = []; cmp = gate = app = 0; dead = []; forced = Counter(); pole = (0, 0)
    k = 扫.块(r)
    for p in k.桩: hit = [m for m in k.机 if k.盖(m, p)]; pole = max(pole[0], len(hit)), max(pole[1], sum(2 if m.w * m.h == 9 else 3 for m in hit))
    for w in 扫.windows(r, n, random.Random(i * 5 + 3)):
        k = 扫.块(r, w); a, b = V.式(k), M.both(k); cmp += a is not None or b is not None
        if (a and tuple(a.values())) != b: diff.append((r["src"], w, a, b))
        if k.定 or not k.机 or not k.有电 or any(m.规格 not in SPECS for m in k.机): continue
        q = dict(W=k.W, H=k.H, xy=(0 if k.墙["左"] else 20, 0 if k.墙["上"] else 20), 规格=dict(Counter(m.规格 for m in k.机)), 箱=0, 墙口=[], 配额={}, 核=None, 空地=[], 过=[], 号="真"); q["root"] = (q["xy"][0] + k.W if k.墙["右"] else 3000, q["xy"][1] + k.H if k.墙["下"] else 3000)
        for mode in ["shared_relaxed", *(["self_contained"] if k.自供 else [])]:
            v = V.合同式(题(dict(q, 供电=mode))); gate += 1
            if v is None: continue
            app += 1; forced[min(v.values())] += 1
            if min(v.values()) < 0: dead.append((r["src"], w, mode, v))
    return cmp, diff, gate, app, dead, forced, pole
if __name__ == "__main__":
    P = 扫.load(); n = int(sys.argv[1]); tot = Counter(); diff = []; dead = []; f = Counter(); pole = [0, 0]
    with get_context("fork").Pool(n) as p:
        for c, d, g, a, x, q, po in p.imap_unordered(work, [(i, r, int(sys.argv[2])) for i, r in enumerate(P)], chunksize=16): tot.update(比=c, 合同问=g, 合同适用=a); diff += d; dead += x; f += q; pole = [max(pole[0], po[0]), max(pole[1], po[1])]
    print(dict(tot)); print("两份不同", len(diff), diff[:3]); print("合同误杀", len(dead), dead[:3]); print("合同余量最小几档", sorted(f.items())[:6]); print("真图单桩最多照到 台、权", pole)
