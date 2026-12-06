"""可选的固定几何起点开发对照，正式联合搜索由 formal.py 执行。"""

from precheck import inspect
from search_a import find
from audit_run import RUN, check, read, survey, verify_survey, write


def candidates(cap):
    ranking = []
    for p in (RUN / "矩阵").glob("*/搜索.json"):
        r = read(p)
        if r["seed"] < 322 or r["status"] != "合同切通" or r["cap"] != cap:
            continue
        ranking.append((r["k"] != 40, r["cross"], str(p.parent.relative_to(RUN))))
    return [RUN / d for _, _, d in sorted(ranking)]


def prepare(cap):
    dest = RUN / "实验" / f"cap{cap}"
    dest.mkdir(parents=True, exist_ok=True)
    index = dest / "选案.json"
    if index.exists():
        sel = read(index)
        return read(RUN / sel["source"] / "层级.json")
    options = [d for d in candidates(cap) if read(d / "搜索.json")["k"] == 40]
    if not options:
        from lift import lift

        for src in candidates(cap):
            if read(src / "搜索.json")["k"] != 39:
                continue
            dest_lift = RUN / "补切" / f"加叶-C{cap}"
            if (dest_lift / "层级.json").exists() or lift(src, cap, 530, dest_lift):
                options.append(dest_lift)
                break
    history = []
    allcuts = []
    best = None
    for turn in range(8):
        if options:
            d = options.pop(0)
        else:
            seed = 370 + turn
            m = (8, 7, 6)[turn % 3]
            d = RUN / "补切" / f"K40-M{m}-C{cap}-S{seed}"
            if not (d / "层级.json").exists():
                b = find(
                    40, m, cap, seed, d, allcuts, root_sec=18, child_sec=2, route_sec=20
                )
                if b is None:
                    continue
        d1 = dest / f"预检{turn+1}"
        b, rec = inspect(read(d / "层级.json"), d1)
        for item in rec["regions"].values():
            allcuts.extend(item["cuts"])
        history.append(
            dict(
                source=str(d.relative_to(RUN)),
                screen=str(d1.relative_to(RUN)),
                rejected=rec["failed"],
            )
        )
        rank = (len(rec["failed"]), sum(z[-1] for z in read(d1 / "全厂.json")["线路"]))
        if best is None or rank < best[0]:
            best = rank, d1, b
        write(dest / "预检过程.json", history)
        if not rec["failed"]:
            break
        # 对固定大区连退三次，下一次从新的一级刀位和接触格尺寸/机型割恢复。
        if turn >= 2 and best is not None:
            break
    if best is None:
        raise RuntimeError(f"cap {cap} 尚无完整合同")
    rank, d, b = best
    write(
        index,
        dict(
            source=str(d.relative_to(RUN)), history=history, unresolved_regions=rank[0]
        ),
    )
    return b


def record(folder, bundle, previous=(), seed=317):
    if (folder / "普查.json").exists():
        check(read(folder / "层级.json") == bundle, "恢复时合同变化")
        return read(folder / "普查.json")
    return survey(bundle, folder, previous, seed=seed)


def main():
    """可选固定刀位起点普查，供正式切线联合模型按需取种。"""
    import argparse

    ap = argparse.ArgumentParser()
    ap.add_argument("--caps", nargs="+", type=int, default=(6, 7, 8))
    for cap in ap.parse_args().caps:
        b = prepare(cap)
        d = RUN / "实验" / f"cap{cap}" / "首轮"
        result = record(d, b)
        verify_survey(d)
        print(cap, "起点普查", result["passed"], result["machines"], flush=True)


if __name__ == "__main__":
    main()
