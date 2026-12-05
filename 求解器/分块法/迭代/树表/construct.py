"""同一个叶合同可先试原生搜图。只接受逐口载荷、分段和正式零步均通过的实物。"""

import os
from pathlib import Path
import subprocess
import time
from uuid import uuid4
from leaf import cost, key, lean, model_key, normalized, output, read, record, translate
from network import network, save_state, solution
from placement import positions
from certify import certify
from fixture_retry import mixed_fixture
from common import SearchMiss, InvalidCandidate, FixtureFailure

ROUTER = (
    Path(os.environ.get("LOWER_BUILD_DIR", Path.home() / "zmd-work/build/下层"))
    / "bin/router"
)


def search_leaf(root, log, k, q, seconds, seed, segments=()):
    q = normalized(q)
    identity = model_key(q, segments)
    idx = root / "构造表" / key(identity)
    record_file = idx / "已验.json"
    if record_file.exists():
        r = read(record_file)
        s = translate(read(root / r["记录"] / "见证.json"), r["框"], q["框"])
        record(
            log,
            dict(叶=k, 框=q["框"], 结果="摆出", 复用=True, 记录=r["记录"], 阶段="搜图"),
        )
        return r, s
    d = idx / uuid4().hex[:12]
    output(d / "题目.json", q)
    output(d / "条件.json", identity)
    t0 = time.monotonic()
    end = t0 + seconds
    attempt = 0
    why = ""
    while time.monotonic() < end:
        attempt += 1
        salt = seed + 101 * attempt
        units, nets, fixed = network(q, False, salt, salt % 2)
        x, y, w, h = q["框"]
        try:
            positions(
                dict(plot=[x, y, x + w - 1, y + h - 1]),
                units,
                nets,
                fixed,
                salt,
                min(0.35, max(0.01, end - time.monotonic())),
            )
        except SearchMiss as e:
            why = str(e)
            continue
        mats = save_state(d / "start", q, units, nets)
        stem = d / "fit"
        state = d / "fit.best.state"
        state.unlink(missing_ok=True)
        left = min(max(0, end - time.monotonic()), max(0.2, seconds * 0.4))
        if left < 0.04:
            break
        try:
            proc = subprocess.run(
                [
                    ROUTER,
                    d / "start",
                    stem,
                    str(salt),
                    str(left),
                    "8",
                    str(min(0.8, left / 2)),
                    "0",
                    "0",
                    "fit",
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                env=dict(os.environ, REAL_REPAIR="1"),
                timeout=left + 3,
            )
        except subprocess.TimeoutExpired:
            why = "原生搜图调用达到墙钟限额"
            break
        if proc.returncode:
            raise RuntimeError(proc.stderr.decode()[-500:])
        if not state.exists():
            continue
        try:
            bodies, paths = solution(state, q, units, mats)
            for b in bodies:
                if "spec" in b:
                    b["name"] = f"{b['spec']}@{b['x']},{b['y']}"
            s = certify(
                q,
                False,
                bodies,
                paths,
                d,
                10,
                salt,
                allow_fixture_corners=True,
                make_fixture=lambda p, pins, unused: mixed_fixture(p, pins, set()),
            )
            for side, io, item, lo, hi, num in segments:
                if (
                    sum(
                        (r["边"], r["向"], r["货"]) == (side, io, item)
                        and lo <= r["格"] <= hi
                        for r in s["实际格位"]
                    )
                    != num
                ):
                    raise InvalidCandidate("相邻边段计数不合")
        except (InvalidCandidate, FixtureFailure, subprocess.TimeoutExpired) as e:
            why = str(e)
            continue
        s = lean(s)
        output(d / "候选.json", dict(bodies=bodies, nets=paths))
        output(d / "见证.json", s)
        r = dict(
            状态="摆出",
            框=q["框"],
            记录=str(d.relative_to(root)),
            CP="构造零步",
            上界=cost(s),
        )
        output(record_file, r)
        break
    else:
        s = None
    if not (d / "见证.json").exists():
        s = None
        r = dict(
            状态="没结论",
            框=q["框"],
            记录=str(d.relative_to(root)),
            CP="搜索未成",
            末因=why,
        )
    r.update(总秒=round(time.monotonic() - t0, 3), 尝试=attempt, 时限=seconds)
    output(d / "结果.json", r)
    record(
        log,
        dict(叶=k, 框=q["框"], 结果=r["状态"], 复用=False, 记录=r["记录"], 阶段="搜图"),
    )
    return r, s
