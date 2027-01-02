"""独立写法和候选脚本在真图窗上逐个比。用法 比真图.py 进程 图数 每图窗数"""
import sys, random; from multiprocessing import get_context; from pathlib import Path
B = Path(__file__).resolve().parents[2]; sys.dont_write_bytecode = True; sys.path[:0] = [str(Path(__file__).parent), str(B / "候选/scripts"), str(B / "00-Claude-检查方案与门禁")]
import 独立C11C12 as M, c11_check as E, c12_check as F, 扫
def one(job):
    r, n, seed = job; out = []
    for w in 扫.windows(r, n, random.Random(seed)):
        k = 扫.块(r, w); a = M.式(k); e, f = E.extract_c11_window(k), F.extract_c12_window(k)
        out.append((r["src"], w, [round(x, 6) for x in (a["C11 一"], a["C11 二"], a["C11 三"], a["C12 单轴"], a["C12 双轴"])], [round(x, 6) for x in (min(e["m_ix"], e["m_iy"]), e["m_ii"], e["m_iii"], min(f["mx_1"], f["my_1"]), f["m_2"])]))
    return out
if __name__ == "__main__":
    P = 扫.load(); random.Random(7).shuffle(P); P = P[:int(sys.argv[2])]
    with get_context("fork").Pool(int(sys.argv[1])) as p: got = [x for o in p.imap_unordered(one, ((r, int(sys.argv[3]), i) for i, r in enumerate(P)), chunksize=8) for x in o]
    bad = [x for x in got if x[2] != x[3]]; print("窗", len(got), "不同", len(bad)); [print(x) for x in bad[:8]]; print("最小", [min(x[2][i] for x in got) for i in range(5)])
