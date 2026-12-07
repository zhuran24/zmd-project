"""独立单线程重验。发现现场全部封口图，再按账抽取证书；任何一处未决都单列。"""

import argparse
import json
from pathlib import Path
import random
import subprocess
from collections import Counter, defaultdict
from time import monotonic
from macro_common import (
    RUN,
    SIM,
    OK,
    cp,
    key,
    read,
    output,
    rect_cells,
    step,
    solve,
    shape_counts,
    area_account,
)
from relax_macro import Packing, signature, bare
from macro_solver import Segmented
from unit_model import Domain, Units, projection
from truth_samples import truth_samples
from macro_common import SIDES, edge, validate_contract, geometry, cases
from experiment import MATRIX


def check_plan(plan, parent, k, cap):
    blocks = plan["blocks"]
    segs = plan["segments"]
    assert len(blocks) == len(segs) == k
    owner = {}
    stocks = Counter()
    ore = Counter()
    slots = set()
    outlets = Counter()
    internal = Counter()
    for i, q in enumerate(blocks):
        validate_contract(q)
        assert 0 < sum(q["规格"].values()) <= cap or (
            "空地" in q and q["框"][2:] == [6, 6]
        )
        stocks.update(q["规格"])
        cells = rect_cells(q["框"])
        assert owner.keys().isdisjoint(cells)
        owner.update(dict.fromkeys(cells, i))
        fixed = set()
        for _, rect in geometry(q):
            occ = rect_cells(rect)
            assert occ <= cells and not occ & fixed
            fixed |= occ
        for r in q.get("墙口", []):
            for j in range(r["数"]):
                ore[r["矿"]] += 1
                slot = (r["边"], q["框"][int(r["边"] == "左")] + r["起"] + 3 * j)
                assert slot not in slots
                slots.add(slot)
    assert set(owner) == rect_cells(parent["框"]) and stocks == Counter(parent["规格"])
    assert ore == Counter(
        {t: sum(r["数"] for r in parent.get("墙口", []) if r["矿"] == t) for t in ore}
    )
    original_slots = {
        (r["边"], parent["框"][int(r["边"] == "左")] + r["起"] + 3 * j)
        for r in parent.get("墙口", [])
        for j in range(r["数"])
    }
    assert slots == original_slots
    for name in ("核心", "空地"):
        assert sum(name in q for q in blocks) == int(name in parent)
    for i, (q, rows) in enumerate(zip(blocks, segs)):
        quota = Counter()
        for r in rows:
            d = SIDES.index(r["side"])
            peer = r["peer"]
            tag = (r["side"], r["io"], r["item"], r["rate"])
            slots = set(r["slots"])
            real = {
                t
                for t in range(q["框"][2 + d % 2])
                if owner.get(step(edge(q["框"], r["side"], t), d)) == peer
            }
            assert slots == real and r["n"] <= len(slots)
            quota[tag] += r["n"]
            if peer is None:
                outlets[tag] += r["n"]
            else:
                internal[i, peer, r["io"], r["item"], r["rate"]] += r["n"]
        assert quota == Counter(
            (r["边"], r["向"], r["货"], r["速"]) for r in q["过界带"]
        )
    assert outlets == Counter(
        (r["边"], r["向"], r["货"], r["速"]) for r in parent["过界带"]
    )
    counts = Counter()
    for a, b, it, rate, n in plan["lines"]:
        counts[a, b, "出", it, rate] += n
        counts[b, a, "进", it, rate] += n
    assert counts == internal and sum(n for *_, n in plan["lines"]) == plan["cross"]


def block_load(q):
    area = area_account(q)
    powered = bool(sum(q["规格"].values()) or q.get("成品箱"))
    return (
        area["机身"]
        + area["固定及预留"]
        + area["成品箱"]
        + 4 * powered
        + sum(r["数"] for r in q.get("墙口", []))
        + len(q["过界带"])
    )


def check_balance(plan, parent):
    blocks = plan["blocks"]
    k = len(blocks)
    loads = [block_load(q) for q in blocks]
    assert loads == plan["loads"]
    A = parent["框"][2] * parent["框"][3]
    nominal = block_load(parent) + 4 * (k - 1)
    ref = round(100 * nominal / A)
    for q, load in zip(blocks, loads):
        if not q["规格"]:
            continue
        area = q["框"][2] * q["框"][3]
        assert (ref - 6) * area <= 100 * load <= (ref + 9) * area
        assert 4 * sum(loads) <= 5 * k * load <= 6 * sum(loads)


def check_dispatch(folder):
    """Reconstruct the order and the cache directly from accepted block artifacts."""
    accepted = set()
    log = readlines(folder / "外循环.jsonl")
    stats = Counter()
    settings = read(folder / "参数.json")
    assert settings["workers"] == len(set(settings["cpus"])) == 4
    for r in log:
        root = folder / f"轮{r['turn']:04}"
        if not (root / "提案.json").exists():
            assert not r["blocks"]
            continue
        plan = read(root / "提案.json")
        blocks = r["blocks"]
        assert len(blocks) == len(plan["blocks"])
        has_failed = any(b["relax"] == "INFEASIBLE" for b in blocks)
        for b in sorted(blocks, key=lambda b: (b["i"] - r["turn"] + 1) % len(blocks)):
            i = b["i"]
            ident = key([plan["blocks"][i], plan["segments"][i]])
            directory = root / f"块{i}"
            st = b["relax"]
            where = b["stop"]
            if where == "复用零步":
                assert (
                    st in OK | {"UNKNOWN"}
                    and ident in accepted
                    and not directory.exists()
                )
                disposition = "复用"
            elif where == "联合放宽证否":
                assert st == "INFEASIBLE" and not directory.exists()
                disposition = "快证"
            elif where == "同轮已失败未问":
                assert has_failed and st in OK | {"UNKNOWN"} and not directory.exists()
                disposition = "短路"
            elif where == "整档截止":
                assert r is log[-1] and not directory.exists()
                disposition = "截止"
            else:
                assert st in OK | {"UNKNOWN"} and not has_failed
                assert (directory / "合同.json").exists()
                calls = readlines(directory / "内循环.jsonl")
                assert len(calls) == b["turns"]
                if where == "零步通过":
                    assert list(directory.glob("位*/见证.json"))
                    accepted.add(ident)
                else:
                    has_failed = True
                disposition = "实问"
            stats[st, disposition] += 1
    return [[st, label, n] for (st, label), n in sorted(stats.items())]


def readlines(p):
    return [json.loads(l) for l in p.read_text().splitlines()] if p.exists() else []


def cold_solve(make_model, budgets):
    """Start fresh on each single-worker retry; never promote an undecided status."""
    attempts = []
    for seconds in budgets:
        model = make_model()
        t = monotonic()
        _, st = solve(model, t + seconds, workers=1)
        attempts.append(dict(status=st, seconds=monotonic() - t, limit=seconds))
        if st != "UNKNOWN":
            break
    return st, attempts


def cold_region(dom, g, cut):
    # For each endpoint group independently choose how many endpoints fall inside.
    # Even this relaxation must fail across the actual open cut edges.
    free, groups = projection(dom, g)
    region = set(map(tuple, cut["cells"]))
    exterior = free - region
    capacity = sum(step(c, d) in exterior for c in region & free for d in range(4))
    m = cp.CpModel()
    net = defaultdict(list)
    lower = Counter()
    upper = Counter()
    for source, t, n, sites in groups:
        low = max(0, n - len(sites - region))
        high = min(n, len(sites & region))
        if low > high:
            m.add_bool_or([])
            continue
        z = m.new_int_var(low, high, "")
        net[t].append(z if source else -z)
        lower[t] += low if source else -high
        upper[t] += high if source else -low
    deficit = sum(max(0, lower[t], -upper[t]) for t in net)
    occupied = []
    for values in net.values():
        v = m.new_int_var(0, capacity, "")
        m.add(v >= sum(values))
        m.add(v >= -sum(values))
        occupied.append(v)
    m.add(sum(occupied) <= capacity)
    _, st = solve(m, monotonic() + 5)
    if (capacity, deficit) != (cut["capacity"], cut["deficit"]):
        raise ValueError("分隔账不一致")
    return st


def matches(c, q, segments):
    other = signature(q, segments)
    if other["size"] != c["size"] or any(
        a < b for a, b in zip(other["shape"], c["shape"])
    ):
        return False
    if c["frame"] is None:
        return True
    if c["frame"] != other["frame"] or c["walls"] != json.loads(
        json.dumps(other["walls"])
    ):
        return False
    for name in ("core", "reserve"):
        if c[name] and c[name] != other[name]:
            return False
    return other["boxes"] >= c["boxes"] and all(
        any(
            (a, b, j) == (s, io, k) and set(opts) <= set(ts) and num >= n
            for a, b, opts, j, num in other["segments"]
        )
        for s, io, ts, k, n in c["segments"]
    )


def audit(batch, limit=20):
    root = RUN / batch
    positive = list(truth_samples())
    reports = dict(sim=[], physical=[], regions=[], positive=[])
    # Discover maps independently, including fixtures from exploratory tests.
    maps = sorted([*RUN.rglob("sealed.json"), *RUN.rglob("封口.json")])
    for path in maps:
        sim = subprocess.run([SIM, path, "--走", "0"], capture_output=True, timeout=15)
        ok = False
        if sim.returncode == 0:
            rows = json.loads(sim.stdout)["摆件"]
            ok = len(rows) == len(read(path)["施工"])
            seen = path.with_name("见证.json")
            if seen.exists():
                n = len(read(seen)["施工清单"]["施工"])
                ok = ok and all(r["有电"] is not False for r in rows[:n])
        reports["sim"].append(
            dict(path=str(path.relative_to(RUN)), passed=ok, code=sim.returncode)
        )
    reports["plans"] = []
    for folder in [root]:
        for path in sorted(folder.glob("*/轮*/提案.json")):
            plan = read(path)
            name, _, _, k, cap, *_ = MATRIX[path.parents[1].name]
            frames = [q["框"] for q in plan["blocks"]]
            x = min(f[0] for f in frames)
            y = min(f[1] for f in frames)
            parent = dict(
                dict(cases())[name],
                框=[
                    x,
                    y,
                    max(f[0] + f[2] for f in frames) - x,
                    max(f[1] + f[3] for f in frames) - y,
                ],
            )
            check_plan(plan, parent, k, cap)
            if "loads" in plan:
                check_balance(plan, parent)
            reports["plans"].append(str(path.relative_to(RUN)))
    reports["dispatch"] = {
        p.parent.name: check_dispatch(p.parent)
        for p in sorted(root.glob("*/参数.json"))
    }
    # These timestamps are the local measurement files written at start and end.
    # Seat locks and affinity enforce the bound independently of this cross-check.
    events = []
    for settings in root.glob("*/参数.json"):
        cpus = set(read(settings)["cpus"])
        events.extend(
            [
                (settings.stat().st_mtime_ns, 1, cpus),
                ((settings.parent / "结果.json").stat().st_mtime_ns, -1, cpus),
            ]
        )
    live = set()
    peak = 0
    for _, direction, cpus in sorted(events, key=lambda event: event[:2]):
        if direction < 0:
            assert cpus <= live
            live -= cpus
        else:
            assert not live & cpus
            live |= cpus
            peak = max(peak, len(live))
    assert not live and peak <= 12
    reports["seat_peak"] = peak
    reports["batch_sim"] = [
        r for r in reports["sim"] if Path(r["path"]).parts[0] == batch
    ]
    regions = []
    unique = set()
    for src in sorted(root.rglob("反馈.json")):
        for cut in read(src)["regions"]:
            ident = key([read(src.parent.parent / "合同.json"), cut["cells"]])
            if ident not in unique:
                regions.append((src, cut))
                unique.add(ident)
    rng = random.Random(5903)
    samples = rng.sample(regions, min(limit, len(regions)))
    positive_models = [Units(Domain(q, seg), known=g) for q, seg, g in positive]
    for src, cut in samples:
        rec = read(src.parent.parent / "合同.json")
        q = rec["q"]
        dom = Domain(q, rec["segments"])
        g = read(src.parent / "单位.json")
        region_st = cold_region(dom, g, cut)
        st, retries = cold_solve(lambda: Segmented(dom, g).m, (30, 90, 180))
        reports["regions"].append(
            dict(
                path=str(src.relative_to(RUN)),
                status=st,
                projected=region_st,
                attempts=retries,
                size=len(cut["cells"]),
                capacity=cut["capacity"],
                need=cut["deficit"],
            )
        )
        for u in positive_models:
            ox, oy = q["框"][:2]
            x, y = u.dom.frame[:2]
            region = {(a - ox + x, b - oy + y) for a, b in cut["cells"]} & u.dom.cells
            u.region(region)
    for u in positive_models:
        _, st = solve(u.m, monotonic() + 15)
        reports["positive"].append(
            dict(frame=u.dom.frame, status=st, regions=len(samples))
        )
    for src in sorted(root.rglob("永久.jsonl")):
        for row in readlines(src):
            c = row["cut"]
            st, retries = cold_solve(lambda: Packing(c).m, (60, 180))
            # Offline strengthening uses its own clock. Only a cold proof may remove a premise.
            reduced = c
            if st == "INFEASIBLE":
                for candidate in (bare(c), dict(c, segments=[], restrict_direct=False)):
                    _, proof = solve(Packing(candidate).m, monotonic() + 1.5)
                    if proof == "INFEASIBLE":
                        reduced = candidate
                        break
                if reduced["segments"]:
                    for section in c["segments"]:
                        candidate = dict(
                            reduced,
                            segments=[r for r in reduced["segments"] if r != section],
                        )
                        _, proof = solve(Packing(candidate).m, monotonic() + 0.65)
                        if proof == "INFEASIBLE":
                            reduced = candidate
            hits = [
                i for i, (q, seg, g) in enumerate(positive) if matches(reduced, q, seg)
            ]
            reports["physical"].append(
                dict(
                    path=str(src.relative_to(RUN)),
                    turn=row["turn"],
                    block=row["block"],
                    status=st,
                    positive_hits=hits,
                    attempts=retries,
                    reduced=reduced,
                    deleted_segments=len(c["segments"]) - len(reduced["segments"]),
                )
            )
    reports["population"] = len(regions)
    reports["passed"] = (
        all(r["passed"] for r in reports["sim"])
        and len(samples) >= limit
        and all(
            r["status"] == r["projected"] == "INFEASIBLE" for r in reports["regions"]
        )
        and all(r["status"] in OK for r in reports["positive"])
        and all(
            r["status"] == "INFEASIBLE" and not r["positive_hits"]
            for r in reports["physical"]
        )
    )
    output(root / "独立复核.json", reports)
    print({k: len(v) if isinstance(v, list) else v for k, v in reports.items()})
    return reports


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("batch", default="修后正式", nargs="?")
    args = ap.parse_args()
    if "/" in args.batch or args.batch in ("", ".", ".."):
        ap.error("批次须为单层目录名")
    if not audit(args.batch)["passed"]:
        raise SystemExit(1)
