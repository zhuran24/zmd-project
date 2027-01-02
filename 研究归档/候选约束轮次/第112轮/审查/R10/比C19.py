"""自己写的 C19 和候选脚本在真图窗上逐个比。用法 比C19.py 进程 每图窗数"""
import sys, random; from collections import Counter; from multiprocessing import get_context; from pathlib import Path
B = Path(__file__).resolve().parents[2]; sys.dont_write_bytecode = True; sys.path[:0] = [str(Path(__file__).parent), str(B / "复算/C19"), str(B / "00-Claude-检查方案与门禁")]; import 扫, c19_check as V, 独立C19 as M
def work(job):
    i, r, n = job; out = []
    for w in 扫.windows(r, n, random.Random(i * 3 + 2)): k = 扫.块(r, w); out.append((r["src"], w, V.式(k), M.式(k)))
    return out
if __name__ == "__main__":
    P = 扫.load(); n = int(sys.argv[1]); T = Counter(); ex = []
    with get_context("fork").Pool(n) as p:
        for o in p.imap_unordered(work, [(i, r, int(sys.argv[2])) for i, r in enumerate(P)], chunksize=16):
            for s, w, a, b in o:
                if not a or not b: T["只有一边适用" if bool(a) != bool(b) else "都不适用"] += 1; continue
                x = sorted(round(v) for q, v in a.items() if v is not None and q.startswith(("C19a_双", "C19a_对", "C19b")) ); y = sorted(round(b[d + e]) for d in "横竖" for e in ("a1", "a2", "b") if d + e in b); ok = set(y) <= set(x) and set(x) <= set(y) or len(x) != len(y); T["同" if ok and len(x) == len(y) else "项数不同" if len(x) != len(y) else "不同"] += 1
                if x != y and len(ex) < 4: ex.append((s, w, a, b))
    print(dict(T)); [print(e) for e in ex]
