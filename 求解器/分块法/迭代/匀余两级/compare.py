"""38–40 叶、6–8 大区和三档台数上限的矩阵。每点保留首解、未决或容量证明。"""

from itertools import product, chain
from time import monotonic
from formal import (
    JointA,
    ProcessPoolExecutor,
    ROOT,
    RUN,
    account,
    audit_plan,
    connect,
    corecheck,
    find,
    local,
    proofrows,
    read,
    run_joint,
    write,
)
from statistics import median


def stats(b):
    flat = audit_plan(b)
    a = [account(r)["avail"] for r in flat["块"] if r["合同"]["规格"]]
    return dict(
        cross=sum(l[-1] for l in flat["线路"]),
        macro_cross=sum(l[-1] for l in b["macro"]["线路"]),
        minimum=min(a),
        median=median(a),
        maximum=max(a),
    )


def seeded(k, m, c, d):
    candidates = []
    for src in chain(
        (RUN / "矩阵").glob(f"K{k}-M{m}-C*-S322/层级.json"),
        (ROOT / "矩阵").glob(f"K{k}-M{m}-C*/层级.json"),
        ROOT.glob("cap*/首轮/层级.json"),
        (RUN / "补切").glob("*/层级.json"),
    ):
        b = read(src)
        if sum(b["budgets"]) != k or len(b["budgets"]) != m:
            continue
        rows = [r for sub, _ in b["children"] for r in sub["块"]]
        if max(sum(r["合同"]["规格"].values()) for r in rows) > c:
            continue
        candidates.append(
            (sum(JointA.seed_lines(b).values()), str(src.relative_to(RUN)), b)
        )
    if candidates:
        _, name, b = min(candidates, key=lambda v: v[:2])
        b["cap"] = c
        return b, name
    folder = d / "自动起点"
    b = find(k, m, c, 605 + k + m + c, folder, root_sec=12, child_sec=1.5, route_sec=9)
    return b, str(folder.relative_to(RUN))


def compare():
    for k, m, c in product((38, 39, 40), (6, 7, 8), (6, 7, 8)):
        d = ROOT / "矩阵" / f"K{k}-M{m}-C{c}"
        if (d / "结果.json").exists():
            continue
        t = monotonic()
        r = dict(k=k, m=m, cap=c)
        if (k - 2) * c < 219:
            r.update(status="容量证否", capacity=(k - 2) * c)
        else:
            b, r["seed"] = seeded(k, m, c, d)
            if not b:
                r["status"] = "起点未切通"
            else:
                # 先并行自由重切有准入缺口的区域，再联立活动大区和其子叶。
                bad, _ = proofrows(b)
                if bad:
                    args = [(b, j, cuts, 313 + j, None, 1.8) for j, cuts in bad.items()]
                    with ProcessPoolExecutor(max_workers=min(8, len(args))) as pool:
                        replies = list(pool.map(local, args))
                    edits = {
                        j: ans for (_, j, *_), (ans, _, _) in zip(args, replies) if ans
                    }
                    r["region_search"] = {
                        j: hist for (_, j, *_), (ans, hist, _) in zip(args, replies)
                    }
                    b = connect(b, edits)
                bad, _ = proofrows(b)
                chosen = sorted(bad) if bad else [m // 2, max(0, m // 2 - 1)]
                ans, r["joint"] = run_joint(
                    b,
                    [c for cs in bad.values() for c in cs],
                    chosen,
                    900 + k + m + c,
                    5,
                    radius=2,
                    free_macro=True,
                    workers=8,
                )
                if ans:
                    try:
                        corecheck(ans, d)
                        failed, tests = proofrows(ans)
                        r["screen"] = tests
                        r.update(
                            stats(ans),
                            status="快筛仍证否" if failed else "准入",
                            failed=sorted(failed),
                        )
                    except ValueError as exc:
                        r.update(status="独验退回", reason=str(exc))
                else:
                    r["status"] = r["joint"]["status"]
        r["seconds"] = monotonic() - t
        write(d / "结果.json", r)
        print(k, m, c, r["status"], r.get("cross"), round(r["seconds"], 1), flush=True)


if __name__ == "__main__":
    compare()
