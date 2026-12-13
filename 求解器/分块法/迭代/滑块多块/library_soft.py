"""可执行守卫与持久化。SQLite 事务一次公布证据和来源。"""

from collections import Counter, defaultdict
from functools import lru_cache
import json
import sqlite3
from common_u import cp, SIDES, SHAPE, labels, digest, walls
from contracts import shape_counts
from screens_soft import fixture, empty, half, roles, loads, ROLE, CLASSES


def variants(rule):
    yield rule
    if rule["level"] in (1, 2, 3, 4) and empty(rule["fixture"]):
        flip = dict(rule, w=rule["h"], h=rule["w"])
        if "loads" in rule:
            lo = rule["loads"]
            flip["loads"] = [lo[2 * d + j] for d in (3, 2, 1, 0) for j in (0, 1)]
        if "face" in rule:
            diagonal = dict(zip("上右下左", "左下右上"))
            flip["face"] = sorted([diagonal[side], *rest] for side, *rest in rule["face"])
        if flip != rule:
            yield flip


def face(q):
    return [list(k) + [v] for k, v in sorted(labels(q).items())]


def profile(q):
    return dict(
        w=q["框"][2],
        h=q["框"][3],
        fixture=fixture(q),
        shapes=shape_counts(q),
        roles=roles(q),
        double=half(q),
        loads=loads(q),
        specs=q["规格"],
        face=face(q),
    )


def matches(r, p):
    if p["fixture"] != r["fixture"]:
        return False
    if any(r[k] is not None and p[k] > r[k] for k in ("w", "h")):
        return False
    lv = r["level"]
    if lv == 1:
        return all(a >= b for a, b in zip(p["shapes"], r["shapes"]))
    if lv == 2:
        return (r["double"] or not p["double"]) and all(
            a >= b for k in ("roles", "loads") for a, b in zip(p[k], r[k])
        )
    if lv == 3:
        return all(p["specs"].get(k, 0) >= n for k, n in r["specs"].items())
    return p["specs"] == r["specs"] and p["face"] == r["face"]


def covers(rule, q):
    p = profile(q)
    return any(matches(r, p) for r in variants(rule))


def literal(a, expr, op, n):
    if isinstance(expr, int):
        return int({"eq": expr == n, "ge": expr >= n, "le": expr <= n}[op])
    flat = cp.FlatIntExpr(expr)
    key = (tuple(z.index for z in flat.vars), tuple(flat.coeffs), flat.offset, op, n)
    if key not in a.literals:
        flag = a.flag()
        yes, no = {
            "eq": (expr == n, expr != n),
            "ge": (expr >= n, expr < n),
            "le": (expr <= n, expr > n),
        }[op]
        a.m.add(yes).only_enforce_if(flag)
        a.m.add(no).only_enforce_if(~flag)
        a.literals[key] = flag
    return a.literals[key]


def local_terms(a, i, f):
    x, y, _, _ = a.g.bounds[i]
    yield a.has_core[i], "eq", int(bool(f["core"]))
    yield a.has_reserve[i], "eq", int(bool(f["reserve"]))
    for key, label in (("core", "核心"), ("reserve", "空地")):
        if not f[key]:
            continue
        obj = a.p.get(label)
        if not obj or (
            key == "core"
            and {k: v for k, v in obj.items() if k != "位置"}
            != {k: v for k, v in f[key].items() if k != "位置"}
        ):
            yield 0, "eq", 1
            return
        pos = obj["位置"] if key == "core" else obj
        local = f[key]["位置"] if key == "core" else f[key]
        yield pos[0] - a.ox - x, "eq", local[0]
        yield pos[1] - a.oy - y, "eq", local[1]
    yield sum(a.wallcounts[i]), "eq", len(f["walls"])
    if f["walls"]:
        # Full ordered mineral pattern and start offset; wall starts in a child are consecutive.
        source = list(walls(a.p))
        for s, t, ore, depth in f["walls"]:
            if s == "下":
                yield a.height[i], "eq", depth + 1
            candidates = []
            for (side, start, item), owner in zip(source, a.wallcounts[i], strict=True):
                if side != s or item != ore:
                    continue
                shift = y if side == "左" else x
                align = literal(a, start - shift, "eq", t)
                if isinstance(align, int):
                    if align:
                        candidates.append(owner)
                else:
                    both = a.flag()
                    a.m.add_min_equality(both, [owner, align])
                    candidates.append(both)
            yield sum(candidates), "eq", 1


def minimum_shapes(r):
    if "shapes" in r:
        return r["shapes"]
    totals = [0, 0, 0]
    if "roles" in r:
        for (t, _, _), n in zip(CLASSES, r["roles"]):
            totals[t] += n
    else:
        for k, n in r["specs"].items():
            totals[SHAPE[k]] += n
    return totals


def implies(broad, r):
    if broad["fixture"] != r["fixture"] or any(
        broad[k] is not None and (r[k] or 70) > broad[k] for k in ("w", "h")
    ):
        return False
    if broad["level"] == 1:
        return all(x <= y for x, y in zip(broad["shapes"], minimum_shapes(r)))
    if broad["level"] == 2 and r["level"] == 2:
        return (broad["double"] or not r["double"]) and all(
            x <= y for k in ("roles", "loads") for x, y in zip(broad[k], r[k])
        )
    if broad["level"] == 2 and r["level"] >= 3:
        # For L3 the face is free. For L4 it fixes the complete cargo multiset.
        if not broad["double"] and (
            r["level"] == 3 or any("半圈种植" in k for k in r["specs"])
        ):
            return False
        have = Counter()
        for k, n in r["specs"].items():
            have[ROLE[k]] += n
        edges = Counter()
        for side, io, _, _, n in r.get("face", []):
            edges[side, io] += n
        return all(have[t] >= n for t, n in zip(CLASSES, broad["roles"])) and all(
            edges[s, d] >= n
            for (s, d), n in zip(
                ((s, d) for s in SIDES for d in ("进", "出")), broad["loads"]
            )
        )
    return False


def slim(rules, parent):
    from pretable import blocked

    pool = []
    guard_shapes = parent["shapes"]
    for rule in rules:
        counts = minimum_shapes(rule)
        if any(x > y for x, y in zip(counts, guard_shapes)) or blocked(
            counts, rule["w"] or 70, rule["h"] or 70
        ):
            continue
        if "roles" in rule and any(
            x > y for x, y in zip(rule["roles"], parent["roles"])
        ):
            continue
        if any(n > parent["specs"].get(k, 0) for k, n in rule.get("specs", {}).items()):
            continue
        if any(
            rule["fixture"][f] and not parent["fixture"][f]
            for f in ("core", "walls", "reserve")
        ):
            continue
        for r in variants(rule):
            if any(implies(g, r) or g == r for g in pool):
                continue
            pool = [g for g in pool if not implies(r, g)]
            pool.append(r)
    return pool


def install(a, rules):
    parent = profile(a.p)
    for r in slim(rules, parent):
        for i in a.rows:
            guards = list(local_terms(a, i, r["fixture"]))
            for name, expr in (("w", a.width[i]), ("h", a.height[i])):
                if r[name] is not None:
                    guards.append((expr, "le", r[name]))
            lv = r["level"]
            row = a.counts[i]
            if lv == 1:
                guards.extend(
                    (v, "ge", n) for v, n in zip(a.shape[i], r["shapes"]) if n
                )
            elif lv == 2:
                if not r["double"]:
                    guards.append(
                        (sum(v for k, v in row.items() if "半圈种植" in k), "eq", 0)
                    )
                guards.extend(
                    (sum(v for k, v in row.items() if ROLE[k] == t), "ge", n)
                    for t, n in zip(CLASSES, r["roles"])
                    if n
                )
                guards.extend(
                    (
                        sum(
                            sum(vs)
                            for (_, side, io), vs in a.ports[i].items()
                            if (side, io) == (j // 2, ("进", "出")[j % 2])
                        ),
                        "ge",
                        n,
                    )
                    for j, n in enumerate(r["loads"])
                    if n
                )
            else:
                guards.extend(
                    (row.get(k, 0), "ge" if lv == 3 else "eq", n)
                    for k, n in r["specs"].items()
                )
                if lv == 4:
                    guards.append((sum(row.values()), "eq", sum(r["specs"].values())))
                    guards.extend(
                        (
                            sum(a.ports[i].get(((it, rate), SIDES.index(s), io), ())),
                            "eq",
                            n,
                        )
                        for s, io, it, rate, n in r["face"]
                    )
                    guards.append(
                        (
                            sum(sum(vs) for vs in a.ports[i].values()),
                            "eq",
                            sum(p[-1] for p in r["face"]),
                        )
                    )
            flags = []
            for expr, op, n in guards:
                f = literal(a, expr, op, n)
                if isinstance(f, int):
                    if not f:
                        break
                else:
                    flags.append(~f)
            else:
                a.m.add_bool_or(flags)


class CutPool:
    """Append-only index of original guards and all their static variants."""
    def __init__(self, entries=()):
        self.rules = {}
        self.single_axis = {}
        self.by_fixture = defaultdict(list)
        for key, rule in entries:
            self.add(key, rule)

    def add(self, key, rule):
        if key in self.rules:
            return
        self.rules[key] = rule
        if rule["level"] <= 2 and (rule["w"] is None or rule["h"] is None):
            self.single_axis[key] = rule
        for v in variants(rule):
            self.by_fixture[digest(v["fixture"])].append((key, v))

    def violations(self, blocks):
        hits = []
        for i, q in enumerate(blocks):
            p = profile(q)
            bucket = self.by_fixture.get(digest(p["fixture"]), ())
            found = dict.fromkeys(key for key, v in bucket if matches(v, p))
            hits.extend((i, key) for key in found)
        return hits

    def preload(self, parent, active):
        p = profile(parent)
        available = Counter((s, ore) for s, _, ore, _ in p["fixture"]["walls"])
        result = {}
        for key, r in self.single_axis.items():
            f = r["fixture"]
            if (f["core"] and not p["fixture"]["core"]) or (f["reserve"] and not p["fixture"]["reserve"]):
                continue
            if f["walls"] and Counter((s, ore) for s, _, ore, _ in f["walls"]) - available:
                continue
            if any(x > y for x, y in zip(minimum_shapes(r), p["shapes"])):
                continue
            if any(x > y for x, y in zip(r.get("roles", ()), p["roles"])):
                continue
            result[key] = r
        result.update((key, self.rules[key]) for key in sorted(active))
        return result


class Library:
    def __init__(self, folder):
        self.db = sqlite3.connect(folder / "永久割.sqlite", timeout=30)
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS cuts (id TEXT UNIQUE, rule TEXT, evidence TEXT, source TEXT)"
        )
        self.pool = CutPool(self.entries())
        self.truth = [
            profile(q)
            for q in json.loads((folder.parent / "门槛正例.json").read_text())
        ]

    def entries(self):
        return [
            (i, json.loads(r))
            for i, r in self.db.execute("SELECT id,rule FROM cuts ORDER BY rowid")
        ]

    def publish(self, rule, evidence, source):
        assert_proof(rule, evidence)
        source = dict(source, engine="CP-SAT")
        if any(matches(r, p) for r in variants(rule) for p in self.truth):
            raise ValueError("拟发布的宽割命中旧实物合同")
        with self.db:
            added = bool(
                self.db.execute(
                    "INSERT OR IGNORE INTO cuts VALUES(?,?,?,?)",
                    (
                        digest(rule),
                        *(
                            json.dumps(v, ensure_ascii=False)
                            for v in (rule, evidence, source)
                        ),
                    ),
                ).rowcount
            )
        if added:
            self.pool.add(digest(rule), rule)
        return added


def assert_proof(rule, evidence):
    level = rule["level"]
    if level <= 2:
        size = [rule["w"] or 70, rule["h"] or 70]
        ok = any(e.get("size") == size and e["status"] == "INFEASIBLE" and
                 (level == 1 or e["loads"] == rule["loads"]) for e in evidence)
    else:
        modes = {e.get("mode"): e["status"] for e in evidence}
        ok = modes.get(f"L{level}") == "INFEASIBLE" and (
            modes.get("free") == "INFEASIBLE" or
            all(modes.get(m) == "INFEASIBLE" for m in ("self", "outside")))
    if not ok:
        raise ValueError("永久守卫缺严格 CP-SAT 证据")
