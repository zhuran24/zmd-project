"""从规格生成完整炼钢叶的冷问计划，并保留多份已重验的实口见证。"""

import argparse
from collections import Counter
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
sys.path.extend([str(HERE.parent / "挤"), str(HERE.parent / "树表")])
from runspace import batch_path
from leaf import key, model_key, normalized, output, read, run, translate
import construct
import fixture_retry
from fixture_budget import install
from fit import contracts_for, good_segments, satisfies
from grouping import make


def pool_dir(root, q):
    return root / "钢叶" / "索引" / key(model_key(normalized(q, True)))


def fingerprint(s):
    return sorted(
        (r["边"], r["向"], r["货"], r["速"], r["格"]) for r in s["实际格位"]
    )


def matches(q, s):
    expected = Counter((r["边"], r["向"], r["货"], r["速"]) for r in q["过界带"])
    return expected == Counter(r[:4] for r in fingerprint(s)) and satisfies(q, s)


def segment_match(s, segments):
    pins = fingerprint(s)
    return all(
        count == sum(r[:3] == (side, io, it) and lo <= r[4] <= hi for r in pins)
        for side, io, it, lo, hi, count in segments
    )


def remember(root, q, r, s):
    """保留来源证据的引用。一个格组可以有多个内部接法。"""
    if r["状态"] != "摆出" or not matches(q, s):
        raise ValueError("钢叶索引只接受已验实物")
    source = root / r["记录"]
    original = read(source / "题目.json")
    if model_key(normalized(original, True)) != model_key(normalized(q, True)):
        raise ValueError("钢叶来源与目标的放格合同不合")
    if not all((source / name).is_file() for name in ("见证.json", "sealed.json")):
        raise ValueError("钢叶来源缺少见证或零步封口施工")
    pins = fingerprint(s)
    output(pool_dir(root, q) / f"{key(r['记录'])}.json", dict(结果=r, 实口=pins))


def lookup(root, q, segments=()):
    """按精确宽高和放格合同取同构见证，再核目标定口及每段带数。"""
    results = []
    wanted = Counter(
        (r["边"], r["向"], r["货"], r["速"], r["格"])
        for r in q["过界带"] if "格" in r
    )
    for d in sorted(pool_dir(root, q).glob("*.json")):
        row = read(d)
        pins = [tuple(v) for v in row["实口"]]
        if wanted - Counter(pins):
            continue
        r = row["结果"]
        s = translate(read(root / r["记录"] / "见证.json"), r["框"], q["框"])
        if matches(q, s) and segment_match(s, segments):
            results.append((r, s))
    return results


def selections(plan, candidates):
    """在已验证的备选中逐边匹配。调用者仍须实拼所有选定叶。"""
    choices = {
        k: [
            (r, s) for r, s in candidates.get(k, ())
            if matches(q, s) and good_segments(plan, k, s)
        ]
        for k, q in plan["叶"].items()
    }
    order = sorted(choices, key=lambda k: (len(choices[k]), k))
    chosen = {}

    def visit(index):
        if index == len(order):
            yield dict(chosen)
            return
        k = order[index]
        fixed = contracts_for(plan, k, {a: s for a, (_, s) in chosen.items()})
        for r, s in choices[k]:
            if satisfies(fixed, s):
                chosen[k] = r, s
                yield from visit(index + 1)
        chosen.pop(k, None)

    yield from visit(0)


def row_queries(n, widths, heights):
    """由题库净口数推导逐行接转合同，调用实测宽高需另给。"""
    group = make(n, "甲", 17)
    specs = list(group["规格"].values())
    if any(spec != specs[0] for spec in specs):
        raise ValueError("横排冷问要求同构成员")
    edges = group["组间及外线"]
    leaves = set(group["成员"])
    if any((a in leaves) == (b in leaves) for a, b, _ in edges):
        raise ValueError("横排冷问要求不存在机间切断")
    counts = Counter(
        (a, "进", it) if b in leaves else (b, "出", it)
        for a, b, it in edges
    )
    if any(count % len(specs) for count in counts.values()):
        raise ValueError("横排冷问要求净外口可均摊")
    for width in widths:
        for height in heights:
            for remaining in range(1, len(specs) + 1):
                lanes = []
                for (side, io, item), count in sorted(counts.items()):
                    net = count // len(specs)
                    lanes.extend(
                        dict(边=side, 向=io, 货=item, 速=20)
                        for _ in range(net * (remaining if side == "上" else 1))
                    )
                    if side == "上":
                        lanes.extend(
                            dict(边="下", 向="出", 货=item, 速=20)
                            for _ in range(net * (remaining - 1))
                        )
                yield remaining, dict(
                    版本=1, 框=[(70 - width) // 2, (70 - height) // 2, width, height],
                    规格=specs[0], 过界带=lanes,
                )


def seed_pool(root, n, width, heights, repeats, seconds, method, offset):
    install()
    construct.mixed_fixture = fixture_retry.mixed_fixture
    for i in range(repeats):
        for remaining, q in row_queries(n, [width], heights):
            seek = offset + i
            seed = 2909 + seek * 13 + remaining * 137 + width * 7 + q["框"][3]
            folder = root / "钢叶" / "冷问" / f"{method}-{width}-{q['框'][3]}-{remaining}-{seek}"
            log = folder / "调用.jsonl"
            if method == "native":
                r, s = construct.search_leaf(folder, log, "钢叶", q, seconds, seed)
                r = dict(r, 记录=str((folder / r["记录"]).relative_to(root)))
            else:
                known = lookup(root, q)
                forbidden = {tuple(fingerprint(s)) for _, s in known}
                r, s = run(root, log, "钢叶", q, seconds, seed=seed, forbidden=forbidden)
            print(q["框"][2:], remaining, seek, r["状态"], r.get("CP"), str(r["记录"]), flush=True)
            if s:
                remember(root, q, r, s)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True, type=batch_path)
    parser.add_argument("--n", type=int, choices=[18, 24], default=24)
    parser.add_argument("--width", required=True, type=int)
    parser.add_argument("--heights", type=int, nargs="+", default=[6])
    parser.add_argument("--repeats", type=int, default=1)
    parser.add_argument("--seconds", type=float, default=6)
    parser.add_argument("--method", choices=["native", "exact"], default="native")
    parser.add_argument("--offset", type=int, default=0)
    args = vars(parser.parse_args())
    root = args["root"] = args["root"].resolve()
    work = (Path.home() / "zmd-work" / "runs" / "分块迭代-二维树表").resolve()
    if not root.is_relative_to(work) or root == work or root.is_relative_to(HERE.parents[3]):
        parser.error("批目录必须位于仓库外指定运行根下")
    if min(args["width"], *args["heights"], args["repeats"], args["seconds"]) <= 0:
        parser.error("宽高、重复次数和时限必须为正")
    seed_pool(**args)


if __name__ == "__main__":
    main()
