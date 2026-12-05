"""直接删去叶内一条未碰机身的行列。路径仍连续才重造实物，再让剩下的叶跟着实口解。"""

from itertools import product
from time import monotonic
from grouping import SIZES, output
from common import SIDES, step, edge, InvalidCandidate, FixtureFailure
from leaf import lean, translate, record, normalized
from fit import good_segments, contracts_for, satisfies, seal
from plans import segments
from certify import certify
from assemble import Rejected


def body(u, seed):
    name = u["名"]
    row = u["种类"]
    kind = row[1] if row[0] == "制造" else row[0]
    facing = row[2] if row[0] == "制造" else (row[1] if len(row) > 1 else "上")
    record = dict(
        kind=kind,
        name=name.split("/", 1)[-1],
        x=u["位置"][0],
        y=u["位置"][1],
        d=SIDES.index(facing),
        active=True,
    )
    if row[0] == "制造":
        record["spec"] = name.rsplit("/", 1)[-1].split("@")[0].split(".")[0]
    if kind == "仓库取货口":
        record["item"] = seed[name]
    return record


def variants(old, q, s, axis, root, d, k, deadline):
    from fixture_retry import mixed_fixture

    frame = q["框"]
    oldframe = old["框"]
    delta = [b - a for a, b in zip(oldframe[:2], frame[:2])]
    doc = s["施工清单"]
    directed = {r[1]: r[-1] for r in doc["开局"] if r[0] == "指向"}
    unit = {u["名"]: body(u, directed) for u in doc["施工"] if "名" in u}
    occupied = set()
    for b in unit.values():
        w, h = SIZES[b["kind"]]
        w, h = (h, w) if b["d"] % 2 else (w, h)
        occupied.update(range(b[("x", "y")[axis]], b[("x", "y")[axis]] + (w, h)[axis]))
    pins = {r["名"]: r for r in s["实际格位"]}
    q = normalized(q)
    unused = list(range(len(q["过界带"])))
    pinid = {}
    for name, r in pins.items():
        i = next(
            i for i in unused if all(r.get(f) == v for f, v in q["过界带"][i].items())
        )
        pinid[name] = i
        unused.remove(i)
    for t in range(oldframe[axis], oldframe[axis] + oldframe[axis + 2]):
        if monotonic() >= deadline:
            return
        if t in occupied or any(
            r["位置"][axis] == t and SIDES.index(r["边"]) % 2 == axis
            for r in pins.values()
        ):
            continue

        def point(pt):
            out = [a + b for a, b in zip(pt, delta)]
            out[axis] -= pt[axis] > t
            return tuple(out)

        bodies = []
        ids = {}
        for name, b in unit.items():
            x, y = point((b["x"], b["y"]))
            ids[name] = len(bodies)
            bodies.append(dict(b, x=x, y=y))
        for name, r in pins.items():
            ids[name] = len(bodies)
            bodies.append(
                dict(
                    kind="边口",
                    name=f"界{pinid[name]}",
                    pin=pinid[name],
                    virtual=True,
                    active=True,
                    d=SIDES.index(r["边"]),
                    x=0,
                    y=0,
                )
            )
        direct = set()
        nets = []
        for r in s["线路"]:
            a, b = r["从"], r["到"]
            path = [point(pt) for pt in r["路径"] if pt[axis] != t]
            if len(path) < 2 or any(
                abs(u - v) + abs(y - z) != 1 for (u, y), (v, z) in zip(path, path[1:])
            ):
                break
            if len(path) == 2:
                if a not in unit or "spec" not in unit[a] or b not in pins:
                    break
                direct.add(pinid[b])
            valid = True
            for n, outer, inner in ((a, path[0], path[1]), (b, path[-1], path[-2])):
                if n not in pins:
                    continue
                side = pins[n]["边"]
                dim = int(side in "左右")
                pos = inner[dim] - frame[dim]
                if (
                    not 0 <= pos < frame[dim + 2]
                    or inner != edge(frame, side, pos)
                    or outer != step(inner, SIDES.index(side))
                ):
                    valid = False
                    break
                bodies[ids[n]].update(x=outer[0], y=outer[1])
            if not valid:
                break
            nets.append((ids[a], ids[b], r["货"], r["速"], path))
        else:
            dest = d / "删线" / k / str(t)
            output(dest / "题目.json", q)
            ref = str(dest.relative_to(root))
            try:
                sol = certify(
                    q,
                    False,
                    bodies,
                    nets,
                    dest,
                    12,
                    17,
                    make_fixture=lambda p, ps, seed: mixed_fixture(p, ps, direct),
                    allow_fixture_corners=True,
                )
            except (
                InvalidCandidate,
                FixtureFailure,
                ValueError,
                AssertionError,
            ) as exc:
                output(dest / "结果.json", dict(状态="没结论", 原因=repr(exc)))
                record(
                    d / "叶调用.jsonl",
                    dict(叶=k, 阶段="实物删线", 复用=False, 结果="没结论", 记录=ref),
                )
                continue
            sol = lean(sol)
            output(dest / "见证.json", sol)
            output(dest / "结果.json", dict(状态="摆出", 原框=oldframe, 删除绝对格=t))
            record(
                d / "叶调用.jsonl",
                dict(叶=k, 阶段="实物删线", 复用=False, 结果="摆出", 记录=ref),
            )
            yield sol


def repair(ex, old, p, ss, d, seconds, end, fit):
    pool = {}
    others = []
    for k, q in p["叶"].items():
        f = old["叶"][k]["框"]
        g = q["框"]
        if f[2:] == g[2:]:
            opts = [translate(ss[k], f, g)]
        else:
            ax = 0 if f[2] != g[2] else 1
            opts = list(variants(old["叶"][k], q, ss[k], ax, ex.root, d, k, end))
        opts = [s for s in opts if good_segments(p, k, s)]
        if opts:
            pool[k] = opts
        else:
            others.append(k)
    if not pool:
        return None, dict(结果="删线未得可复用叶"), fit
    keys = sorted(pool, key=lambda k: len(pool[k]))
    attempts = []
    seen = set()
    for combo in product(*(pool[k] for k in keys)):
        if monotonic() >= end or len(attempts) >= 8:
            break
        chosen = {}
        for k, s in zip(keys, combo):
            if not satisfies(contracts_for(p, k, chosen), s):
                break
            chosen[k] = s
        else:
            for k in others:
                if monotonic() >= end:
                    break
                q = contracts_for(p, k, chosen)
                from leaf import key

                token = key(q)
                if token in seen:
                    break
                r, s = fit.ask(
                    p, k, q, "跟删线实口", seconds=seconds, segments=segments(p, k)
                )
                if not s:
                    seen.add(token)
                    attempts.append(dict(叶=k, 状态=r["状态"], 记录=r["记录"]))
                    break
                chosen[k] = s
            else:
                try:
                    seal(d, p, chosen)
                except (
                    ValueError,
                    AssertionError,
                    RuntimeError,
                    FixtureFailure,
                    Rejected,
                    InvalidCandidate,
                ) as exc:
                    attempts.append(dict(状态="拼验未过", 原因=repr(exc)))
                    continue
                return chosen, dict(结果="零步通过", 对格=attempts), fit
    return None, dict(结果="删线后未拼成", 对格=attempts, 有实物叶=list(pool)), fit
