"""用下层摆块的原生搜索器产出候选，正式封口统一由调用方完成。"""
import json
import os
from pathlib import Path
import subprocess
import sys
from time import monotonic, sleep

lower = Path(__file__).resolve().parents[2] / "下层/src"
sys.path.insert(0, str(lower))
from network import network, save_state, solution
from placement import positions
from common import SearchMiss, InvalidCandidate


def run(folder, seed, end):
    q = json.loads((folder / "合同").read_text())
    env = dict(os.environ, REAL_REPAIR="1")
    x, y, w, h = q["框"]
    while monotonic() + .04 < end:
        try:
            units, nets, fixed = network(q, False, seed, seed % 2)
            positions(dict(plot=[x,y,x+w-1,y+h-1]), units, nets, fixed, seed,
                      min(.25, max(.01, end-monotonic())))
        except SearchMiss:
            seed += 101
            continue
        mats = save_state(folder / "start", q, units, nets)
        best = folder / "fit.best.state"
        best.unlink(missing_ok=True)
        remaining = end - monotonic()
        if remaining <= .01:
            break
        with subprocess.Popen([Path(env["LOWER_BUILD_DIR"])/"bin/router-dynamic",
                folder/"start", folder/"fit", str(seed), str(remaining), "8",
                str(min(.3, remaining/2)), "0", "0", "fit"],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=env) as proc:
            try:
                while not best.exists() and proc.poll() is None and monotonic() < end:
                    sleep(.006)
                if best.exists():
                    bodies, nets = solution(best, q, units, mats)
                    for u in bodies:
                        if "spec" in u:
                            u["name"] = f'{u["spec"]}@{u["x"]},{u["y"]}'
                    tmp = folder / "candidate.new"
                    tmp.write_text(json.dumps([bodies, nets], ensure_ascii=False))
                    tmp.replace(folder/"candidate")
                    return
            finally:
                if proc.poll() is None:
                    proc.kill()
        seed += 101


if __name__ == "__main__":
    run(Path(sys.argv[1]), int(sys.argv[2]), float(sys.argv[3]))
