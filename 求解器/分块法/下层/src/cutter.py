"""Cut a measured construction list without passing the old layout to the solver."""

import argparse, subprocess, json
from collections import Counter, defaultdict
from fractions import Fraction as F
from common import *
from problem import validate


def exactly_one(values, why):
    values = list(values)
    if len(values) != 1:
        raise ValueError(why)
    return values[0]


class Factory:
    def __init__(self, path, annotation=None):
        drawing = subprocess.run([SIM, path], capture_output=True, check=True)
        drawing = json.loads(drawing.stdout)
        if drawing["版本"] != 1:
            raise ValueError("正式图面版本不符")
        self.units = drawing["摆件"]
        self.named = {u["名"]: u for u in self.units if u["名"]}
        connected = {
            (tuple(pt["格"]), pt["边"], pt["出"])
            for u in self.units
            for pt in u["端口"]
            if pt["接通"]
        }
        self.routes = []
        self.outputs = defaultdict(list)
        self.inputs = defaultdict(list)
        self.labels = {}

        def record(a, b, item, path):
            path = list(map(tuple, path))
            for name, pt, peer, polarity in (
                (a, path[0], path[1], True),
                (b, path[-1], path[-2], False),
            ):
                side = SIDES[direction(pt, peer)]
                if not any(
                    tuple(v["格"]) == pt and v["出"] == polarity and v["边"] == side and v["接通"]
                    for v in self.named[name]["端口"]
                ):
                    raise ValueError(f"逐线端点不属于 {name} 的已接通端口 {pt}")
            for src, dst in zip(path, path[1:]):
                d = direction(src, dst)
                if (src, SIDES[d], True) not in connected or (
                    dst,
                    SIDES[(d + 2) % 4],
                    False,
                ) not in connected:
                    raise ValueError(f"逐线证据与正式清单不符 {src} → {dst}")
            ix = len(self.routes)
            self.outputs[a].append(ix)
            self.inputs[b].append(ix)
            self.routes.append((a, b, item, path))

        base = path.parent
        if annotation is not None or (base / "逐带负荷.json").is_file():
            ref = read(annotation or base / "逐带负荷.json")
            self.labels = ref.get("机名到规格", {})
            self.bounds = []
            for r in ref["线路"]:
                record(r["从"], r["到"], r["货"], r["路径"])
                q = r["速"]
                if type(q) != int or not 0 < q <= 20:
                    raise ValueError("线表带速超界")
                self.bounds.append((q, q))
        elif (base / "逐线.json").is_file():
            # This evidence format has full-rate intermediate lanes. Verify that
            # machine inventories match full-load specs before accepting a cut.
            src = read(base / "逐线.json")
            for item, rows in src.items():
                for r in rows:
                    record(r["从"], r["到"], item, [r["起机格"], *r["路径"], r["终机格"]])
            self.bounds = [
                (4, 4) if item in PRODUCTS else (20, 20) for a, b, item, path in self.routes
            ]
        elif (base / "流路核账.json").is_file():
            for r in read(base / "流路核账.json")["网络"]:
                a, b, item = r["源"], r["终"], r["货"]
                wire = list(map(tuple, r["带格"]))

                def mouth(name, p, out):
                    return exactly_one(
                        (
                            tuple(v["格"])
                            for v in self.named[name]["端口"]
                            if v["接通"]
                            and v["出"] == out
                            and step(tuple(v["格"]), SIDES.index(v["边"])) == p
                        ),
                        name + " 的逐线端点有歧义",
                    )

                record(a, b, item, [mouth(a, wire[0], True), *wire, mouth(b, wire[-1], False)])
            self.bounds = self.measured_rates(read(base / "逐机开工.json"))
        else:
            raise ValueError("清单没有逐带速率，请用 --线表 指定逐带负荷 JSON")
        self.contacts = defaultdict(list)
        for j, (_, _, item, pts) in enumerate(self.routes):
            for a, b in zip(pts, pts[1:]):
                self.contacts[a, b, item].append(j)

    def measured_rates(self, v):
        if not v["周期"] or v["周期步"] <= 0:
            raise ValueError("缺少已成环的逐机读数")
        byid = {u["号"]: u["名"] for u in self.units}
        equations = []
        for r in v["开工"]:
            name = byid[r["号"]]
            item = r["物品"]
            q = F(r["批"] * 8 * 20, v["周期步"])
            ref = next(s for s in SPECS.values() if s["配方"] == item and s["负荷"] == 20)
            full = 4 if item in PRODUCTS else 20
            for io, indices in [("出货", self.outputs[name]), ("进货", self.inputs[name])]:
                for material, total, _ in ref[io]:
                    group = [j for j in indices if self.routes[j][2] == material]
                    equations.append((group, q * total / full))
        bounds = [(F(0), F(20)) for _ in self.routes]
        while True:
            changed = False
            for ids, n in equations:
                lower = sum(bounds[j][0] for j in ids)
                upper = sum(bounds[j][1] for j in ids)
                if not lower <= n <= upper:
                    raise ValueError("逐机读数和物理路径不守恒")
                for j in ids:
                    lo, hi = bounds[j]
                    v = (max(lo, n - upper + hi), min(hi, n - lower + lo))
                    if v != (lo, hi):
                        bounds[j] = v
                        changed = True
            if not changed:
                return bounds

    def rate(self, j):
        lo, hi = self.bounds[j]
        if lo != hi or F(lo).denominator != 1 or lo <= 0:
            raise ValueError(f"旧线 {self.routes[j][:3]} 速率不唯一或不能用 1/20 表示：{lo}..{hi}")
        return int(lo)

    def mouth_rates(self, name, out):
        ports = defaultdict(int)
        for j in (self.outputs if out else self.inputs)[name]:
            _, _, item, path = self.routes[j]
            a, b = path[:2] if out else path[-2:]
            ports[a, b, item] += self.rate(j)
        return Counter((item, q) for (_, _, item), q in ports.items())

    def spec(self, u):
        name = u["名"]
        ins, outs = self.mouth_rates(name, False), self.mouth_rates(name, True)
        candidates = []
        for k, r in SPECS.items():
            if r["机型"] != u["种类"]:
                continue

            def listed(io):
                return Counter((item, q) for item, _, qs in r[io] for q in qs)

            if listed("进货") != ins:
                continue
            if u["种类"] == "种植机":
                if outs == Counter({(r["配方"], 10): 2}):
                    half = True
                elif outs == listed("出货"):
                    # The measured two line layouts have no plant splitters.
                    half = any(
                        self.named.get(self.routes[j][1], {}).get("种类") == "分流器"
                        for j in self.outputs[name]
                    )
                else:
                    continue
                if name in self.labels:
                    if k != self.labels[name]:
                        continue
                elif half != ("半圈" in k):
                    continue
            elif outs != listed("出货"):
                continue
            candidates.append(k)
        if name in self.labels:
            candidates = [k for k in candidates if k == self.labels[name]]
        return exactly_one(candidates, f"{name} 的实测逐带负荷不对应唯一现行规格 {ins} {outs}")

    def cut(self, rect, reserve=None):
        frame = rect_cells(rect)
        if not frame or not all(0 <= a < 70 and 0 <= b < 70 for a, b in frame):
            raise ValueError("切框不在基地内")
        p = {"版本": 1, "框": rect, "规格": Counter(), "过界带": []}
        if reserve is not None:
            keep = rect_cells([*reserve, 6, 6])
            if not keep <= frame or any(rect_cells(u["矩形"]) & keep for u in self.units):
                raise ValueError("指定的 6×6 不是块内空地")
            p["空地"] = reserve

        def receipt(name):
            pairs = self.mouth_rates(name, False)
            return [{"货": i, "速": q, "数": n} for (i, q), n in pairs.items()]

        for u in self.units:
            kind = u["种类"]
            body = rect_cells(u["矩形"])
            if not body & frame:
                continue
            if not body <= frame:
                raise ValueError(f"切框截断 {kind} {u['矩形']}")
            name = u["名"]
            pos = u["矩形"][:2]
            if kind in {r["机型"] for r in SPECS.values()}:
                p["规格"][self.spec(u)] += 1
            elif kind == "仓库取货口":
                side = SIDES[(SIDES.index(u["朝向"]) + 2) % 4]
                item = exactly_one({self.routes[j][2] for j in self.outputs[name]}, "墙口矿种不详")
                p.setdefault("墙口", []).append(
                    {"边": side, "起": slot_at(rect, side, pos), "矿": item, "数": 1}
                )
            elif kind == "协议核心":
                feeds = Counter(
                    (SIDES[direction(path[0], path[1])], item)
                    for j in self.outputs[name]
                    for _, _, item, path in [self.routes[j]]
                )
                p["核心"] = {
                    "位置": pos,
                    "出矿轴": u["朝向"],
                    "出矿": [{"边": s, "矿": i, "数": n} for (s, i), n in feeds.items()],
                    "收货": receipt(name),
                }
            elif kind == "协议储存箱":
                p.setdefault("成品箱", []).append({"收货": receipt(name)})
        for (a, b, item), ids in self.contacts.items():
            inside = a in frame
            if inside == (b in frame):
                continue
            q = sum(self.rate(j) for j in ids)
            inner, outer = (a, b) if inside else (b, a)
            if q not in lane_rates(item):
                raise ValueError(f"跨界 {item} 带速 {q}/20 与现行规格不符")
            side = SIDES[direction(inner, outer)]
            p["过界带"].append(
                {
                    "边": side,
                    "格": slot_at(rect, side, inner),
                    "向": "出" if inside else "进",
                    "货": item,
                    "速": q,
                }
            )
        p["过界带"].sort(key=lambda r: (SIDES.index(r["边"]), r["格"], r["向"]))
        validate(p)
        return p


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("manifest", type=Path)
    ap.add_argument("rect", nargs=4, type=int)
    ap.add_argument("out", type=Path)
    ap.add_argument("--reserve", nargs=2, type=int)
    ap.add_argument("--线表", type=Path)
    a = ap.parse_args()
    if a.out.resolve() in {path.resolve() for path in (a.manifest, a.线表) if path}:
        ap.error("输出须与来源文件分开")
    p = Factory(a.manifest, a.线表).cut(a.rect, a.reserve)
    output(a.out, p)
    print(json.dumps({"规格": p["规格"], "过界数": len(p["过界带"])}, ensure_ascii=False))
