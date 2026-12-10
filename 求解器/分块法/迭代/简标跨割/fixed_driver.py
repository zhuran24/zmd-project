"""沿用摆块 CLI 和定口工作进程，为 fixed 分配一个完整时段。"""
from pathlib import Path
import sys
from time import monotonic

lower = Path(__file__).resolve().parents[2] / "下层/src"
sys.path.insert(0, str(lower))
import solve


def fixed(q, seconds, seed, mode, work, search):
    if mode != "fixed":
        raise ValueError("此入口只接收 fixed")
    solve.validate(q)
    started = monotonic()
    result = solve.phase(q, False, started + seconds, seed, work / "one", search / "one")
    witness = result.pop("见证") if result["成功"] else {}
    return dict(状态="摆通" if result["成功"] else "未摆通", **witness, 阶段=[result],
                尝试次数=result["尝试次数"], 总秒=monotonic()-started, 时限秒=seconds)


if __name__ == "__main__":
    solve.solve = fixed
    solve.main()
