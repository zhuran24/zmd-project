"""按几何紧度逐邻定格。候选须追线无运输孤环，并通过正式零步。"""
from collections import Counter, defaultdict, deque
from subprocess import TimeoutExpired
from time import monotonic

from scipy.optimize import linear_sum_assignment

import shared  # 初始化沿用的拼验与题库模块路径
from assemble import Rejected
from common import FixtureFailure, InvalidCandidate
from contracts import body_area
from fit import contracts_for, line_counts, pin_rows, proposals, satisfies, seal
from join2d import (MAX_CYCLE_ALTERNATIVES, internal_slots, matches, pair_alternatives,
                    transport_cycles, witness_pins)
from leaf import FIELDS, SIDES, key
from plans import neighbours, owners, segments

MAX_ORDERS = 8


class JoinFetch:
    """根搜索和挤压通过同一叶表实问。采样只发原生搜索。"""
    def __init__(self, table, directory, deadline, seconds, purpose):
        self.table = table
        self.directory = directory
        self.deadline = deadline
        self.seconds = seconds
        self.purpose = purpose

    def __call__(self, k, q, band, seed):
        left = self.deadline - monotonic()
        if left <= 0:
            return dict(状态="没结论", 原因="对格到时"), None
        return self.table.ask(self.directory, k, q, band, seed, min(left, self.seconds),
                              purpose=self.purpose)

    def sample(self, k, q, band, seed, seconds, exclude):
        return self.table.sample(self.directory, k, q, band, seed, seconds, exclude,
                                 purpose=self.purpose + "采样")


def leaf_orders(plan):
    leaves = plan["叶"]
    slack, ranks = {}, {}
    adjacent = {k: set() for k in leaves}
    for k, q in leaves.items():
        w, h = q["框"][2:]
        width = w - int(bool(q.get("墙口")))
        lanes = len(q["过界带"])
        slack[k] = max(0, width * h - body_area(q) - 4) / max(1, lanes)
        ranks[k] = (slack[k], min(width, h), -lanes, k)
    for a, b, _, count in plan["线路"]:
        if count and a in leaves and b in leaves:
            adjacent[a].add(b)
            adjacent[b].add(a)
    tight = sorted(leaves, key=ranks.__getitem__)
    connected, picked = [], set()
    while len(connected) < len(tight):
        remaining = [k for k in tight if k not in picked]
        k = next((k for k in remaining if adjacent[k] & picked), remaining[0])
        connected.append(k)
        picked.add(k)
    return tight, connected, slack, adjacent


def shared_slots(plan, pool, slack):
    """按双方的实物接口选同一组格位，冲突货带在该段内一并分派。"""
    leaves = plan["叶"]
    own = owners(plan)
    edges = defaultdict(list)
    for (src, dst, item), count in sorted(line_counts(plan).items()):
        if src in leaves and dst in leaves:
            edges[tuple(sorted((src, dst)))].extend([(src, dst, item)] * count)

    selected = {k: [] for k in leaves}
    for (a, b), lanes in edges.items():
        preference = (4 if slack[a] < slack[b] else 1, 4 if slack[b] < slack[a] else 1)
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
    started = monotonic()
    sample_end = started + min(10.0, max(0.0, deadline - started) * 0.2)
    leaves = p["叶"]
    sections = {k: sorted(segments(p, k)) for k in leaves}
    pool = {k: [] for k in leaves}
    fingerprints = {k: set() for k in leaves}
    notes, tried, rejected = [], set(), set()
    known_loops = {}
    failed = Counter()
    tight, connected, slack, adjacent = leaf_orders(p)
    faces = {k: [] for k in leaves}

    def remember(k, witness):
        fp = key(witness)
        if fp not in fingerprints[k]:
            fingerprints[k].add(fp)
            pool[k].append(witness)
            faces[k].append(internal_slots(p, k, witness))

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
                    notes.append(dict(方法=label, 状态="拼验未过", 原因=shared.diagnostic(exc)))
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


    sample = getattr(fetch, "sample", None)
    if sample is not None:
        candidates = tight[:4]
        schedule = [(k, seed) for seed in (347, 761) for k in candidates]
        sampled = []
        remaining = sample_end - started
        for i, (k, seed) in enumerate(schedule):
            left = min(remaining, sample_end - monotonic() - 0.02)
            seconds = min(1.0, left / (len(schedule) - i))
            if seconds < 0.04:
                break
            remaining -= seconds
            exclude = {witness_pins(s) for s in pool[k]}
            reply, witness = sample(k, leaves[k], sections[k], seed, seconds, exclude)
            novel = bool(witness and witness_pins(witness) not in exclude)
            if novel:
                if not matches(p, k, leaves[k], witness):
                    raise ValueError("采样见证未满足原合同的真实共边")
                remember(k, witness)
            sampled.append(dict(叶=k, 种子=seed, 时限=seconds, 结果=reply["状态"],
                                新格组=novel, 记录=reply.get("记录")))
        notes.append(dict(方法="紧叶采样", 紧度序=tight, 连通序=connected, 单位余量=slack,
                          预算秒=sample_end-started, 用时秒=monotonic()-started, 采样=sampled))

    pending = deque([connected, tight])
    def attempt(order, method, table=None):
        chosen = {}
        for k in order:
            if monotonic() >= deadline:
                return None
            q = table[k] if table is not None else contracts_for(p, k, chosen)
            eligible = [i for i, s in enumerate(pool[k]) if satisfies(q, s)]
            if eligible:
                def compatibility(i):
                    value = 0.0
                    for other in adjacent[k] - chosen.keys():
                        seam = faces[k][i][other]
                        # 同一邻居须由同一份见证接全。按余量加权，优先保护紧邻。
                        overlap = max((len(seam & f[k]) for f in faces[other]), default=0)
                        value += (overlap + len(seam) * (overlap == len(seam))) / (1 + slack[other])
                    return value
                witness = pool[k][max(eligible, key=compatibility)] if len(eligible) > 1 else pool[k][eligible[0]]
            else:
                reply, witness = fetch(k, q, sections[k], 151 + len(tried))
                if witness and matches(p, k, q, witness):
                    remember(k, witness)
                else:
                    failed[k] += 1
                    blockers = [other for other in chosen if other in adjacent[k]] if table is None else []
                    detail = dict(方法=method, 叶=k, 顺序=order, 挡邻=blockers,
                                  钉格=sum("格" in row for row in q["过界带"]),
                                  状态=reply["状态"] if not witness else "格位见证不合",
                                  记录=reply.get("记录"))
                    if blockers:
                        retry = list(order)
                        retry.remove(k)
                        retry.insert(retry.index(blockers[0]), k)
                        if tuple(retry) not in tried:
                            pending.appendleft(retry)
                            detail["提序"] = retry
                    notes.append(detail)
                    return None
            chosen[k] = witness
        return validate(chosen, method)

    def walk():
        while pending and len(tried) < MAX_ORDERS and monotonic() < deadline:
            order = pending.popleft()
            signature = tuple(order)
            if signature in tried:
                continue
            tried.add(signature)
            result = attempt(order, "逐邻")
            if result:
                return result
        return None

    chosen = walk()
    if chosen:
        return chosen, notes
    visited_tables = set()
    for method in ("紧度双侧投票", "共边均排"):
        if monotonic() >= deadline:
            break
        table = shared_slots(p, pool, slack) if method == "紧度双侧投票" else proposals(None, p, {}, "均排")
        ident = key(table)
        if table and ident not in visited_tables:
            visited_tables.add(ident)
            chosen = attempt(sorted(tight, key=lambda k: -failed[k]), method, table)
            if chosen:
                return chosen, notes
    vertical = sorted(tight, key=lambda k: leaves[k]["框"][:2][::-1])
    horizontal = sorted(tight, key=lambda k: leaves[k]["框"][:2])
    pending.extend((sorted(tight, key=lambda k: -failed[k]), vertical, horizontal,
                    connected[::-1], tight[::-1], vertical[::-1]))
    chosen = walk()
    if chosen is None and monotonic() >= deadline:
        notes.append(dict(状态="没结论", 原因="对格到时"))
    return chosen, notes
