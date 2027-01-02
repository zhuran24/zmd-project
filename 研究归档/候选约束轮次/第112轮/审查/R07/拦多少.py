"""一、把 C11 合同判定里“直顶条数 <= ⌈流量⌉ 下界之和”两句去掉（那里要上界，端口数那句已经够），重数判死；C12、C01＋C02 一并数。
二、真图窗改写成合同（机器规格、负荷和规格表一致，窗里没有核心、箱子、取货口），都是真摆得出的，判死就是误杀。口位给准一遍、只给整边一遍。
用法 拦多少.py 进程 真图张数 每图窗数"""
import sys, pickle, random, types; from collections import Counter, defaultdict; from multiprocessing import get_context; from pathlib import Path
B = Path(__file__).resolve().parents[2]; sys.dont_write_bytecode = True; sys.path[:0] = [str(B / "候选/scripts"), str(B / "00-Claude-检查方案与门禁")]
import c01_check as A, c11_check as E, c12_check as F, 扫; from 咬合 import 题; from blocks.catalog import SPECS
src = (B / "候选/scripts/c11_check.py").read_text(); two = ["            m.add(d_out <= sum(C_rig_out[ax]))\n", "            m.add(d_in <= sum(C_rig_in[ax]))\n"]; assert all(src.count(s) == 1 for s in two)
for s in two: src = src.replace(s, "")
G = types.ModuleType("改"); G.__file__ = str(B / "候选/scripts/c11_check.py"); exec(compile(src, "改", "exec"), G.__dict__)
TESTS = {"C01C02": lambda c: A.solve_contract(c, "both"), "C11 原": lambda c: E.solve_c11_contract(c), "C11 改": lambda c: G.solve_c11_contract(c), "C11 改·无口位": lambda c: G.solve_c11_contract(c, False), "C11 改·常数": lambda c: G.solve_c11_contract(c, False, True), "C12": lambda c: F.solve_c12_contract(c), "C12 无口位": lambda c: F.solve_c12_contract(c, False), "C12 常数": lambda c: F.solve_c12_contract(c, False, True)}
OLD = pickle.load(open(B / "00-Claude-检查方案与门禁/底账/分块.pkl", "rb")); DEAD = pickle.load(open(B / "00-Claude-检查方案与门禁/底账/死题.pkl", "rb"))
def kill(job): i, n = job; return i, n, TESTS[n](题((OLD + DEAD)[i])) < 0
def real(job):
    r, n, seed = job; out = []
    for w in 扫.windows(r, n, random.Random(seed)):
        k = 扫.块(r, w)
        if k.定 or not k.机 or any(m.规格 not in SPECS for m in k.机): continue
        own = {(m.x + a, m.y + b): j for j, m in enumerate(k.机) for a in range(m.w) for b in range(m.h)}; got = defaultdict(lambda: defaultdict(int)); dd = {"上": (0, -1), "右": (1, 0), "下": (0, 1), "左": (-1, 0)}
        for t in k.流:
            if t.起 == "机": got[own[t.x, t.y]]["出", t.货] += t.速
            if t.止 == "机": got[own[t.x + dd[t.向][0], t.y + dd[t.向][1]]]["进", t.货] += t.速
        for t in k.过:
            if t.里 == "机": got[own[{"左": (0, t.格), "右": (k.W - 1, t.格), "上": (t.格, 0), "下": (t.格, k.H - 1)}[t.边]]][t.向, t.货] += t.速
        if any({z: v for z, v in got[j].items() if v} != {(io, g): v for io, side in (("进", "进货"), ("出", "出货")) for g, v, _ in SPECS[m.规格][side]} for j, m in enumerate(k.机)): continue
        pins = [(t.边, t.向, t.货, t.速, t.格, t.格) for t in k.过 if t.速]; base = dict(W=k.W, H=k.H, xy=(20, 20), root=(3000, 3000), 规格=dict(Counter(m.规格 for m in k.机)), 箱=0, 供电="shared_relaxed", 墙口=[], 配额={}, 核=None, 空地=[], 号="真")
        for how in ("准", "整边"):
            c = 题(dict(base, 过=pins if how == "准" else [(s, io, g, v, 0, (k.H if s in "左右" else k.W) - 1) for s, io, g, v, *_ in pins])); out.append((how, r["src"], w, len(k.机), {n: f(c) < 0 for n, f in TESTS.items() if n in ("C11 原", "C11 改", "C12", "C01C02")}))
    return out
if __name__ == "__main__":
    n = int(sys.argv[1]); hit = defaultdict(set)
    with get_context("fork").Pool(n) as p:
        for i, name, dead in p.imap_unordered(kill, [(i, name) for name in TESTS for i in range(len(OLD) + len(DEAD))], chunksize=32): hit[name].update([i] if dead else [])
        P = 扫.load(); random.Random(3).shuffle(P); pics = [x for o in p.imap_unordered(real, ((r, int(sys.argv[3]), i) for i, r in enumerate(P[:int(sys.argv[2])])), chunksize=8) for x in o]
    N = len(OLD); press = {i for i, d in enumerate(OLD) if d["压"] > 1 + 1e-7}; dense = {i for i in press if OLD[i]["占"] >= .88}; base = {i for i in hit["C01C02"] if i < N}
    for name in TESTS:
        h = {i for i in hit[name] if i < N}; print(f"{name}：判死 {len(h)}／高密 {len(h & dense)}；C01C02 以外 {len(h - base)}／{len((h - base) & dense)}；压扁没判死的 {len(h - press)}；死题拦下", [DEAD[i - N]["号"] for i in sorted(hit[name]) if i >= N and DEAD[i - N]["真"] == "死"], "误拦活题", [DEAD[i - N]["号"] for i in hit[name] if i >= N and DEAD[i - N]["真"] == "活"])
    for combo in (("C01C02", "C11 原"), ("C01C02", "C11 改"), ("C01C02", "C12"), ("C01C02", "C11 改", "C12"), ("C01C02", "C11 改·常数", "C12 常数")): h = {i for c in combo for i in hit[c] if i < N}; print("并", combo, len(h), len(h & dense))
    print("原比改多判", len({i for i in hit["C11 原"] - hit["C11 改"] if i < N})); print("真图合同", len(pics), "最多机器", max((x[3] for x in pics), default=0))
    for name in ("C01C02", "C11 原", "C11 改", "C12"): bad = [x[:4] for x in pics if x[4][name]]; print("误杀", name, len(bad), bad[:4])
