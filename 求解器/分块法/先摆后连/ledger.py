"""复算每句回话的覆盖宽度；逐轮账与抽样分母都写到仓库外。"""

import argparse
import csv
import hashlib
import json
import sys
from collections import Counter, defaultdict, deque
from functools import lru_cache
from pathlib import Path

sys.dont_write_bytecode = True
from geometry import Instance, rect_cells
from config import external_work, output, read


def geom_key(geometry):
    return tuple(sorted(map(tuple, geometry[0]))), tuple(
        sorted(map(tuple, geometry[1]))
    )


def parse_lines(path):
    return [json.loads(line) for line in path.read_text().splitlines()]


class Width:
    def __init__(self, inst):
        self.i = inst
        x, y, w, h = inst.p["框"]
        self.w = w
        self.bit = {
            (x + a, y + b): 1 << (b * w + a) for b in range(h) for a in range(w)
        }
        self.all = sum(self.bit.values())
        self.horizontal = self.all - self.mask((x + w - 1, y + b) for b in range(h))
        self.groups = self.pack(inst.groups)
        self.pole_order = []
        for dx, dy in [(1, 1), (-1, 1), (1, -1), (-1, -1)]:
            anchors = sorted(
                ((a, b) for a in range(x, x + w - 1) for b in range(y, y + h - 1)),
                key=lambda c: (dy * c[1], dx * c[0]),
            )
            self.pole_order.append(
                [self.mask(rect_cells((a, b, 2, 2))) for a, b in anchors]
            )

    def mask(self, cells):
        return sum(self.bit[tuple(c)] for c in cells)

    def pack(self, groups):
        return [
            (src, tag, n, self.mask(opts))
            for src, _, counts, opts in groups
            for tag, n in counts.items()
        ]

    @lru_cache(None)
    def ports(self, pose):
        return self.pack(self.i.ports(pose))

    @lru_cache(None)
    def view(self, geo):
        poses, poles = geo
        occupied = 0
        for p in poses:
            occupied |= self.mask(rect_cells(self.i.rect(p)))
        for a, b in poles:
            occupied |= self.mask(rect_cells((a, b, 2, 2)))
        free = self.all ^ occupied
        H = free & (free >> 1) & self.horizontal
        V = free & (free >> self.w)
        ports = self.groups + [g for p in poses for g in self.ports(p)]
        return free, H, V, ports

    @lru_cache(None)
    def extras(self, free):
        best = 0
        for order in self.pole_order:
            remaining, n = free, 0
            for mask in order:
                if remaining & mask == mask:
                    n += 1
                    remaining ^= mask
            best = max(best, n)
        return best

    @staticmethod
    def bounds(ports, allowed, region):
        low, high = Counter(), Counter()
        for src, tag, n, opts in ports:
            take = opts & allowed
            least = max(0, n - (take & ~region).bit_count())
            most = min(n, (take & region).bit_count())
            low[tag] += least if src else -most
            high[tag] += most if src else -least
        return low, high

    @staticmethod
    def signed(bounds, signs):
        low, high = bounds
        return sum(low[t] if sign > 0 else -high[t] for t, sign in signs.items())

    def adjacent_poses(self, geo):
        """Exactly one machine moves one square; poles and directions stay fixed."""
        poses, poles = geo
        occupied = self.all ^ self.view(geo)[0]
        neighbors = []
        for i, p in enumerate(poses):
            k, x, y, d = p
            rect = self.i.rect(p)
            others = occupied ^ self.mask(rect_cells(rect))
            for dx, dy in ((-1, 0), (1, 0), (0, -1), (0, 1)):
                a, b = x + dx, y + dy
                _, _, w, h = rect
                if (a, b) not in self.bit or (a + w - 1, b + h - 1) not in self.bit:
                    continue
                if self.mask(rect_cells((a, b, w, h))) & others:
                    continue
                if not any(
                    a - 6 <= px <= a + w + 4 and b - 6 <= py <= b + h + 4
                    for px, py in poles
                ):
                    continue
                new = tuple(sorted((*poses[:i], (k, a, b, d), *poses[i + 1 :])))
                neighbors.append((new, poles))
        return neighbors

    def predicate(self, c):
        if c.get("global"):
            return lambda geo: True
        if "front" in c:
            front = self.mask(c["front"])
            p = tuple(c["pose"]) if "pose" in c else None
            return (
                lambda geo: (p is None or p in geo[0])
                and (self.view(geo)[0] & front).bit_count() < c["need"]
            )
        if "cells" not in c:
            poses, poles = map(set, geom_key((c["poses"], c["poles"])))
            return lambda geo: poses.issubset(geo[0]) and poles.issubset(geo[1])
        region = self.mask(c["cells"])
        seam_h = region ^ (region >> 1)
        seam_v = region ^ (region >> self.w)
        blocked = self.mask(c.get("blocked", []))
        signs = {(k, q): s for k, q, s in c.get("signs", [])}

        def excludes(geo):
            free, H, V, ports = self.view(geo)
            if free & blocked:
                return False
            cap = (H & seam_h).bit_count() + (V & seam_v).bit_count()
            low, high = self.bounds(
                ports, (self.all ^ blocked) if signs else free, region
            )
            force = (
                self.signed((low, high), signs)
                if signs
                else sum(max(0, v, -high[t]) for t, v in low.items())
            )
            return force > cap

        return excludes

    def width_floor(self, c, geo):
        free, _, _, ports = self.view(geo)
        num = 1 << self.extras(free)
        if "cells" in c:
            region = self.mask(c["cells"])
            allowed = (self.all ^ self.mask(c["blocked"])) if "blocked" in c else free
            low, high = self.bounds(ports, allowed, region)
            signs = {(k, q): s for k, q, s in c.get("signs", [])}
            if not signs:
                signs = {
                    t: 1 if v > 0 else -1
                    for t, v in low.items()
                    if v > 0 or high[t] < 0
                }
        for p in geo[0]:
            if "poses" in c or tuple(c.get("pose", ())) == p:
                continue
            if "cells" in c:
                base = self.signed(self.bounds(self.ports(p), allowed, region), signs)
            alternatives = 0
            for d in range(4):
                alt = (*p[:3], d)
                if self.i.rect(alt) != self.i.rect(p):
                    continue
                if (
                    "cells" not in c
                    or self.signed(self.bounds(self.ports(alt), allowed, region), signs)
                    >= base
                ):
                    alternatives += 1
            num *= alternatives
        return num


def kind(c):
    if c.get("global"):
        return "全域证明"
    if "cells" in c:
        return "分隔"
    return c.get("kind", "机身与指定桩")


def audit(root):
    from loop import write_reply

    cases = defaultdict(list)
    seen = set()
    for f in sorted(root.rglob("result.json")):
        d = f.parent.resolve()
        if d in seen or not (d / "rounds.jsonl").is_file():
            continue
        seen.add(d)
        p = read(d / "problem.json")
        write_reply(d, p, read(f))
        key = json.dumps(p, ensure_ascii=False, sort_keys=True)
        cases[key].append((d, parse_lines(d / "rounds.jsonl")))
    for key, runs in cases.items():
        width = Width(Instance(json.loads(key)))
        bank = defaultdict(set)
        accepted = set()
        for d, rows in runs:
            for row in rows:
                if "geometry" in row:
                    g = geom_key(row["geometry"])
                    if row.get("second") == "INFEASIBLE":
                        bank[g].add(d)
                    if row.get("second") in ("FEASIBLE", "OPTIMAL") and not row.get(
                        "seal_timeout"
                    ):
                        accepted.add(g)
        order = sorted(bank, key=lambda g: hashlib.sha256(repr(g).encode()).digest())
        for d, rows in runs:
            others = [g for g in order if bank[g] - {d}][:64]
            summary = Counter()
            with (d / "逐轮.tsv").open("w") as f, (d / "回话宽度.jsonl").open(
                "w"
            ) as cf:
                writer = csv.writer(f, delimiter="\t")
                writer.writerow(
                    [
                        "轮",
                        "第一步",
                        "第一步秒",
                        "第二步",
                        "第二步秒",
                        "回话秒",
                        "验收秒",
                        "各句类别与几何宽度下界、异次抽样命中/分母",
                        "累计秒",
                    ]
                )
                previous = deque(maxlen=64)
                for row in rows:
                    parts = []
                    poles_irrelevant = False
                    neighbors = (
                        width.adjacent_poses(geom_key(row["geometry"]))
                        if row.get("feedback")
                        else []
                    )
                    cut_neighbors = set()
                    for j, c in enumerate(row.get("feedback", []), 1):
                        g = geom_key(row["geometry"])
                        predicate = width.predicate(c)
                        if not predicate(g) or any(predicate(a) for a in accepted):
                            raise ValueError(
                                f"{d.name} 第{row['round']}轮第{j}句复核失败"
                            )
                        still_blocked = predicate((g[0], ()))
                        poles_irrelevant |= still_blocked
                        floor = width.width_floor(c, g)
                        peer = [a for a in others if a != g]
                        hits = sum(predicate(a) for a in peer)
                        past = [a for a in previous if a != g]
                        past_hits = sum(predicate(a) for a in past)
                        local = {i for i, v in enumerate(neighbors) if predicate(v)}
                        cut_neighbors.update(local)
                        k = kind(c)
                        summary.update(
                            {
                                k: 1,
                                "句数": 1,
                                "宽度下界和": floor,
                                "命中": hits,
                                "分母": len(peer),
                                "此前命中": past_hits,
                                "此前分母": len(past),
                                "一格逐句命中": len(local),
                                "一格逐句分母": len(neighbors),
                            }
                        )
                        detail = dict(
                            round=row["round"],
                            index=j,
                            kind=k,
                            lower=floor,
                            no_poles=still_blocked,
                            hit=hits,
                            sample=len(peer),
                            shift_hit=len(local),
                            shift_sample=len(neighbors),
                            past_hit=past_hits,
                            past_sample=len(past),
                        )
                        print(json.dumps(detail, ensure_ascii=False), file=cf)
                        parts.append(
                            f"{k} ≥{floor} 异次{hits}/{len(peer)} 旧位{past_hits}/{len(past)} 一格{len(local)}/{len(neighbors)}"
                        )
                    if "geometry" in row:
                        g = geom_key(row["geometry"])
                        if g not in previous:
                            previous.append(g)
                    if parts:
                        summary["一格邻位总数"] += len(neighbors)
                        summary["一格避开当轮全部"] += len(neighbors) - len(
                            cut_neighbors
                        )
                        summary["反馈轮数"] += 1
                        summary["去光桩仍证失败轮数"] += int(poles_irrelevant)
                    writer.writerow(
                        [
                            row["round"],
                            row["first"],
                            row["first_s"],
                            row.get("second", "—"),
                            row.get("second_s", "—"),
                            row.get("feedback_s", "—"),
                            row.get("seal_s", "—"),
                            "；".join(parts),
                            row["elapsed"],
                        ]
                    )
            output(d / "宽度汇总.json", dict(summary))
        width.view.cache_clear()
        width.ports.cache_clear()
        width.extras.cache_clear()


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument(
        "root", type=Path, nargs="?", default=Path.home() / "zmd-work/runs/先摆后连"
    )
    audit(external_work(ap.parse_args().root))
