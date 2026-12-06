import argparse
from search_a import RUN, TOTAL, find, write


def matrix(offset, root_sec):
    for cap, k, m in [
        (6, 40, 8),
        (7, 40, 8),
        (8, 40, 8),
        (6, 39, 7),
        (7, 38, 6),
        (8, 39, 7),
        (7, 39, 7),
        (8, 38, 6),
        (6, 38, 6),
        (6, 40, 6),
        (7, 40, 7),
        (8, 40, 6),
        (6, 38, 8),
        (7, 39, 8),
        (8, 38, 8),
    ]:
        seed = 320 + offset
        dest = RUN / "矩阵" / f"K{k}-M{m}-C{cap}-S{seed}"
        if (dest / "搜索.json").exists():
            continue
        if (k - 2) * cap < sum(TOTAL.values()):
            write(
                dest / "搜索.json",
                dict(k=k, m=m, cap=cap, seed=seed, status="容量证否", seconds=0),
            )
            continue
        find(k, m, cap, seed, dest, root_sec=root_sec, child_sec=2, route_sec=8)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("offset", type=int, default=0, nargs="?")
    ap.add_argument("--root", type=int, default=13)
    a = ap.parse_args()
    matrix(a.offset, a.root)
