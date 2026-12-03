import os
import subprocess
import sys

sys.dont_write_bytecode = True
from config import LOWER, RUN, problem_cases, output


def search(folder, free):
    result = folder / "search.json"
    if result.exists():
        return
    env = dict(
        os.environ,
        MEM="8G",
        LOWER_BUILD_DIR=str(RUN / "build"),
        LOWER_RUN_DIR=str(RUN / "lower"),
    )
    cmd = [
        LOWER / "摆块",
        folder / "problem.json",
        result,
        "--seconds",
        "120",
        "--mode",
        "free" if free else "fixed",
    ]
    with (folder / "search.log").open("w") as log:
        subprocess.run(cmd, env=env, stdout=log, stderr=subprocess.STDOUT, check=True)


if __name__ == "__main__":
    for name, p in problem_cases():
        folder = RUN / name
        output(folder / "problem.json", p)
        search(folder, True)
