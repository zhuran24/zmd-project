"""在实际共边内逐邻冻结或重排格位。每张采用图都由原拼验入口验收。"""

from collections import Counter, defaultdict, deque
from itertools import pairwise
from subprocess import TimeoutExpired
from time import monotonic

from scipy.optimize import linear_sum_assignment

from leaf import FIELDS, SIDES, key, step
from assemble import Rejected
from common import FixtureFailure, InvalidCandidate
from fit import contracts_for, good_segments, line_counts, pin_rows, proposals, satisfies, seal
from plans import neighbours, owners, segments


MAX_ORDERS = 5
MAX_CYCLE_ALTERNATIVES = 12
MATCH_PREFERENCES = ((2, 2), (3, 1), (1, 3))


def witness_pins(witness):
    return tuple(sorted(tuple(row[f] for f in FIELDS) for row in witness["实际格位"]))


def matches(plan, leaf, q, witness):
    fields = FIELDS[:-1]
    actual = Counter(tuple(row[f] for f in fields) for row in witness["实际格位"])
    wanted = Counter(tuple(row[f] for f in fields) for row in q["过界带"])
    return actual == wanted and good_segments(plan, leaf, witness) and satisfies(q, witness)


def transport_cycles(plan, chosen):
    """跟踪实际边到边线路。以跨缝的有向格对和货速区分边口。"""
    links = {}
    for leaf, witness in chosen.items():
        incoming, outgoing = {}, {}
        for neighbor, pin in pin_rows(plan, leaf, witness):
            if neighbor not in chosen:
                continue
            pos = tuple(pin["位置"])
            other = step(pos, SIDES.index(pin["边"]))
            use = pin["货"], pin["速"]
            if pin["向"] == "进":
                incoming[pin["名"]] = (other, pos, *use)
            else:
                outgoing[pin["名"]] = (pos, other, *use)
        for line in witness["线路"]:
            if line["从"] in incoming and line["到"] in outgoing:
                links[incoming[line["从"]]] = (outgoing[line["到"]], leaf)
    seen = set()
    cycles = []
    for start in links:
        path = {}
        while start in links and start not in seen:
            if start in path:
                ring = list(path)[path[start] :]
                cycles.append([dict(叶=links[u][1], 进缝=u) for u in ring])
                break
            path[start] = len(path)
            start = links[start][0]
        seen.update(path)
    return cycles


def internal_slots(plan, leaf, witness):
    faces = defaultdict(set)
    for neighbor, pin in pin_rows(plan, leaf, witness):
        if neighbor not in plan["叶"]:
            continue
        pos = tuple(pin["位置"])
        across = step(pos, SIDES.index(pin["边"]))
        src, dst = (pos, across) if pin["向"] == "出" else (across, pos)
        faces[neighbor].add((src, dst, pin["货"], pin["速"]))
    return faces


def pair_alternatives(plan, chosen, ring, pool):
    """换一对圈内邻叶的实物，保持它们和其余叶的接口。"""
    names = [row["叶"] for row in ring]
    across = {tuple(sorted((a, b))) for a, b in pairwise([*names, names[0]])}
    for a, b in sorted(across):
        options = []
        for leaf, other in ((a, b), (b, a)):
            current = internal_slots(plan, leaf, chosen[leaf])
            current.pop(other, None)
            aligned = []
            for witness in pool[leaf]:
                faces = internal_slots(plan, leaf, witness)
                middle = faces.pop(other, set())
                if faces == current:
                    aligned.append((witness, middle))
            options.append(aligned)
        for first, first_slots in options[0]:
            for second, second_slots in options[1]:
                if first is chosen[a] and second is chosen[b]:
                    continue
                if first_slots == second_slots:
                    yield chosen | {a: first, b: second}


def shared_slots(plan, pool, preference):
    """按双方的实物接口选同一组格位，冲突货带在该段内一并分派。"""
    leaves = plan["叶"]
    own = owners(plan)
    edges = defaultdict(list)
    for (src, dst, item), count in sorted(line_counts(plan).items()):
        if src in leaves and dst in leaves:
            edges[tuple(sorted((src, dst)))].extend([(src, dst, item)] * count)

    selected = {k: [] for k in leaves}
    for (a, b), lanes in edges.items():
        section = [
            (s, ts) for (nb, s), ts in neighbours(plan, a, own).items() if nb == b
        ]
        if len(section) != 1 or len(lanes) > len(section[0][1]):
            raise ValueError(f"公共边段无容量 {a} {b}")
        side, slots = section[0]
        opposite = SIDES[(SIDES.index(side) + 2) % len(SIDES)]
        axis = int(side in "左右")
        offset = leaves[a]["框"][axis] - leaves[b]["框"][axis]
        fits = []
        voted = [defaultdict(Counter), defaultdict(Counter)]
        for votes, leaf, nb, face, shift in zip(
            voted, (a, b), (b, a), (side, opposite), (0, -offset), strict=True
        ):
            seen = set()
            for witness in pool[leaf]:
                digits = witness_pins(witness)
                if digits in seen:
                    continue
                seen.add(digits)
                for peer, row in pin_rows(plan, leaf, witness):
                    if peer == nb and row["边"] == face:
                        votes[row["向"], row["货"]][row["格"] + shift] += 1
        for j, (src, _, item) in enumerate(lanes):
            out = src == a
            aa, bb = ("出", "进") if out else ("进", "出")
            va, vb = voted[0][aa, item], voted[1][bb, item]
            midpoint = slots[(2 * j + 1) * len(slots) // (2 * len(lanes))]
            costs = []
            for slot in slots:
                near_a = min((abs(slot - pos) for pos in va), default=0)
                near_b = min((abs(slot - pos) for pos in vb), default=0)
                reward = preference[0] * int(slot in va) + preference[1] * int(slot in vb)
                costs.append(
                    near_a * preference[0]
                    + near_b * preference[1]
                    + abs(slot - midpoint) / (2 * len(slots))
                    - 10 * reward
                )
            fits.append(costs)
        rows, cols = linear_sum_assignment(fits)
        for i, j in zip(rows, cols, strict=True):
            src, _, item = lanes[i]
            aa, bb = ("出", "进") if src == a else ("进", "出")
            slot = slots[j]
            selected[a].append(dict(边=side, 向=aa, 货=item, 速=20, 格=slot))
            selected[b].append(dict(边=opposite, 向=bb, 货=item, 速=20, 格=slot + offset))
    table = {}
    for k, base in leaves.items():
        rest = list(base["过界带"])
        for row in selected[k]:
            rest.remove({f: row[f] for f in FIELDS if f != "格"})
        table[k] = dict(base, 过界带=selected[k] + rest)
    return table


def join_candidate(p, directory, fetch, free, deadline):
    """fetch(叶, 合同, 边段, 种子) -> (记录, 已验见证或 None)。"""
    leaves = p["叶"]
    sections = {k: sorted(segments(p, k)) for k in leaves}
    pool = {k: [] for k in leaves}
    fingerprints = {k: set() for k in leaves}
    notes, tried, rejected = [], set(), set()
    known_loops = {}
    failed = Counter()
    walls = {k: len(leaves[k].get("墙口", ())) for k in leaves}
    load = {k: len(leaves[k]["过界带"]) for k in leaves}

    def remember(k, witness):
        fp = key(witness)
        if fp not in fingerprints[k]:
            fingerprints[k].add(fp)
            pool[k].append(witness)

    def validate(chosen, method):
        pending = deque([(chosen, method)])
        visited = set()
        alternatives = 0
        while pending and monotonic() < deadline:
            current, label = pending.popleft()
            fingerprint = key(current)
            if fingerprint in visited or fingerprint in rejected:
                continue
            visited.add(fingerprint)
            loops = known_loops.get(fingerprint)
            if loops is None:
                loops = transport_cycles(p, current)
                if loops:
                    known_loops[fingerprint] = loops
                    notes.append(dict(方法=label, 状态="跨叶纯运输圈", 圈=loops))
            if not loops:
                try:
                    seal(directory, p, current)
                except (
                    AssertionError,
                    FixtureFailure,
                    InvalidCandidate,
                    Rejected,
                    RuntimeError,
                    StopIteration,
                    TimeoutExpired,
                    ValueError,
                ) as exc:
                    rejected.add(fingerprint)
                    notes.append(dict(方法=label, 状态="拼验未过", 原因=repr(exc)))
                    continue
                notes.append(dict(方法=label, 状态="正式零步通过"))
                return current
            ring = min(loops, key=len)
            affected = sorted({row["叶"] for row in ring})
            failed.update(affected)
            for option in pair_alternatives(p, current, ring, pool):
                if alternatives >= MAX_CYCLE_ALTERNATIVES:
                    break
                if key(option) not in visited:
                    pending.append((option, "圈内两叶换格组"))
                    alternatives += 1
        return None

    for k, witness in free.items():
        if witness and matches(p, k, leaves[k], witness):
            remember(k, witness)

    def attempt(order, method, table=None):
        chosen = {}
        for k in order:
            q = table[k] if table is not None else contracts_for(p, k, chosen)
            witness = next((s for s in pool[k] if satisfies(q, s)), None)
            if witness is None:
                if monotonic() >= deadline:
                    return None
                record, witness = fetch(k, q, sections[k], 151 + len(tried))
                if witness and matches(p, k, q, witness):
                    remember(k, witness)
                else:
                    failed[k] += 1
                    notes.append(
                        dict(
                            方法=method,
                            叶=k,
                            顺序=order,
                            钉格=sum("格" in row for row in q["过界带"]),
                            状态=record.get("状态") if not witness else "格位见证不合",
                            记录=record.get("记录"),
                        )
                    )
                    return None
            chosen[k] = witness

        return validate(chosen, method)

    def walk(order):
        signature = tuple(order)
        if signature in tried or monotonic() >= deadline:
            return None
        tried.add(signature)
        return attempt(order, "逐邻")

    tight = sorted(
        leaves, key=lambda k: (-len(sections[k]), -load[k], -walls[k], k)
    )
    vertical = sorted(leaves, key=lambda k: leaves[k]["框"][:2][::-1])
    horizontal = sorted(leaves, key=lambda k: leaves[k]["框"][:2])
    for order in (tight, vertical):
        chosen = walk(order)
        if chosen:
            return chosen, notes

    # Let a leaf blocked by the first neighbor set its own digit before fixing
    # complete pin tables. Later orders can use witnesses produced by that work.
    chosen = walk(sorted(tight, key=lambda k: -failed[k]))
    if chosen:
        return chosen, notes

    pinsets = set()
    for preference in (*MATCH_PREFERENCES, None):
        if monotonic() >= deadline:
            break
        if preference is None:
            table = proposals(None, p, {}, "均排")
            method = "共边均排"
        else:
            table = shared_slots(p, pool, preference)
            method = f"双侧实物格位 {preference[0]}:{preference[1]}"
        signature = key(table)
        if not table or signature in pinsets:
            continue
        pinsets.add(signature)
        order = sorted(tight, key=lambda k: -failed[k])
        chosen = attempt(order, method, table)
        if chosen:
            return chosen, notes

    for order in (
        sorted(tight, key=lambda k: -failed[k]),
        tight[::-1],
        horizontal,
        vertical[::-1],
    ):
        if len(tried) >= MAX_ORDERS:
            break
        chosen = walk(order)
        if chosen:
            return chosen, notes
    if monotonic() >= deadline:
        notes.append(dict(状态="没结论", 原因="对格到时"))
    return None, notes
