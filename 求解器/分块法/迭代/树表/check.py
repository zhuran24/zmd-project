"""核对有限宽高递推、可交换机口的切断下界，用已出现的合同实际扩框。"""

import argparse
from itertools import product
from grouping import output
from frontier import combine, signature
from pairing import jointly
from contracts import external_work
from transfer import try_extend
from measure import rows


def test_table():
    # Different child sizes converge on the same root. A missing 6-wide
    # child cannot be stretched to 6 merely because width 5 is witnessed.
    dimensions = [[(4, 3), (5, 3), (7, 3)], [(5, 4), (6, 4), (7, 4)], [(2, 7), (4, 7)]]
    tables = [{shape: (0, (shape[0],)) for shape in d} for d in dimensions]
    stack = combine(0, 2, 1, tables[:2], True)
    root = combine(0, 2, 0, [stack, tables[2]], False)
    brute = {
        (a + c, ah + bh)
        for ((a, ah), (b, bh), (c, ch)) in product(*dimensions)
        if a == b and ah + bh == ch
    }
    assert set(root) == brute
    for (w, h), (_, widths) in root.items():
        assert sum(widths) == w
    return sorted(root)


if __name__ == "__main__":
    from fixture_budget import install

    install()
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("root", type=external_work)
    a = ap.parse_args()
    d = a.root / "算法复核"
    res = dict(尺寸合表=test_table(), 可换口的最少切断={})
    for n in (18, 24, 44):
        g = jointly(n, "甲", 17, 6)
        res["可换口的最少切断"][n] = dict(
            切断=g["组间切断"], 证明=g["机口可交换的覆盖证明"]
        )
    base = a.root / "首批"
    for item in rows(base / "18甲/宽高表.jsonl"):
        if item["状态"] != "摆出":
            continue
        q = item["合同"]
        x, y, w, h = q["框"]
        target = dict(q, 框=[x, y, w + 1, h + 1])
        if signature(target) != signature(q):
            continue
        sol = try_extend(
            base,
            d / "叶调用.jsonl",
            target,
            "实物加行列",
            {(signature(q), w, h): item},
            [],
        )
        if sol:
            res["扩框零步"] = dict(原框=q["框"], 新框=target["框"], 依据=sol[0]["记录"])
            break
    assert "扩框零步" in res
    output(d / "核对.json", res)
    print(res)
