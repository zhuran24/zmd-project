"""C11 条文第 3 点说：只知道总流量时，可以拿 ⌈流量⌉ 代替“机器有几个口在用”。这个数也进了直顶上界的 min，那里要的是上界，代进去就变小，不等式反了。
做法：让反例机摆出一台炉子、两条半速带直接顶进来的合法图，再把同一块地写成合同，问 合同式 判不判死。"""
import sys; from pathlib import Path
B = Path(__file__).resolve().parents[2]; sys.dont_write_bytecode = True; sys.path[:0] = [str(Path(__file__).parent), str(B / "候选/scripts"), str(B / "00-Claude-检查方案与门禁")]
from 小格 import *; import c11_check as E, c12_check as F, 独立C11C12 as M; from 咬合 import 题; from blocks.catalog import SPECS
def ask(W, H, form, spec, pins, n=1, **kw):
    z = 小格(W, H, 型={form: n}, 供="不管", 专带=True, 满载=True, **kw); z.m.add(z.台() == n); need = {}
    for s, io, g, v, lo, hi in pins: need.setdefault((s, io, g), []).append((v, lo))
    for s in S:
        for io in "进出":
            for g in z.goods:
                for c in z.cells:
                    if not {"上": c[1] == 0, "下": c[1] == H - 1, "左": c[0] == 0, "右": c[0] == W - 1}[s]: continue
                    p = c[1] if s in "左右" else c[0]; key = (c, s, g) if io == "出" else ((c[0] + STEP[s][0], c[1] + STEP[s][1]), OPP[s], g); want = sum(v for v, lo in need.get((s, io, g), []) if lo == p)
                    if key in z.f: z.m.add(z.f[key] == want)
    r = z.解(20, 8); d = dict(W=W, H=H, xy=(20, 20), root=(70, 70), 规格={spec: n}, 箱=0, 供电="shared_relaxed", 过=pins, 墙口=[], 配额={}, 核=None, 空地=[], 号="造")
    print(W, H, form, pins); print("  反例机:", r if isinstance(r, str) else f"摆得出，自核错 {len(自核(r))} 处，运输格 {len(r['运'])}"); 
    if not isinstance(r, str): print(块(r).画()); print("  条文在这张图上的余量", {k: round(v, 3) for k, v in M.式(块(r)).items() if "随机" not in k})
    print("  合同式 C11:", "判死" if E.合同式(题(d)) < 0 else "放行", "；C12:", "判死" if F.合同式(题(d)) < 0 else "放行")
print([(n, s["机型"], s["进货"], s["出货"]) for n, s in SPECS.items() if "蓝铁块" in n or "钢" in n][:8])
ask(3, 3, "精炼炉:蓝铁块", "炼蓝铁块", [("左", "进", "蓝铁矿", 10, 0, 0), ("左", "进", "蓝铁矿", 10, 1, 1), ("右", "出", "蓝铁块", 20, 1, 1)])
ask(3, 3, "精炼炉:蓝铁块", "炼蓝铁块", [("左", "进", "蓝铁矿", 20, 0, 0), ("右", "出", "蓝铁块", 10, 1, 1), ("右", "出", "蓝铁块", 10, 2, 2)])
