"""在冻结成员、直切树和线路的条件下，用统一本轮叶表删贯穿行列。"""

from collections import Counter
from time import monotonic

import shared
from join import JoinFetch
from geometry import tree_for
from leaf import translate
from plans import neighbours, owners
from squeeze import proposal_order


FREE_SECONDS = 5
JOIN_SECONDS = 10
BLOCKED = {"共边容量证堵", "定段合同证无解"}


def capacity_obstruction(p):
    """同一真实公共边上两个方向和所有货种共享格位。"""
    own = owners(p)
    counts = Counter()
    for a, b, _, count in p["线路"]:
        counts[tuple(sorted((a, b)))] += count
    spans = {k: neighbours(p, k, own) for k in p["叶"]}
    for (a, b), count in sorted(counts.items()):
        k, other = (a, b) if a in spans else (b, a)
        slots = [
            (side, positions) for (nb, side), positions in spans[k].items() if nb == other
        ]
        limit = sum(len(positions) for _, positions in slots)
        if count > limit:
            return dict(结果="共边容量证堵", 挡叶=k, 对侧=other, 需过线=count, 格段=slots)
    return None


def cut_candidates(p, ss):
    result = {}
    for action, trial in proposal_order(p, ss):
        result.setdefault(shared.key(trial), (action, trial))
    return result


def check_cut(p, trial):
    leaves = {k: q["规格"] for k, q in p["叶"].items()}
    w, h = p["父"]["框"][2:]
    a, b = trial["父"]["框"][2:]
    if (a, b) not in ((w - 1, h), (w, h - 1)) or not a * b < w * h:
        raise ValueError("压缩提案须恰好删除一条贯穿行列")
    if p["父"].get("墙口") and h != b:
        raise ValueError("左墙口的连续行不能删减")
    if leaves != {k: q["规格"] for k, q in trial["叶"].items()}:
        raise ValueError("压缩提案改变了冻结的机器分组")
    if p["线路"] != trial["线路"] or tree_for(trial["叶"]) is None:
        raise ValueError("压缩提案改变了既定线路或丢失了二叉直切树")


def try_cut(old, ss, p, directory, table, deadline):
    obstruction = capacity_obstruction(p)
    if obstruction:
        return None, obstruction

    leaves = p["叶"]
    sections = {k: sorted(shared.segments(p, k)) for k in leaves}
    free = {}
    moved, responses = [], []
    for k, q in leaves.items():
        if shared.fit.same(old, p, k):
            witness = translate(ss[k], old["叶"][k]["框"], q["框"])
            if shared.matches(p, k, q, witness):
                free[k] = witness
                moved.append(k)

    for k, q in leaves.items():
        if k in free:
            continue
        left = deadline - monotonic()
        if left <= 0:
            break
        r, witness = table.ask(directory, k, q, sections[k], 17, min(left, FREE_SECONDS), purpose="挤压第一阶段")
        responses.append(dict(叶=k, 状态=r["状态"], CP=r.get("CP"), 记录=r.get("记录")))
        if r["状态"] == "证无解" and r.get("CP") == "INFEASIBLE":
            return None, dict(
                结果="定段合同证无解", 挡叶=k, 证据=r["记录"],
                沿用平移=moved, 叶回话=responses,
            )
        if witness and shared.matches(p, k, q, witness):
            free[k] = witness

    fetch = JoinFetch(table, directory, deadline, JOIN_SECONDS, "挤压对格")
    if monotonic() < deadline:
        joined, notes = shared.join_candidate(p, directory, fetch, free, deadline)
    else:
        joined, notes = None, [dict(状态="没结论", 原因="本刀时限到")]
    return joined, dict(
        结果="正式零步通过" if joined is not None else "没结论",
        沿用平移=moved, 叶回话=responses, 对格=notes,
    )


def compress(p, ss, folder, table, deadline, on_accept, *, final=False):
    """沿同一条直接缩框流程反复接受小框，返回最后一轮逐刀证据。"""
    log = folder / "尝试.jsonl"
    counter = max((int(d.name.split("-")[1]) for d in folder.glob("刀-*")), default=0)
    history = {}
    for row in shared.lines(log):
        token = row["前图键"], row["提案键"]
        if history.get(token, {}).get("结果") not in BLOCKED:
            history[token] = row

    while True:
        source = shared.key(p)
        candidates = cut_candidates(p, ss)
        tried = {token: history[source, token] for token in candidates if (source, token) in history}
        pending = [(token, v) for token, v in candidates.items()
                   if tried.get(token, {}).get("结果") not in BLOCKED]
        accepted = False
        for index, (token, (action, trial)) in enumerate(pending):
            now = monotonic()
            if now >= deadline:
                break
            check_cut(p, trial)
            counter += 1
            directory = folder / f"刀-{counter:05d}"
            shared.output(directory / "提案.json", trial)
            # Share the remaining sweep time so one difficult knife cannot claim it all.
            stop = now + (deadline - now) / (len(pending) - index)
            joined, response = try_cut(p, ss, trial, directory, table, stop)
            row = dict(
                目录=directory.name, 动作=action, 父框=trial["父"]["框"],
                前图键=source, 提案键=token,
                预算秒=round(stop - now, 3), 用时秒=round(monotonic() - now, 3), **response,
            )
            shared.output(directory / "过程.json", row)
            shared.record(log, row)
            tried[token] = row
            history[source, token] = row
            if joined is not None:
                on_accept(directory, trial, joined)
                p, ss = trial, joined
                accepted = True
                break
        if not accepted:
            break

    terminal = dict(
        末框=p["父"]["框"], 终局=final, 总数=len(candidates), 已试=len(tried),
        证堵=sum(r["结果"] in BLOCKED for r in tried.values()),
        逐刀=[dict(动作=action, 记录=tried.get(token)) for token, (action, _) in candidates.items()],
    )
    shared.output(folder / "末刀.json", terminal)
    return p, ss, terminal
