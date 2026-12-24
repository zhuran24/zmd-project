"""一个隔离进程负责一次初摆和布线。只有上级独立验过的图才会被交付。"""

import json
import os
from pathlib import Path
import subprocess
import sys
from time import monotonic

from ..contract import BlockContract
from .network import network
from .placement import positions
from .protocol import save_state, solution
from .state import SearchMiss

INITIAL_TEMPERATURE = 3
COOLING_CYCLES = 3


def _route(folder, source, q: BlockContract, seed, remaining, binary):
    # 奇数种子允许搜索途中临时占用冲突，交付前仍需消除全部冲突。
    allow_temporary_conflicts = seed % 2 == 1
    env = {k: v for k, v in os.environ.items() if not k.startswith("REAL_")}
    env.update(
        REAL_REPAIR="1",
        ZMD_ROUTER_PARENT_PID=str(os.getpid()),
        REAL_DIRECT_MODE=q.rules.direct_mode,
        REAL_BOUNDARY_BRIDGE=str(int(q.rules.allow_boundary_bridge)),
    )
    if q.power.mode == "relaxed_ignore":
        env["REAL_IGNORE_POWER"] = "1"
    cmd = [
        binary,
        str(source),
        str(folder / "route"),
        str(seed),
        str(remaining),
        str(INITIAL_TEMPERATURE),
        str(remaining / COOLING_CYCLES),
        str(int(allow_temporary_conflicts)),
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
    return result


def attempt(folder: Path, seed: int, seconds_left, binary: str):
    q = BlockContract.from_dict(json.loads((folder.parent / "contract.json").read_text()))
    graph = network(q, seed)
    positions(q.frame, graph, seed, seconds_left())
    source = folder / "input"
    labels = save_state(source, q.frame, graph)
    remaining = seconds_left()
    if remaining <= 0:
        raise SearchMiss("初摆截止")
    result = _route(folder, source, q, seed, remaining, binary)
    bodies, paths = solution(result, q.frame, graph.bodies, labels)
    return {"bodies": bodies, "paths": paths}


def main():
    _, work, seed, seconds, binary = sys.argv
    folder = Path(work)
    end = monotonic() + float(seconds)
    try:
        candidate = attempt(folder, int(seed), lambda: max(0, end - monotonic()), binary)
    except SearchMiss as exc:
        (folder / "miss").write_text(str(exc), encoding="utf-8")
    else:
        (folder / "candidate.json").write_text(
            json.dumps(candidate, ensure_ascii=False), encoding="utf-8"
        )


if __name__ == "__main__":
    main()
