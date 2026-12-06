"""44 甲小框补试。在等额两行内分别二维合并，再按实际共边配路。"""

import argparse
from itertools import product
from time import monotonic
from runspace import batch_path

import driver
from driver import RUN, key, output, prepare, read, record
from join2d import join_candidate
from plans import segments
from repeat2d import _root_entries, find_rows
from shape_table import KEEP, ShapeTable, frames_for


WIDTHS = (32, 33, 34, 35)
RIGHT_HEIGHTS = (10, 11)
ROW_CHOICES = 3


def variants(group, members):
    plants = [k for k in members if any("砂叶" in name for name in group["规格"][k])]
    steel = [k for k in members if k not in plants]
    if len(plants) != 1 or len(steel) != 3:
        raise ValueError("每行须有一组植物和三组炼钢")
    for j, right_steel in enumerate(steel[:ROW_CHOICES]):
        left = [k for k in steel if k != right_steel]
        plant = plants[0]
        allowed = {
            left[0]: (9,),
            left[1]: (9,),
            plant: RIGHT_HEIGHTS,
            right_steel: tuple(18 - h for h in RIGHT_HEIGHTS),
        }
        paired = (right_steel, plant)
        for reverse in (False, True):
            a, b = paired[::-1] if reverse else paired
            yield (0, (1, *left), (1, a, b)), allowed, j, reverse


class RowShapeTable(ShapeTable):
    def __init__(self, group, allowed, tier):
        self.allowed = allowed
        super().__init__(group, tier=tier, keep=KEEP)

    def _leaf(self, leaf, width, height):
        if height not in self.allowed[leaf]:
            return ()
        return super()._leaf(leaf, width, height)


def stream(group, tier):
    rows = find_rows(group)
    if rows is None or rows.height != 18 or rows.net_mismatch or rows.spec_mismatch:
        raise ValueError("两行的规格、输入和输出未各自配平")
    for (top, a, index_a, reverse_a), (bottom, b, index_b, reverse_b) in product(
        variants(group, rows.top), variants(group, rows.bottom)
    ):
        table = RowShapeTable(group, a | b, tier)
        tree = (1, top, bottom)
        symmetric = index_a == index_b and reverse_a == reverse_b
        for w in WIDTHS:
            for entry in _root_entries(table, (top, bottom), w, rows.height, symmetric):
                yield tree, frames_for(tree, w, 2 * rows.height, entry)


def build_tight_pool(group, tier, _wide):
    catalog = {}
    for candidate in prepare(group, stream(group, tier)):
        p = candidate.plan
        leaves = p["叶"]
        physical = key(
            sorted(
                [
                    q["框"],
                    sorted(q["规格"].items()),
                    sorted(segments(p, k)),
                    sorted((r["边"], r["向"], r["货"], r["速"]) for r in q["过界带"]),
                ]
                for k, q in leaves.items()
            )
        )
        if physical in catalog:
            continue
        crossing = sum(
            n for a, b, _, n in p["线路"]
            if a in leaves and b in leaves
            and (leaves[a]["框"][1] < 18) != (leaves[b]["框"][1] < 18)
        )
        candidate.prior += 12 * crossing
        catalog[physical] = candidate
    return list(catalog.values())


def force_full_segments(q, sections):
    """只有段内货带数已等于可用格数，才把必定占据的各格提前写给搜图。"""
    ports = list(q["过界带"])
    fixed = {
        (row["边"], row["格"]): (row["向"], row["货"], row["速"])
        for row in ports
        if "格" in row
    }
    for side, io, item, lo, hi, needed in sections:
        lane = (io, item, 20)
        already = sum(fixed.get((side, slot)) == lane for slot in range(lo, hi + 1))
        available = [slot for slot in range(lo, hi + 1) if (side, slot) not in fixed]
        if needed == already or needed != already + len(available):
            continue
        unpinned = [
            j
            for j, row in enumerate(ports)
            if "格" not in row
            and (row["边"], row["向"], row["货"], row["速"]) == (side, *lane)
        ]
        if len(unpinned) < len(available):
            continue
        for slot, j in zip(available, unpinned):
            ports[j] = dict(ports[j], 格=slot)
            fixed[side, slot] = lane
    return dict(q, 过界带=ports)


def retry_round(batch, number, budget):
    """从本批已取得的放格见证续试同一几何，并将定格问答单列。"""
    case = batch / "44甲"
    source = case / f"轮-{number:05d}"
    initial = case / "首次.json"
    if initial.exists():
        raise ValueError("本批已经完成首拼")
    p = read(source / "提案.json")
    # A distinct folder keeps the antecedent and the subsequent calls auditable.
    stamp = 1 + max(
        (int(d.name.rsplit("-", 1)[1]) for d in case.glob("定段复试-*")),
        default=0,
    )
    d = case / f"定段复试-{stamp:02d}"
    d.mkdir()
    output(d / "提案.json", p)
    if (source / "选树.json").exists():
        output(d / "选树.json", read(source / "选树.json"))
    output(
        d / "来源.json",
        dict(原轮=number, 预算秒=budget, 自由单问秒=5, 对格单问秒=10),
    )

    table = driver.LeafTable(batch, case)
    free = {}
    deadline = monotonic() + budget
    for leaf, q in p["叶"].items():
        ident = driver.ident(q)
        row = table.known.get(ident)
        if not row or row["状态"] != "摆出":
            raise ValueError(f"源提案的 {leaf} 缺少真实放格实物")
        _, free[leaf] = table.ask(d, leaf, q, (), 17, 5, 0)

    def fetch(leaf, q, sections, seed):
        actual = force_full_segments(q, sections)
        if actual != q:
            record(
                d / "推定格.jsonl",
                dict(叶=leaf, 原查询合同=q, 实际查询合同=actual, 边段=sections),
            )
        return table.ask(d, leaf, actual, sections, seed + 740, 10, 0)

    chosen, notes = join_candidate(p, d, fetch, free, deadline)
    output(d / "对格.json", notes)
    output(d / "结论.json", dict(拼成=bool(chosen), 父框=p["父"]["框"]))
    if chosen:
        output(initial, dict(轮=number, 目录=d.name, 父框=p["父"]["框"], 对格续试=stamp))
    print(d.name, p["父"]["框"], bool(chosen), flush=True)


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--budget", type=float, default=900)
    cli.add_argument("--rounds", type=int, default=100)
    cli.add_argument("--tiers", type=int, nargs="+", default=(0, 1))
    cli.add_argument("--batch", default="形状补试")
    cli.add_argument("--retry-found", action="store_true", help="按面积和轮号从本批已齐放格见证的提案续试")
    cli.add_argument("--catalog", action="store_true")
    cli.add_argument("--retry-round", type=int, help="从本批指定轮的自由实物按真实段推定格位")
    a = cli.parse_args()
    if min(a.budget, a.rounds) <= 0 or min(a.tiers) < 0:
        cli.error("预算与轮数须为正，档号须非负")
    if a.catalog:
        group = driver.group_for(44, "甲")
        for tier in a.tiers:
            candidates = build_tight_pool(group, tier, False)
            print(tier, len(candidates), sorted({c.plan["父"]["框"][2] for c in candidates}))
        return
    driver.install()
    import construct
    import fixture_retry
    import transfer

    construct.mixed_fixture = transfer.mixed_fixture = fixture_retry.mixed_fixture
    batch = batch_path(RUN / a.batch)
    if a.retry_found:
        case = batch / "44甲"
        deadline = monotonic() + a.budget
        history = driver.lines(case / "逐轮.jsonl")
        ordered = sorted((r for r in history if r["自由通过"] == r["叶数"]),
                         key=lambda r: (r["父框"][2] * r["父框"][3], r["轮"]))
        for row in ordered:
            if (case / "首次.json").exists() or monotonic() >= deadline:
                break
            retry_round(batch, row["轮"], deadline - monotonic())
        return
    if a.retry_round:
        retry_round(batch, a.retry_round, a.budget)
        return
    driver.find(batch, 44, "甲", a.tiers, a.rounds, 5, a.budget, False, pool_builder=build_tight_pool)


if __name__ == "__main__":
    main()
