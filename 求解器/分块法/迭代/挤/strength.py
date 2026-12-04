"""冗余的逐货整数流和切片下界。保留原精确模型的所有约束和目标。"""

from collections import Counter, defaultdict
from leaf import step
from contracts import SPECS
from model import loads


def strengthen(b):
    m = b.m
    labels = sorted(b.tags)
    # Register per-pose load at each port. A pose that is absent contributes zero
    # to every balance. The original model still controls the physical contacts.
    terminal = defaultdict(list)
    ends = []
    for z, u, src, dst in b.places:
        if "spec" in u:
            wants = [loads(SPECS[u["spec"]][s]) for s in ("出货", "进货")]
        elif u["kind"] == "仓库取货口":
            wants = [[(u["item"], 20)], []]
        else:
            raise ValueError("补强只用于满载制造和取货口")
        for ports, demands, out in zip((src, dst), wants, (True, False)):
            if not out:
                ports = [((step(c, d), (d + 2) % 4), arc) for (c, d), arc in ports]
            per_port = defaultdict(list)
            for label, n in Counter(demands).items():
                acc = []
                for (pt, d), arc in ports:
                    use = m.new_bool_var("")
                    m.add(use <= arc)
                    acc.append(use)
                    per_port[pt, d].append(use)
                    terminal[pt, d, out, label].append(use)
                m.add(sum(acc) == n * z)
                ends.append((out, label, z, n, [c for (c, d), arc in ports]))
            for (c, d), arc in ports:
                uses = per_port[c, d]
                m.add(sum(uses) <= z)
                m.add(sum(uses) >= z + arc - 1)
    # Each transport layer has a matching labeled input and output. Splitting
    # the arcs by label makes conservation visible even in the LP relaxation.
    ti, to = {}, {}
    faces = defaultdict(list)
    for ids, c, d, io, tag, pin in b.pins:
        label = b.p["过界带"][ids[0]]["货"], b.p["过界带"][ids[0]]["速"]
        faces[c, d, io, label].append(pin)
        ends.append((io == "进", label, pin, 1, [step(c, d)]))
    for c in b.grid:
        for label in labels:
            for d in range(4):
                for table in (ti, to):
                    table[c, d, label] = m.new_bool_var("")
            m.add(
                sum(ti[c, d, label] for d in range(4))
                == sum(to[c, d, label] for d in range(4))
            )
            for d in range(4):
                m.add(ti[c, d, label] == to[c, (d + 2) % 4, label]).only_enforce_if(
                    b.bridge[c]
                )
        for table in (ti, to):
            m.add(
                sum(table[c, d, l] for d in range(4) for l in labels)
                == b.track[c] + b.bridge[c]
            )
        for d in range(4):
            # A belt or occupied bridge channel uses its face in one polarity.
            m.add(
                sum(table[c, d, l] for table in (ti, to) for l in labels) <= b.track[c]
            )
    for c in b.grid:
        for d in range(4):
            n = step(c, d)
            outs = []
            for l in labels:
                left = to[c, d, l] + sum(terminal[c, d, True, l])
                if n in b.track:
                    right = ti[n, (d + 2) % 4, l] + sum(
                        terminal[n, (d + 2) % 4, False, l]
                    )
                else:
                    right = sum(faces[c, d, "出", l])
                    m.add(ti[c, d, l] == sum(faces[c, d, "进", l]))
                m.add(left == right)
                outs.append(left)
            m.add(sum(outs) == b.arc[c, d])
    for axis in (0, 1):
        low = b.p["框"][axis]
        high = low + b.p["框"][axis + 2]
        for t in range(low, high):
            need = []
            for l in labels:
                for forward in (False, True):
                    net = 0
                    for out, label, z, n, pts in ends:
                        if label != l or not pts:
                            continue
                        # If n distinct ports are selected, at most the count
                        # of available ports in that range can lie on one side.
                        if out == forward:
                            coeff = max(0, n - sum(c[axis] >= t for c in pts))
                        else:
                            coeff = -min(n, sum(c[axis] <= t for c in pts))
                        if coeff:
                            net += coeff * z
                    pos = m.new_int_var(0, len(b.grid), "")
                    m.add(pos >= net)
                    need.append(pos)
            m.add(sum(need) <= sum(b.track[c] for c in b.grid if c[axis] == t))
