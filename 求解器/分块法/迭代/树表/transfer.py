"""放大有实物的叶，把四边各口沿原方向延长，再按新合同正式验收。"""

from collections import Counter
from uuid import uuid4
import subprocess
from frontier import signature
from common import SIDES, edge, step, InvalidCandidate, FixtureFailure
from leaf import cost, lean, normalized, output, read, record
from certify import certify
from fixture_retry import mixed_fixture


def lane(r):
    return r["边"], r["向"], r["货"], r["速"]


def try_extend(root, log, q, k, known, segments):
    q = normalized(q)
    x, y, w, h = q["框"]
    sig = signature(q)
    nearby = sorted(
        (w - u + h - v, u, v, r["记录"])
        for (s, u, v), r in known.items()
        if s[:3] == sig[:3] and u <= w and v <= h and r["状态"] == "摆出"
    )
    wanted = Counter((*lane(r), r["格"]) for r in q["过界带"] if "格" in r)
    attempted = 0
    for _, u, v, ref in nearby:
        folder = root / ref
        if not (folder / "候选.json").exists():
            continue
        actual = read(folder / "题目.json")
        pins = read(folder / "见证.json")["实际格位"]
        raw = None
        for left in ([0] if q.get("墙口") else range(w - u + 1)):
            for top in ([0] if q.get("墙口") else range(h - v + 1)):
                slots = {
                    r["线"]: r["格"] + (top if r["边"] in "左右" else left)
                    for r in pins
                }
                have = Counter((*lane(r), slots[r["线"]]) for r in pins)
                if wanted - have:
                    continue
                if any(
                    sum(
                        n
                        for (s, a, i, rate, t), n in have.items()
                        if (s, a, i) == (side, io, item) and lo <= t <= hi
                    )
                    != num
                    for side, io, item, lo, hi, num in segments
                ):
                    continue
                if raw is None:
                    raw = read(folder / "候选.json")
                dx = x + left - actual["框"][0]
                dy = y + top - actual["框"][1]
                bodies = [dict(b, x=b["x"] + dx, y=b["y"] + dy) for b in raw["bodies"]]
                oldpins = {r["线"]: r for r in pins}
                free = set(slots)
                remap = {}
                for i, r in sorted(
                    enumerate(q["过界带"]), key=lambda kv: "格" not in kv[1]
                ):
                    j = next(
                        j
                        for j in sorted(free)
                        if lane(oldpins[j]) == lane(r)
                        and r.get("格", slots[j]) == slots[j]
                    )
                    remap[j] = i
                    free.remove(j)
                extensions = {}
                for i, b in enumerate(bodies):
                    if not b.get("virtual"):
                        continue
                    old = b["pin"]
                    r = oldpins[old]
                    direction = SIDES.index(r["边"])
                    # Trace from the old exterior grid point to the new one.
                    # Native search encodes virtual geometry in its own state.
                    # The accepted physical port always names the contact cell.
                    at = step((r["位置"][0] + dx, r["位置"][1] + dy), direction)
                    dest = step(edge(q["框"], r["边"], slots[old]), direction)
                    extra = []
                    while at != dest:
                        at = step(at, direction)
                        extra.append(at)
                    extensions[i] = extra
                    b.update(x=at[0], y=at[1], pin=remap[old])
                nets = []
                for a, b, it, rate, path in raw["nets"]:
                    translated = [(px + dx, py + dy) for px, py in path]
                    nets.append(
                        (
                            a,
                            b,
                            it,
                            rate,
                            extensions.get(a, [])[::-1]
                            + translated
                            + extensions.get(b, []),
                        )
                    )
                direct = {
                    bodies[b]["pin"]
                    for a, b, it, rate, path in nets
                    if len(path) == 2 and bodies[b].get("virtual")
                }
                d = root / "实物扩框" / uuid4().hex[:12]
                output(d / "题目.json", q)
                output(
                    d / "平移延长.json",
                    dict(
                        母题=ref,
                        左加=left,
                        上加=top,
                        右加=w - u - left,
                        下加=h - v - top,
                    ),
                )
                try:
                    sol = certify(
                        q,
                        False,
                        bodies,
                        nets,
                        d,
                        10,
                        17,
                        make_fixture=lambda p, ps, seed: mixed_fixture(p, ps, direct),
                        allow_fixture_corners=True,
                    )
                except (
                    InvalidCandidate,
                    FixtureFailure,
                    ValueError,
                    subprocess.TimeoutExpired,
                ) as exc:
                    output(d / "结果.json", dict(状态="没结论", 原因=repr(exc)))
                    record(
                        log,
                        dict(
                            叶=k,
                            框=q["框"],
                            结果="没结论",
                            复用=False,
                            记录=str(d.relative_to(root)),
                            阶段="母图延长",
                        ),
                    )
                    attempted += 1
                    if attempted >= 6:
                        return None
                    continue
                sol = lean(sol)
                output(d / "候选.json", dict(bodies=bodies, nets=nets))
                output(d / "见证.json", sol)
                r = dict(
                    状态="摆出",
                    框=q["框"],
                    CP="延长后零步",
                    上界=cost(sol),
                    记录=str(d.relative_to(root)),
                )
                output(d / "结果.json", r)
                record(
                    log,
                    dict(
                        叶=k,
                        框=q["框"],
                        结果="摆出",
                        复用=False,
                        记录=r["记录"],
                        阶段="母图延长",
                    ),
                )
                return r, sol
    return None
