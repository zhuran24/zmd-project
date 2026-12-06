from concurrent.futures import ProcessPoolExecutor
from time import monotonic
from slicing import geometry as partition
from routes import (
    RUN,
    SIDES,
    TOTAL,
    account,
    assign_child,
    blanks,
    capacity,
    edge,
    emit,
    lanes,
    make_root,
    present,
    read,
    rect_cells,
    row,
    side_of,
    sys,
    write,
)


def find(k, m, cap, seed, dest, cuts=(), root_sec=6, child_sec=1.3, route_sec=5):
    start = monotonic()
    g = partition(k, m, seed)
    log = dict(k=k, m=m, cap=cap, seed=seed)

    def finish(status, plan=None):
        log.update(status=status, seconds=monotonic() - start)
        write(dest / "搜索.json", log)
        print(dest.name, status, round(log["seconds"], 1), flush=True)
        return plan

    if not g:
        return finish("刀位无候选")
    boxes, budgets, layouts = g
    groups = [blanks(layout, ("上下", "左右")[seed % 2]) for layout in layouts]
    inventories, log["macro"] = make_root(boxes, groups, cap, cuts, seed, root_sec)
    if not inventories:
        return finish("一级未切通")
    args = [
        (qs, inv, cap, cuts, seed + i, child_sec)
        for i, (qs, inv) in enumerate(zip(groups, inventories))
    ]
    with ProcessPoolExecutor(max_workers=m) as pool:
        replies = list(pool.map(assign_child, args))
    log["children"] = [r for _, r in replies]
    if any(z is None for z, _ in replies):
        return finish("二级库存未切通")
    groups = [z for z, _ in replies]
    rows = [r for g in groups for r in g]
    region = [i for i, g in enumerate(groups) for r in g]
    lines, log["flow"] = lanes(rows, region, route_sec, seed)
    if lines is None:
        return finish("细网未切通")
    plan = emit(boxes, budgets, groups, lines, cap)
    from validation import flatten

    write(dest / "原始层级.json", plan)
    flat, audit = flatten(plan)
    write(dest / "层级.json", plan)
    write(dest / "全厂.json", flat)
    write(dest / "核验.json", audit)
    log["macro_cross"] = sum(z[-1] for z in plan["macro"]["线路"])
    log["cross"] = sum(z[-1] for z in flat["线路"])
    log["ledger"] = [account(r) for r in flat["块"]]
    return finish("合同切通", plan)


if __name__ == "__main__":
    import sys

    k, m, cap, seed = map(int, sys.argv[1:])
    find(k, m, cap, seed, RUN / "矩阵" / f"K{k}-M{m}-C{cap}-S{seed}")
