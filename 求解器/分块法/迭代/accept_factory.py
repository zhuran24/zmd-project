"""公共驱动按成品验，双收探针额外验证同时收货、双仓堵放和六次重建。"""

import json
import os
import subprocess
from pathlib import Path

from contracts import HERE, REPO, read
from windows import check_report


def cpu_limit(work):
    settings = next(
        (p / "参数.json" for p in (work, *work.parents) if (p / "参数.json").is_file()),
        None,
    )
    workers = read(settings)["workers"] if settings else 1
    cores = sorted(os.sched_getaffinity(0))[:workers]
    return ["taskset", "-c", ",".join(map(str, cores))]


def joint_binary(work):
    build = work / "双品编译"
    build.mkdir(exist_ok=True, parents=True)
    manifest = build / "Cargo.toml"
    # The generated manifest and lockfile live alongside the run, outside the repo.
    path = lambda p: json.dumps(str(p), ensure_ascii=False)
    manifest.write_text(
        '[package]\nname="joint-probe"\nversion="0.1.0"\nedition="2024"\n'
        f'[[bin]]\nname="joint-probe"\npath={path(HERE/"joint.rs")}\n'
        f'[dependencies]\nendfield-sim={{path={path(REPO/"规则模拟器")}}}\nserde_json="1"\n[workspace]\n'
    )
    target = build / "target"
    with (build / "编译.log").open("w") as log:
        subprocess.run(
            [
                *cpu_limit(work),
                "cargo",
                "build",
                "--offline",
                "--release",
                "-j1",
                "--manifest-path",
                manifest,
            ],
            check=True,
            stdout=log,
            stderr=log,
            env=dict(os.environ, CARGO_TARGET_DIR=str(target), TMPDIR=str(build)),
        )
    return target / "release/joint-probe"


def check_factory(f, dest):
    joint = dest / "双品验收.json"
    with (dest / "双品.log").open("w") as log:
        subprocess.run(
            [*cpu_limit(dest), joint_binary(dest), f, joint],
            check=True,
            stdout=log,
            stderr=log,
        )
    reports = {"双品": read(joint)["通过"]}
    driver = Path(
        os.environ.get("IP_CHECK", REPO / "工具/公共驱动/target/release/ip-check")
    )
    for product, num, den in [("高容谷地电池", 3, 5), ("精选荞愈胶囊", 11, 20)]:
        out = dest / (product + "验收.json")
        with (dest / (product + ".log")).open("w") as log:
            subprocess.run(
                [
                    *cpu_limit(dest),
                    driver,
                    f,
                    out,
                    "蓝铁矿,源矿",
                    product,
                    str(num),
                    str(den),
                ],
                stdout=log,
                stderr=log,
                check=True,
            )
        try:
            check_report(read(out))
        except ValueError:
            reports[product] = False
        else:
            reports[product] = True
    return reports
