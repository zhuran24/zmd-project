"""按墙口实体与出矿带占地缩小两个不同的必要装箱域。"""

from functools import lru_cache
from common_u import RUN, walls, read, output, OK, SIZES3
from pretable import inventory, blocked
from contracts import shape_counts
from screens import free_pack


def strips(q):
    x, y, w, h = q["框"]
    result = []
    for side, touches, length in (("左", x == 0, h), ("下", y + h == 70, w)):
        starts = [t for s, t, _ in walls(q) if s == side]
        centers = [-1, *sorted(t + 1 for t in starts), length]
        result.append(int(touches and bool(starts) and 3 * len(starts) >= length - 1
                          and max(b - a - 1 for a, b in zip(centers, centers[1:])) < 3))
    return result


@lru_cache(None)
def bare_table():
    return {tuple(r["shape"]): r["impossible"] for r in read(RUN / "裸机身包络.json")}


def hits(q):
    w, h = q["框"][2:]
    l, b = strips(q)
    inventory = shape_counts(q)
    for shape, high in bare_table().items():
        if all(a <= n for a, n in zip(shape, inventory)):
            if blocked(shape, w - l, h - b):
                return "混装落脚"
            if any(w - 2*l <= W and h - 2*b <= H for W, H in high):
                return "裸机身"


def build():
    rows = []
    for shape in inventory():
        # For fixed width the admissible heights form an upper interval.
        # Reflect the short-side half of the grid, then remove dominated bounds.
        no = set()
        for w in range(1, 71):
            lo, hi = w - 1, 71
            while hi - lo > 1:
                h = (lo + hi) // 2
                for sec in (0.2, 2, 20):
                    st = free_pack(w, h, shape, seconds=sec)
                    if st != "UNKNOWN":
                        break
                if st == "INFEASIBLE":
                    lo = h
                    no.update(((w,h),(h,w)))
                elif st in OK:
                    hi = h
                else:
                    raise RuntimeError((shape, w, h, st))
            if hi == w:
                break
        high = sorted((w,h) for w,h in no if not any(
            W >= w and H >= h and (W,H) != (w,h) for W,H in no))
        rows.append(dict(shape=shape, impossible=high))
    output(RUN / "裸机身包络.json", rows)


if __name__ == "__main__":
    build()
