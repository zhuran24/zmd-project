"""在自动叶覆盖的贯通刀线试分新的大区，再以两级 A 自由移动目标区边界。"""

from collections import Counter
from time import monotonic
from formal import ROOT, RUN, read, write, corecheck, proofrows
from joint_a import JointA, run_joint
from routes import emit
from repair import strip
from compare import stats


def divisions(b):
    groups = []
    rects = []
    z = 0
    flat = [r for sub, _ in b["children"] for r in sub["块"]]
    for j, (sub, _) in enumerate(b["children"]):
        n = len(sub["块"])
        groups.append(list(range(z, z + n)))
        z += n
        rects.append(tuple(b["macro"]["块"][j]["合同"]["框"]))
    for j, ids in enumerate(groups):
        if len(ids) < 6:
            continue
        for ax in (0, 1):
            f = rects[j]
            for t in sorted({flat[i]["合同"]["框"][ax] for i in ids}):
                left = [i for i in ids if sum(flat[i]["合同"]["框"][ax::2]) <= t]
                right = [i for i in ids if flat[i]["合同"]["框"][ax] >= t]
                if min(len(left), len(right)) < 3 or len(left) + len(right) != len(ids):
                    continue
                a = list(f)
                c = list(f)
                a[ax + 2] = t - f[ax]
                c[ax] = t
                c[ax + 2] = f[ax + 2] - a[ax + 2]
                boxes = rects[:j] + [a, c] + rects[j + 1 :]
                assignment = groups[:j] + [left, right] + groups[j + 1 :]
                remap = {
                    old: i
                    for i, old in enumerate(i for rows in assignment for i in rows)
                }
                lines = [
                    [remap[u], remap[v], *tag, n]
                    for (u, v, tag), n in JointA.seed_lines(b).items()
                ]
                rows = [[strip(flat[i]) for i in group] for group in assignment]
                yield emit(boxes, [len(g) for g in rows], rows, lines, b["cap"]), j


def recover():
    seeds = []
    for p in sorted((ROOT / "矩阵").glob("*/结果.json")):
        r = read(p)
        if r["status"] == "准入":
            seeds.append(
                (str(p.parent.relative_to(RUN)), read(p.with_name("层级.json")))
            )
    for p in ROOT.glob("cap*/反馈.json"):
        name = read(p)["best"]
        seeds.append((name, read(RUN / name / "层级.json")))
    for m in (7, 8):
        for k in (38, 39, 40):
            for cap in (6, 7, 8):
                d = ROOT / "矩阵" / f"K{k}-M{m}-C{cap}"
                f = d / "结果.json"
                old = read(f)
                if old["status"] in ("准入", "容量证否") or "macro_trials" in old:
                    continue
                start = monotonic()
                trials = []
                for name, b in list(seeds):
                    if sum(b["budgets"]) != k or len(b["budgets"]) != m - 1:
                        continue
                    if (
                        max(
                            sum(r["合同"]["规格"].values())
                            for sub, _ in b["children"]
                            for r in sub["块"]
                        )
                        > cap
                    ):
                        continue
                    for seed, j in divisions(b):
                        seed["cap"] = cap
                        ans, rec = run_joint(
                            seed,
                            [],
                            [j, j + 1],
                            811 + k + cap,
                            5,
                            radius=2,
                            free_macro=True,
                            workers=6,
                        )
                        trials.append(dict(source=name, root=rec))
                        if ans:
                            bad, screen = proofrows(ans)
                            if not bad:
                                corecheck(ans, d)
                                write(
                                    f,
                                    dict(
                                        k=k,
                                        m=m,
                                        cap=cap,
                                        status="准入",
                                        seed=name,
                                        first_trial=old,
                                        macro_trials=trials,
                                        screen=screen,
                                        seconds=old["seconds"] + monotonic() - start,
                                        **stats(ans),
                                    ),
                                )
                                seeds.append((str(d.relative_to(RUN)), ans))
                                print(
                                    "重分大区",
                                    k,
                                    m,
                                    cap,
                                    stats(ans)["cross"],
                                    flush=True,
                                )
                                break
                        if len(trials) >= 2:
                            break
                    if trials and (read(f)["status"] == "准入" or len(trials) >= 2):
                        break
                if read(f)["status"] != "准入":
                    old.update(macro_trials=trials, macro_seconds=monotonic() - start)
                    write(f, old)


if __name__ == "__main__":
    recover()
