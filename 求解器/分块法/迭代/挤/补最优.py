"""对仍有上下界差的已接受图加时，另存整张复验，不覆盖当轮的读数。"""

import argparse
from leaf import RUN, cost, fixed, output, read, run
from fit import seal
from contracts import external_work


def refine(root, d, seconds, only=None):
    p = read(d / "分法.json")
    ss = read(d / "叶见证.json")
    bounds = read(d / "用地.json")["附加占格界"]
    out = d / "加时最优"
    out.mkdir(exist_ok=True)
    if (out / "叶见证.json").exists():
        ss = read(out / "叶见证.json")
        bounds = read(out / "用地.json")["附加占格界"]
    for k, q in p["叶"].items():
        if (only and k != only) or bounds[k][0] == bounds[k][1]:
            continue
        r, s = run(
            root,
            out / "叶调用.jsonl",
            k,
            fixed(q, ss[k]),
            seconds,
            minimize=True,
            incumbent=ss[k],
        )
        if s and cost(s) <= cost(ss[k]):
            ss[k] = s
        bounds[k] = [max(bounds[k][0] or 0, r.get("下界", 0)), cost(ss[k])]
        assert bounds[k][0] <= bounds[k][1]
        print(d.parent.parent.name, d.name, k, bounds[k], flush=True)
    acc = seal(out, p, ss)
    acc["附加占格界"] = bounds
    output(out / "用地.json", acc)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("name")
    ap.add_argument("round", type=int)
    ap.add_argument("--root", type=external_work, default=RUN)
    ap.add_argument("--seconds", type=float, default=600)
    ap.add_argument("--leaf")
    a = ap.parse_args()
    refine(a.root, a.root / a.name / "基本" / f"接受-{a.round:02d}", a.seconds, a.leaf)
