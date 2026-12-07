"""逐邻居累计钉格。单次固定重连只有严格证否才转到可动机位。"""

from collections import defaultdict
from time import monotonic
from unittest.mock import patch
from macro_common import (
    SIDES,
    OK,
    edge,
    step,
    solve,
    bounded,
    output,
    log,
    FixtureFailure,
    area_account,
)
from macro_solver import Domain, route, run_block
from assemble import join, Rejected


def pinned(plan, i, assigned):
    q = plan["blocks"][i]
    sections = []
    for r in plan["segments"][i]:
        j = r["peer"]
        if j not in assigned:
            sections.append(r)
            continue
        slots = []
        for pin in assigned[j][0]["实际格位"]:
            d = SIDES.index(pin["边"])
            c = step(tuple(pin["位置"]), d)
            ofs = c[d % 2] - q["框"][d % 2]
            if (
                r["side"] == SIDES[(d + 2) % 4]
                and r["io"] != pin["向"]
                and (r["item"], r["rate"]) == (pin["货"], pin["速"])
                and ofs in r["slots"]
                and c == edge(q["框"], r["side"], ofs)
            ):
                slots.append(ofs)
        if len(slots) != r["n"]:
            raise ValueError("邻居固定格数与上层配额不合")
        sections.extend(dict(r, slots=[t], n=1) for t in slots)
    return sections


def align(parent, plan, solutions, end, seed, workers, dest):
    from macro_common import trace_segments, mixed_fixture
    import assemble

    dest.mkdir(parents=True, exist_ok=True)
    for order in (range(len(solutions)), reversed(range(len(solutions)))):
        assigned = {}
        for i in order:
            if monotonic() >= end:
                return None
            q = plan["blocks"][i]
            seg = pinned(plan, i, assigned)
            seen, g = solutions[i]
            try:
                trace_segments(q, seg, seen)
            except ValueError:
                trial = dest / f"序{next(iter(assigned))}-块{i}"
                output(trial / "合同.json", dict(q=q, segments=seg))
                output(trial / "单位.json", g)
                seen, rec = route(
                    Domain(q, seg),
                    g,
                    min(end, monotonic() + 5),
                    seed + i,
                    workers,
                    trial,
                )
                log(dest / "对口.jsonl", i=i, passed=bool(seen), **rec)
                if rec["status"] == "INFEASIBLE":
                    seen, g, _ = run_block(
                        q,
                        seg,
                        min(end, monotonic() + 14),
                        seed + i,
                        workers,
                        trial / "重摆",
                        g,
                    )
                if not seen:
                    break
            assigned[i] = seen, g
        if len(assigned) != len(solutions):
            continue
        q = dict(parent)
        for name in ("核心", "空地"):
            if name in q:
                q[name] = next(z[name] for z in plan["blocks"] if name in z)
        links = {}
        for seen, _ in assigned.values():
            pins = {}
            for pin in seen["实际格位"]:
                c = tuple(pin["位置"])
                n = step(c, SIDES.index(pin["边"]))
                pins[pin["名"]] = (c, n) if pin["向"] == "出" else (n, c)
            for line in seen["线路"]:
                if line["从"] in pins and line["到"] in pins:
                    links[pins[line["从"]]] = pins[line["到"]]
        import networkx as nx

        graph = nx.DiGraph(list(links.items()))
        if not nx.is_directed_acyclic_graph(graph):
            log(dest / "拼验.jsonl", rejected="跨块纯运输环")
            continue
        try:
            with patch.object(assemble, "mixed_fixture", bounded(mixed_fixture, 2)):
                ans = bounded(join, 4)(
                    q,
                    plan["blocks"],
                    [assigned[i][0] for i in range(len(solutions))],
                    dest,
                )
        except (Rejected, FixtureFailure) as err:
            log(dest / "拼验.jsonl", rejected=str(err))
            continue
        return ans
    return None
