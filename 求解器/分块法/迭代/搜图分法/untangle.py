"""父级拒绝后保持全部格位，以单独的路径标记禁止某一个进入口通回指定出口。"""

import argparse
import time
from unittest.mock import patch
from settings import ROOT, read, output
import leaf
from leaf import fixed, key
from fit import seal
from common import SIDES, step
from model import Block
from seam_cycles import recover, cycles


def pin_id(r):
    return [r[k] for k in ("边", "向", "货", "速", "格")]


def mark(model, src, dst):
    """选中的源口涂色。颜色沿传送带转弯，过桥只顺本轴，目标口取另一色。"""
    layers = {
        (c, axis): model.m.new_bool_var("") for c in model.grid for axis in (0, 1)
    }
    for c in model.grid:
        model.m.add(layers[c, 0] == layers[c, 1]).only_enforce_if(model.belt[c])
        for di in range(4):
            n = step(c, di)
            if n in model.track:
                model.m.add(layers[c, di % 2] == layers[n, di % 2]).only_enforce_if(
                    [model.arc[c, di], model.track[c], model.track[n]]
                )
    for role, target in ((1, src), (0, dst)):
        c = tuple(target["位置"])
        model.m.add(layers[c, SIDES.index(target["边"]) % 2] == role)


def resolve(p, ss, d, end, seconds):
    seen = set()
    queue = [ss]
    cache = {}
    tried = []
    while queue and time.monotonic() < end:
        chosen = queue.pop(0)
        loops = cycles(p, chosen)
        if not loops:
            try:
                acc = seal(d, p, chosen)
            except Exception as exc:
                tried.append(dict(原因=repr(exc)))
                continue
            return chosen, dict(结果="零步通过", 用地=acc, 解圈试验=tried)
        path = min(loops, key=len)
        for z in path:
            if time.monotonic() >= end:
                break
            k = z["叶"]
            old = chosen[k]
            src, dst = z["入口"], z["出口"]
            item = src["货"]
            # A through-edge cannot change its mate if it is the sole source
            # or sink of this cargo among the leaf's physical routes.
            if sum(line["货"] == item for line in old["线路"]) < 2:
                continue
            q = fixed(p["叶"][k], old)
            desc = [pin_id(src), pin_id(dst)]
            sig = key([q, desc])
            if sig not in cache:
                base = ROOT / "改接叶" / key(desc)

                class Marked(Block):
                    def __init__(self, *args, **kw):
                        super().__init__(*args, **kw)
                        mark(self, src, dst)

                with patch.object(leaf, "Block", Marked):
                    r, s = leaf.run(
                        base,
                        d / "改接.jsonl",
                        k,
                        q,
                        min(seconds, max(0.1, end - time.monotonic())),
                        incumbent=old,
                    )
                cache[sig] = s
                tried.append(
                    dict(
                        叶=k,
                        禁止接对=desc,
                        结果=r["状态"],
                        证据=str((base / r["记录"]).relative_to(ROOT)),
                    )
                )
            s = cache[sig]
            if s:
                nxt = dict(chosen)
                nxt[k] = s
                fingerprint = key({a: x["线路"] for a, x in nxt.items()})
                if fingerprint not in seen:
                    seen.add(fingerprint)
                    queue.append(nxt)
    return None, dict(
        结果="父图纯运输圈未解",
        挡叶=sorted({z["叶"] for c in cycles(p, ss) for z in c}),
        圈=cycles(p, ss),
        解圈试验=tried,
    )


def run(a):
    name = a.name
    old = ROOT / "再对格" / name
    state = read(old / "结论.json")
    if state["结果"] not in ("父图验收未过", "父图纯运输圈未解"):
        return
    src = old / state["目录"]
    p = read(src / "提案.json")
    ss = recover(src)
    d = ROOT / "补接" / name / "原框改接"
    d.mkdir(parents=True, exist_ok=True)
    output(d / "提案.json", p)
    output(d / "待验见证.json", ss)
    new, res = resolve(p, ss, d, time.monotonic() + a.budget, a.seconds)
    output(d / "过程.json", res)
    output(
        d.parent / "结论.json",
        dict(目录=d.name, 框=p["父"]["框"], 增加=state["增加"], **res),
    )
    print(name, res["结果"], flush=True)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("name")
    ap.add_argument("--budget", type=float, default=240)
    ap.add_argument("--seconds", type=float, default=60)
    run(ap.parse_args())
