"""一个隔离进程负责一次初摆和布线。只有上级独立验过的图才会被交付。"""

import json
import os
from pathlib import Path
import subprocess
import sys
from time import monotonic

# 独立引擎的绝对导入仅在这个进程内可见。工作目录是 下层/src。
from common import InvalidCandidate, SearchMiss
from network import network, save_state, solution
from placement import positions

COOLING_CYCLES = 3
NETWORK_VARIANTS = 2 * 3  # 两种半速接法与三种墙口排列。
FIT_OBJECTIVE = "fit"
NO_RIGHT_PADDING = "0"


def attempt(folder: Path, seed: int, seconds_left, binary: str):
    data = json.loads((folder.parent / "network.json").read_text())
    x, y, w, h = data["框"]
    units, nets, fixed = network(data, False, seed, variant=seed % NETWORK_VARIANTS)
    positions({"plot": [x, y, x + w - 1, y + h - 1]}, units, nets, fixed, seed, seconds_left())
    source = folder / "input"
    labels = save_state(source, data, units, nets)
    remaining = seconds_left()
    if remaining <= 0:
        raise SearchMiss("初摆截止")
    # C++ 的一轮内有三个降温周期。它只尝试构图，没有证否权限。
    env = {k: v for k, v in os.environ.items() if not k.startswith("REAL_")}
    env.update(
        REAL_REPAIR="1",
        ZMD_ROUTER_PARENT_PID=str(os.getpid()),
        REAL_DIRECT_MODE=data["边界规则"]["direct_mode"],
        REAL_BOUNDARY_BRIDGE=str(int(data["边界规则"]["allow_boundary_bridge"])),
    )
    if data["供电"]["mode"] == "relaxed_ignore":
        env["REAL_IGNORE_POWER"] = "1"
    cmd = [
        binary,
        str(source),
        str(folder / "route"),
        str(seed),
        str(remaining),
        str(COOLING_CYCLES),
        str(remaining / COOLING_CYCLES),
        NO_RIGHT_PADDING,
        str(seed % 2),
        FIT_OBJECTIVE,
    ]
    with (folder / "router.log").open("wb") as log:
        with subprocess.Popen(cmd, env=env, stdout=subprocess.DEVNULL, stderr=log) as proc:
            (folder / "started").touch()
            status = proc.wait()
    if status != 0:
        raise RuntimeError(f"布线器退出码 {status}，{(folder/'router.log').read_text()[-400:]}")
    result = folder / "route.best.state"
    if not result.exists():
        raise SearchMiss("本轮结束，没有完整图")
    try:
        bodies, paths = solution(result, data, units, labels)
    except (IndexError, ValueError, StopIteration) as exc:
        raise InvalidCandidate(f"布线结果格式错误 {exc}") from exc
    return {"bodies": bodies, "paths": paths}


def main():
    _, work, seed, seconds, binary = sys.argv
    folder = Path(work)
    end = monotonic() + float(seconds)
    try:
        candidate = attempt(folder, int(seed), lambda: max(0, end - monotonic()), binary)
    except (SearchMiss, InvalidCandidate) as exc:
        (folder / "miss").write_text(str(exc), encoding="utf-8")
    else:
        (folder / "candidate.json").write_text(
            json.dumps(candidate, ensure_ascii=False), encoding="utf-8"
        )


if __name__ == "__main__":
    main()
