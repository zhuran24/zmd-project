"""补充同预算单核组。每波六个独立案例，共享限内存范围。"""

import sys
from concurrent.futures import ProcessPoolExecutor
from itertools import product
from base import RUN
from single import run


def execute(args):
    k, cap, method, mode, budget = args
    dest = RUN / "单级一核" / f"{method}-{k}-{cap}-{mode}-{budget}" / "结果.json"
    if not dest.exists():
        run(*args, workers=1)


if __name__ == "__main__":
    mode = sys.argv[1]
    budget = int(sys.argv[2])
    if mode not in ("first", "opt") or budget not in (60, 180):
        raise ValueError("实验条件")
    with ProcessPoolExecutor(max_workers=6) as pool:
        list(
            pool.map(
                execute, product((38, 40), (6, 8), ("A1", "A2"), (mode,), (budget,))
            )
        )
