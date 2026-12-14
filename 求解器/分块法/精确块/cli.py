"""精确块命令行入口（100% 向后兼容原开关，并暴露新边界与供电模式选项）。"""

import argparse
from pathlib import Path
import sys

sys.dont_write_bytecode = True
from config import external_work, read
from exact import solve


def build_parser():
    ap = argparse.ArgumentParser()
    ap.add_argument("problem", type=Path)
    ap.add_argument("work", type=Path)
    ap.add_argument("--seconds", type=float, default=600)
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--order", action="store_true")
    ap.add_argument("--direct", action="store_true")
    ap.add_argument(
        "--direct-mode",
        choices=("none", "out_only", "both"),
        default=None,
    )
    ap.add_argument("--allow-boundary-bridge", action="store_true", default=None)
    ap.add_argument("--outside", action="store_true")
    ap.add_argument(
        "--power-mode",
        choices=(
            "self_contained",
            "fixed_shared",
            "relaxed_ignore",
            "relaxed_shared_pool",
        ),
        default=None,
    )
    ap.add_argument(
        "--certify",
        choices=("auto", "sim", "memory"),
        default="auto",
    )
    ap.add_argument("--minimize", action="store_true")
    witness = ap.add_mutually_exclusive_group()
    witness.add_argument("--hint", type=Path)
    witness.add_argument("--pin", type=Path, help="将见证钉死做阳性自检")
    return ap


def main(argv=None):
    ap = build_parser()
    a = ap.parse_args(argv)
    a.work = external_work(a.work)
    if a.seconds <= 0 or a.workers < 1:
        ap.error("求解时限与线程数必须为正数")
    a.work.mkdir(parents=True, exist_ok=True)
    r = solve(
        read(a.problem),
        a.work,
        a.seconds,
        a.order,
        a.direct,
        a.outside,
        a.minimize,
        a.pin or a.hint,
        bool(a.pin),
        a.workers,
        direct_mode=a.direct_mode,
        allow_boundary_bridge=a.allow_boundary_bridge,
        power_mode=a.power_mode,
        certify_mode=a.certify,
    )
    print(*(r[k] for k in ("状态", "变量数", "约束数", "建模秒", "求解秒")))
    return r


if __name__ == "__main__":
    main()
