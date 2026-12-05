"""在末框与实际格位均不变时给尚未闭合的带桥、桩格目标追加时间。"""

import argparse
import os
from grouping import read, output
from contracts import external_work
from 补最优 import refine
from measure import summarize, fixed_digest
from finalize import render
from ledger import write

if __name__ == "__main__":
    from fixture_budget import install

    install()
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("root", type=external_work)
    ap.add_argument("case")
    ap.add_argument("--seconds", type=float, default=300)
    a = ap.parse_args()
    folder = a.root / a.case
    source = folder / "终图"
    dest = source / "加时最优"
    expected = read(source / "取自.json")["接受目录"]
    pins = fixed_digest(source)
    if (dest / "取自.json").exists() and read(dest / "取自.json").get(
        "实口摘要"
    ) != pins:
        raise ValueError("已有追加账对应另一组实口")
    os.environ.update(SQUEEZE_WORKERS="1", SQUEEZE_FLOW="1", SQUEEZE_LP="1")
    refine(a.root, source, a.seconds)
    assert fixed_digest(dest) == pins
    output(dest / "取自.json", dict(接受目录=expected, 实口摘要=pins, 每叶秒=a.seconds))
    r = summarize(a.root, a.case)
    write(folder)
    render(folder, r)
    print(a.case, r["末次"]["占格"], r["占格界"], flush=True)
