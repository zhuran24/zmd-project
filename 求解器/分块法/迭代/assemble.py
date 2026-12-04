"""拼接已封口验过的清单，逐个核对跨缝接点，再验父题自己的外口。"""

import subprocess
from collections import defaultdict

from contracts import SIDES, edge, slot_at, step, output, read
from common import SIM, direction, FixtureFailure, rect_cells
from fixture_retry import mixed_fixture
from seal import pole_fixture


class Rejected(Exception):
    """已经取得正式图面或模拟器拒绝原因。"""


def join(p, children, solutions, dest, factory=False, opening=None):
    doc = dict(版本=1, 施工=[], 开局=[])
    exposed = defaultdict(list)
    direct = set()
    for i, (q, sol) in enumerate(zip(children, solutions)):
        for field in ("施工", "开局"):
            doc[field].extend(sol["施工清单"][field])
        for r in sol["实际格位"]:
            c = tuple(r["位置"])
            n = step(c, SIDES.index(r["边"]))
            exposed[tuple(sorted((c, n)))].append((i, r))
    if opening:
        # Exact names end with the spec and its placement anchor, also after
        # several levels of assembly. Apply the original commissioning stock.
        changed = defaultdict(int)
        updated = []
        for action in doc["开局"]:
            if action[0] == "放货":
                spec = action[1].rsplit("/", 1)[-1].split("@", 1)[0]
                if spec in opening:
                    item, count = opening[spec]
                    assert action[2] == item
                    action = [*action[:3], count]
                    changed[spec] += 1
            updated.append(action)
        assert all(changed[k] == p["规格"][k] for k in opening)
        doc["开局"] = updated
    seams = []
    outside = []
    for pair, rows in exposed.items():
        if len(rows) == 2:
            (a, r), (b, s) = rows
            assert r["向"] != s["向"] and (r["货"], r["速"]) == (s["货"], s["速"])
            seams.append(
                dict(
                    子块=[a, b],
                    格=pair,
                    货=r["货"],
                    速=r["速"],
                    发送格=r["位置"] if r["向"] == "出" else s["位置"],
                )
            )
        else:
            assert len(rows) == 1
            i, r = rows[0]
            t = slot_at(p["框"], r["边"], r["位置"])
            assert tuple(r["位置"]) == edge(p["框"], r["边"], t)
            outside.append(dict(r, 格=t))
    pins = []
    tracks = {
        tuple(r["位置"]) for r in doc["施工"] if r["种类"][0] in ("桥接器", "传送带")
    }
    by_id = {}
    for j, r in sorted(enumerate(p["过界带"]), key=lambda pair: "格" not in pair[1]):
        k = next(
            k for k, s in enumerate(outside) if all(s[a] == v for a, v in r.items())
        )
        s = outside.pop(k)
        by_id[j] = dict(s, 线=j)
        if s["向"] == "出" and tuple(s["位置"]) not in tracks:
            direct.add(j)
    assert not outside
    pins = [by_id[i] for i in range(len(by_id))]
    try:
        caps, tails = mixed_fixture(p, pins, direct)
    except FixtureFailure:
        caps, tails = pole_fixture([], direct)(p, pins, 17)
    output(dest / "施工.json", doc)
    output(dest / "接缝.json", seams)
    f = dest / "封口.json"
    output(f, dict(doc, 施工=doc["施工"] + caps))
    with (dest / "零步.json").open("w") as o:
        s = subprocess.run(
            [SIM, f, "--走", "0"], stdout=o, stderr=subprocess.PIPE, timeout=120
        )
    if s.returncode:
        raise Rejected(dict(现象=s.stderr.decode(), 候选接缝=seams))
    data = read(dest / "零步.json")
    contacts = set()
    reserved = rect_cells([*p["空地"], 6, 6]) if "空地" in p else set()
    plot = rect_cells(p["框"])
    if len(data["摆件"]) != len(doc["施工"]) + len(caps):
        raise ValueError("正式图面摆件数量与清单不符")
    for index, row in enumerate(data["摆件"]):
        body = rect_cells(row["矩形"])
        if index < len(doc["施工"]):
            if row["有电"] is False or body - plot or body & reserved:
                raise Rejected(dict(现象="拼后缺电、越界或占预留地", 摆件=row["名"]))
        elif body & plot:
            raise FixtureFailure("拼后试箱侵入父框")
        for port in row["端口"]:
            if port["接通"]:
                contacts.add((tuple(port["格"]), port["边"], port["出"]))
    for r in pins:
        path = tails[r["线"]]
        for c, n in zip(path, path[1:]):
            d = direction(c, n)
            out = r["向"] == "出"
            if (c, SIDES[d], out) not in contacts or (
                n,
                SIDES[(d + 2) % 4],
                not out,
            ) not in contacts:
                raise FixtureFailure(f"父块外侧试箱未接通 {c} {n}")
    for rows in exposed.values():
        for i, r in rows:
            if (tuple(r["位置"]), r["边"], r["向"] == "出") not in contacts:
                raise Rejected(
                    dict(子块=[k for k, _ in rows], 现象="指定跨边接点未通", 口=r)
                )
    # Name unexpected contacts by both owners. Machine faces may expose unused
    # ports, but two non-transport pieces cannot form an active extra channel.
    owners = {}
    for i, (x, y, w, h) in enumerate(q["框"] for q in children):
        owners.update({(a, b): i for a in range(x, x + w) for b in range(y, y + h)})
    expected = {
        (tuple(s["发送格"]), tuple(c))
        for s in seams
        for c in s["格"]
        if list(c) != list(s["发送格"])
    }
    for c, side, out in contacts:
        n = step(c, SIDES.index(side))
        if (
            out
            and c in owners
            and n in owners
            and owners[c] != owners[n]
            and (c, n) not in expected
        ):
            raise Rejected(
                dict(
                    子块=[owners[c], owners[n]], 现象="接缝出现额外出货通道", 格=[c, n]
                )
            )
    if factory:
        from accept_factory import check_factory

        reports = check_factory(f, dest)
        if not all(reports.values()):
            raise Rejected(
                dict(现象="整厂验收未全部通过", 结果=reports, 候选接缝=seams)
            )
    return dict(施工清单=doc, 实际格位=pins)
