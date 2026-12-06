"""仅把已证否的必要条件记作死因。对照分段、固定件与去借道的放宽题。"""

from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from base import cp, read, write, SIZES3, solve, geometry, SIDES, edge, step, OK
from model import Block, roles
from census import ports, certify_one, native, bounded
from common import FixtureFailure, InvalidCandidate, SearchMiss
from subprocess import TimeoutExpired
from exact import decode
from mouths import input_packing
from contracts import shape_counts, demand_rows


def fixed_pack(q):
    x, y, w, h = q["框"]
    fixed = [rect for _, rect in geometry(q)]
    for r in q.get("墙口", []):
        for j in range(r["数"]):
            fixed.append(
                [
                    *step(
                        edge(q["框"], r["边"], r["起"] + 3 * j + 1),
                        (SIDES.index(r["边"]) + 2) % 4,
                    ),
                    1,
                    1,
                ]
            )
    m = cp.CpModel()
    ix, iy = [], []
    for X, Y, W, H in fixed:
        ix.append(m.new_fixed_size_interval_var(X, W, ""))
        iy.append(m.new_fixed_size_interval_var(Y, H, ""))
    counts = [*shape_counts(q), int(bool(q["规格"]))]
    for (A, B), n in zip([*SIZES3, (2, 2)], counts):
        prev = None
        for _ in range(n):
            rot = m.new_bool_var("") if A != B else 0
            W, H = A + (B - A) * rot, B + (A - B) * rot
            X, Y = m.new_int_var(x, x + w - 1, ""), m.new_int_var(y, y + h - 1, "")
            U, V = m.new_int_var(x, x + w, ""), m.new_int_var(y, y + h, "")
            ix.append(m.new_interval_var(X, W, U, ""))
            iy.append(m.new_interval_var(Y, H, V, ""))
            if prev is not None:
                m.add(Y * 70 + X > prev)
            prev = Y * 70 + X
    m.add_no_overlap_2d(ix, iy)
    return solve(m, 0.5, 1)[1]["status"]


def remove_transit(q):
    demand = Counter(demand_rows(q.get("核心", {}).get("收货", [])))
    for _, n, ins, _, _ in roles(q):
        for tag in ins:
            demand[tag] += n
    rows = list(q["过界带"])
    incoming = Counter((r["货"], r["速"]) for r in rows if r["向"] == "进")
    for (it, speed), n in (incoming - demand).items():
        for io in ("进", "出"):
            for _ in range(n):
                r = next(
                    r for r in rows if (r["货"], r["速"], r["向"]) == (it, speed, io)
                )
                rows.remove(r)
    return dict(q, 过界带=rows)


class FreePower(Block):
    """只在生成机器供电蕴含时授予免费供电，不改变网格和任何边口。"""

    def machines(self):
        original = self.existing
        self.existing = self.grid
        try:
            super().machines()
        finally:
            self.existing = original


def diagnose(folder):
    r = read(folder / "结果.json")
    q = read(folder / "题目.json")
    special = {}
    if any("半圈种植" in k for k in q["规格"]):
        try:
            special["splitter_area"] = bounded(native, 3)(
                q,
                read(folder / "segments.json"),
                folder / "原生分流补测",
                317 + r["i"],
                1,
            )
        except (
            FixtureFailure,
            InvalidCandidate,
            SearchMiss,
            TimeoutExpired,
            IndexError,
        ) as err:
            special["splitter_trial"] = (
                type(err).__name__ if isinstance(err, TimeoutExpired) else str(err)
            )
    if r["result"] == "零步通过":
        return dict(i=r["i"], cause="零步通过", **special)
    bare, poles = r["packing"]
    out = dict(i=r["i"], bare=bare, poles=poles, **special)
    if bare == "证无解":
        out["cause"] = "裸机身装箱矛盾"
    elif poles == "证无解":
        out["cause"] = "机身含桩装箱矛盾"
    elif (out.setdefault("mouth_pack", input_packing(q))) == "INFEASIBLE":
        out["cause"] = "机身桩与机器收货面必需带格冲突"
    elif (out.setdefault("fixed", fixed_pack(q))) == "INFEASIBLE":
        out["cause"] = "固定设施及墙口出带格与机身桩装箱矛盾"
    else:
        loose = Block(q, False, True)
        relaxed = solve(loose.m, 2, 1)[1]["status"]
        out["face"] = relaxed
        if relaxed in OK and r["exact"]["status"] == "INFEASIBLE":
            out["cause"] = "真实边段配额排除了自由边解"
        elif r["transit"] and relaxed == "INFEASIBLE":
            stripped = remove_transit(q)
            out["no_transit"] = solve(Block(stripped, False, True).m, 2, 1)[1]["status"]
            out["cause"] = (
                "去掉必借道后自由边可行"
                if out["no_transit"] in OK
                else "自由四边精确模型仍无解"
            )
        elif relaxed == "INFEASIBLE":
            out["cause"] = "自由四边精确模型仍无解"
        elif r["result"] == "INFEASIBLE":
            out["cause"] = "完整分段精确模型证否，未定位更小矛盾"
        elif r["result"] == "验收未过":
            out["cause"] = "候选未通过正式封口复验"
        else:
            out["cause"] = "时限内未决"
    seg = read(folder / "segments.json")
    if r["result"] == "INFEASIBLE" and q["规格"] and out.get("fixed") in OK:
        gratis = FreePower(q, False, True)
        ports(gratis, seg)
        out["unpowered"] = solve(gratis.m, 3, 1)[1]["status"]
        if out["unpowered"] in OK:
            out["cause"] = "相同分段免桩供电可行"
    if r["result"] == "UNKNOWN":
        b = Block(q, False, True)
        ports(b, seg)
        s, extended = solve(b.m, 60, 1, r["exact"]["seed"])
        out["extended"] = extended
        if extended["status"] in OK:
            bodies, nets, _ = decode(b, s)
            try:
                out["extended_area"] = certify_one(
                    q, seg, bodies, nets, folder / "延时诊断"
                )
                out["cause"] = "同种子60秒取得零步实物"
            except (InvalidCandidate, FixtureFailure) as err:
                out["extended_certification"] = str(err)
        elif extended["status"] == "INFEASIBLE":
            out["cause"] = "同种子60秒取得精确否证"
    return out


def measure(folder, jobs):
    with ProcessPoolExecutor(max_workers=jobs) as pool:
        rows = list(pool.map(diagnose, sorted(folder.glob("叶[0-9][0-9]"))))
    write(folder / "分因.json", rows)
    return rows
