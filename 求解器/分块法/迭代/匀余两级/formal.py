"""正式 A 对照。先清除证否叶，再做真实冷测和逐大区反馈。"""

from itertools import accumulate
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from time import monotonic
from shared import RUN, check, read, sys, write
from search_a import find
from joint_a import run_joint, JointA
from repair import physical, strip
from allocation_a import capacity
from contracts import shape_counts
from routes import emit, account
from audit_run import audit_plan, verify_survey
from survey import survey
from core_leaf import straight
from screen import screen

ROOT = RUN / "正式"


def save(d, b):
    flat = audit_plan(b)
    write(d / "层级.json", b)
    write(d / "全厂.json", flat)
    return flat


def connect(b, parts):
    # 局部模型固定所有出区流的两端叶号，合并后在实边上重新分派协调格。
    groups = []
    offset = 0
    links = JointA.seed_lines(b)
    reg = [j for j, n in enumerate(b["budgets"]) for _ in range(n)]
    lines = [(a, c, *t, v) for (a, c, t), v in links.items() if reg[a] != reg[c]]
    for j, (sub, _) in enumerate(b["children"]):
        p = parts[j]["children"][j][0] if j in parts else sub
        groups.append([strip(r) for r in p["块"]])
        lines.extend(
            [i + offset, k + offset, it, rt, n] for i, k, it, rt, n in p["线路"]
        )
        offset += len(p["块"])
    return emit(
        [r["合同"]["框"] for r in b["macro"]["块"]],
        b["budgets"],
        groups,
        lines,
        b["cap"],
    )


def probe(q):
    z = screen(q)
    z["corridor"] = all(n <= v for n, v in zip(shape_counts(q), capacity(*q["框"][2:])))
    return z


def proofrows(b):
    qs = [r["合同"] for sub, _ in b["children"] for r in sub["块"]]
    with ProcessPoolExecutor(max_workers=8) as pool:
        res = list(pool.map(probe, qs))
    reg = [j for j, n in enumerate(b["budgets"]) for _ in range(n)]
    bad = defaultdict(list)
    for i, (q, z) in enumerate(zip(qs, res)):
        if z["status"] == "INFEASIBLE":
            bad[reg[i]].append(physical(q))
        if not z["corridor"]:
            bad[reg[i]].append(
                dict(frame=q["框"], shape=shape_counts(q), reason="走廊准入")
            )
    return dict(bad), res


def local(args):
    b, j, cuts, seed, focus, sec = args
    hist = []
    for turn in range(3):
        candidate, rec = run_joint(
            b,
            cuts,
            [j],
            seed + turn,
            sec,
            radius=2 + turn,
            focus=focus if turn == 0 else None,
            workers=1,
        )
        hist.append(rec)
        if not candidate:
            continue
        sub = candidate["children"][j][0]["块"]
        screenlog = [probe(r["合同"]) for r in sub]
        rec["screen"] = screenlog
        bad = [r["合同"] for r, z in zip(sub, screenlog) if z["status"] == "INFEASIBLE"]
        if not bad:
            return candidate, hist, cuts
        new = [physical(q) for q in bad]
        cuts = cuts + new
        rec["cuts"] = new
    return None, hist, cuts


def corecheck(b, d):
    flat = save(d, b)
    for q, seg in zip((r["合同"] for r in flat["块"]), flat["segments"]):
        if "核心" in q:
            result = straight(q, seg, d / "核心门验")
            write(d / "核心门验.json", result)
            check(result["seconds"] < 2, "核心验收超时")


def prepare(src, d, seed):
    b = read(src / "层级.json")
    ledger = []
    allcuts = []
    macro_cert = False
    for turn in range(6):
        bad, screenlog = proofrows(b)
        r = dict(round=turn, screen=screenlog, bad=bad)
        ledger.append(r)
        allcuts.extend(c for cs in bad.values() for c in cs if c not in allcuts)
        if bad:
            args = [(b, j, cs, seed + turn, None, 2.5) for j, cs in bad.items()]
            with ProcessPoolExecutor(max_workers=min(8, len(args))) as pool:
                outs = list(pool.map(local, args))
            parts = {}
            for (_, j, *_), (ans, hist, cuts) in zip(args, outs):
                r.setdefault("local", {})[j] = hist
                allcuts.extend(c for c in cuts if c not in allcuts)
                if ans:
                    parts[j] = ans
            b = connect(b, parts)
            bad, screenlog = proofrows(b)
        if not bad and macro_cert:
            corecheck(b, d)
            write(
                d / "筛查.json",
                dict(source=str(src.relative_to(RUN)), admitted=True, rounds=ledger),
            )
            return b
        priority = sorted(bad)
        # 每个原始候选均需正式一级自由刀位解。对子区连退三次，用局部跨区邻域回割一级。
        m = len(b["budgets"])
        active = sorted(
            set(
                priority
                + [
                    min(
                        m - 1,
                        max(0, (priority or [turn % m])[0] + (-1 if turn % 2 else 1)),
                    )
                ]
            )
        )
        if not priority:
            active = sorted({turn % m, (turn + 1) % m})
        moved, rec = run_joint(
            b,
            allcuts,
            active,
            seed + turn,
            9,
            radius=2 + turn % 3,
            free_macro=True,
            workers=8,
        )
        r["root"] = rec
        if moved:
            b = moved
            macro_cert = True
        write(
            d / "筛查.json",
            dict(source=str(src.relative_to(RUN)), admitted=False, rounds=ledger),
        )
        if moved and not bad:
            bad, rows = proofrows(b)
            if not bad:
                corecheck(b, d)
                write(
                    d / "筛查.json",
                    dict(
                        source=str(src.relative_to(RUN)),
                        admitted=True,
                        rounds=ledger,
                        final=rows,
                    ),
                )
                return b
    return None


def initial(cap):
    d = ROOT / f"cap{cap}"
    ready = d / "准入"
    if (ready / "层级.json").exists():
        return read(ready / "层级.json")
    index = RUN / f"实验/cap{cap}/选案.json"
    roots = [RUN / read(index)["source"]] if index.exists() else []
    roots.extend(
        p.parent
        for p in sorted((RUN / f"实验/cap{cap}").glob("预检*/层级.json"))
        if p.parent not in roots
    )
    roots.extend(p.parent for p in (RUN / "矩阵").glob(f"K40-*-C{cap}-S322/层级.json"))
    if cap > 6:
        for smaller in range(cap - 1, 5, -1):
            src = ROOT / f"cap{smaller}" / "准入" / "层级.json"
            if src.exists():
                warm = read(src)
                warm["cap"] = cap
                transfer = d / f"跨档起点{smaller}"
                write(transfer / "层级.json", warm)
                roots.append(transfer)
                break
    for j, src in enumerate(roots):
        trial = d / f"候选{j+1}"
        archive = trial / "筛查.json"
        if archive.exists():
            old = read(archive)
            if (
                old["source"] == str(src.relative_to(RUN))
                and not old["admitted"]
                and len(old["rounds"]) >= 6
            ):
                continue
        b = prepare(src, trial, 1300 + j * 50 + cap)
        if b:
            corecheck(b, ready)
            write(ready / "选择.json", dict(source=str(trial.relative_to(RUN))))
            return b
    for j in range(12):
        root_seed = 791 + j
        fresh = d / f"自举{j+1}"
        b = find(
            40,
            (7, 8, 6)[j % 3],
            cap,
            root_seed,
            fresh,
            root_sec=18,
            child_sec=2,
            route_sec=16,
        )
        if not b:
            continue
        trial = d / f"自举准入{j+1}"
        b = prepare(fresh, trial, root_seed)
        if b:
            corecheck(b, ready)
            write(ready / "选择.json", dict(source=str(trial.relative_to(RUN))))
            return b
    raise RuntimeError(f"cap{cap} 候选均未完成物理准入")


def initial_all(caps):
    for cap in caps:
        b = initial(cap)
        d = ROOT / f"cap{cap}" / "首轮"
        if not (d / "普查.json").exists():
            survey(b, d)
        verify_survey(d)
        r = read(d / "普查.json")
        print("正式", cap, "首轮", r["passed"], r["machines"], flush=True)


if __name__ == "__main__":
    import sys

    initial_all(list(map(int, sys.argv[1:])) or [6, 7, 8])
