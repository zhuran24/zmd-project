"""重放十一代第 53 轮的固定送端，并逐条核对正式运行中多块切分与跨区格位交接。"""
from collections import Counter
import json
from time import monotonic

from adaptive import pinned_outer
from common_u import RUN, SIDES, count, output, pins_from, read
from library_soft import CutPool
from split_u import cap_schedule, m_candidates, separate, within


def replay(folder):
    old = RUN.with_name("分块迭代-简标跨割") / "四档实测/44-2/轮0053"
    plan = read(old / "一级.json")
    sender = read(old / "区0/内00/对口/大区/见证.json")
    q = plan["blocks"][1]
    orig = plan["segments"][1]
    seg = pinned_outer(q, orig, {0: sender})
    requests = []
    legacy = read(old / "区1/内00/分法.json")
    for b, rs in zip(legacy["blocks"], legacy["segments"], strict=True):
        for r in rs:
            if r["outer"] is not None and orig[r["outer"]]["peer"] == 0:
                offered = pins_from(b, r, sender)
                if len(offered) != r["n"]:
                    requests.append(
                        dict(box=b["框"], required=r["n"], offered=offered)
                    )
    if not requests:
        raise ValueError("原版配额错位未复现")

    proposals = []
    c0 = cap_schedule(count(q))[0]
    for m in m_candidates(q, c0):
        p, rec = separate(q, seg, CutPool(), [], set(), (m, c0), 317, monotonic() + 5, 1)
        entry = dict(m=m, cap=c0, status=rec["status"])
        if p:
            comparisons = []
            for j, r in enumerate(seg):
                if r["peer"] != 0:
                    continue
                if len(r["slots"]) != r["n"]:
                    raise ValueError("固定配额不足")
                axis = SIDES.index(r["side"]) % 2
                for b, rs in zip(p["blocks"], p["segments"], strict=True):
                    delta = b["框"][axis] - q["框"][axis]
                    expected = sorted(
                        t - delta
                        for t in r["slots"]
                        if delta <= t < delta + b["框"][axis + 2]
                        and within(b["框"], q["框"], r["side"])
                    )
                    actual = [t for z in rs if z["outer"] == j for t in z["slots"]]
                    quota = sum(z["n"] for z in rs if z["outer"] == j)
                    if expected != sorted(actual) or quota != len(expected):
                        raise ValueError(
                            ("多块首切后的实际配额错位", expected, actual, quota)
                        )
                    comparisons.append(
                        dict(box=b["框"], outer=j, slots=expected, n=quota)
                    )
            entry.update(
                tiling=p["tiling"],
                sizes=[count(b) for b in p["blocks"]],
                checks=comparisons,
            )
        proposals.append(entry)
    if not any("checks" in p for p in proposals):
        raise ValueError("各块数均无可核对方案")
    result = dict(
        width=29,
        turn=53,
        old_mismatches=requests,
        pinned=[r for r in seg if r.get("peer") == 0],
        proposals=proposals,
    )
    output(folder / "第53轮格位交接.json", result)
    return result


def actual_slots(q, r, other):
    """独立按绝对格、外法向与物料方向读发送端，转为接收块的坐标。"""
    sides = "上右下左"
    dx = (0, 1, 0, -1)
    dy = (-1, 0, 1, 0)
    x, y, w, h = q["框"]
    d = sides.index(r["side"])
    anchors = ((x, y), (x + w - 1, y), (x, y + h - 1), (x, y))
    ax, ay = anchors[d]
    found = []
    for p in other["实际格位"]:
        if (p["边"], p["向"], p["货"], p["速"]) != (
            sides[(d + 2) % 4],
            "进" if r["io"] == "出" else "出",
            r["item"],
            r["rate"],
        ):
            continue
        a, b = p["位置"]
        a -= dx[d]
        b -= dy[d]
        t = b - y if d % 2 else a - x
        if t in r["slots"] and (a == ax if d % 2 else b == ay):
            found.append(t)
    return sorted(found)


def real_handoffs(folder, cases):
    out = {}
    for c in cases:
        totals = Counter()
        root = folder / c
        for line in (root / "外循环.jsonl").read_text().splitlines():
            row = json.loads(line)
            if not row["states"]:
                continue
            rd = root / f'轮{row["turn"]:04}'
            upper = read(rd / "一级.json")
            known = {}
            enquiries = row.get("scan", []) + [
                s for s in row["states"] if s["phase"] == "深攻"
            ]
            for st in enquiries:
                i = st["i"]
                q = upper["blocks"][i]
                path = rd / st["path"]
                node = read(path / "结点.json")
                for j, (r, z) in enumerate(
                    zip(upper["segments"][i], node["segments"], strict=True)
                ):
                    if r.get("peer") not in known:
                        if r != z:
                            raise ValueError("未定邻区提前收窄")
                        continue
                    slots = actual_slots(q, r, known[r["peer"]])
                    if len(slots) != r["n"] or z != dict(r, slots=slots):
                        raise ValueError("正式交接格位与前区零步见证不符")
                    totals["段"] += 1
                    totals["带"] += len(slots)
                    axis = int(r["side"] in "左右")
                    for f in path.glob("刀*/分块.json"):
                        plan = read(f)
                        for b, rs in zip(plan["blocks"], plan["segments"], strict=True):
                            delta = b["框"][axis] - q["框"][axis]
                            n = (
                                sum(delta <= t < delta + b["框"][axis + 2] for t in slots)
                                if within(b["框"], q["框"], r["side"])
                                else 0
                            )
                            if n != sum(a["n"] for a in rs if a["outer"] == j):
                                raise ValueError("正式接收自由子块未分得过线格")
                            totals["子块配额"] += 1
                if st["status"] == "FEASIBLE":
                    if node["reason"] in (
                        "单块",
                        "快摆扫描",
                        "叶缓存",
                        "无刀后单块补验",
                    ):
                        known[i] = read(path / "叶/见证.json")
                    else:
                        target = RUN / (node.get("chosen") or node["cache_source"])
                        known[i] = read(
                            target
                            / (
                                "见证.json"
                                if node["reason"].startswith("大区单叶缓存")
                                else "对口/大区/见证.json"
                            )
                        )
        out[c] = dict(totals)
    output(folder / "正式格位交接.json", out)
    return out
