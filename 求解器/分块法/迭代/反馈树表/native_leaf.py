"""在真实共边段内先给原生搜图试排格位，再以原叶合同验收。"""

from collections import defaultdict
from math import inf
import os
from pathlib import Path
from random import Random
from shutil import copyfile
import subprocess
from time import monotonic
from uuid import uuid4

import shared
from scipy.optimize import linear_sum_assignment

from certify import certify
from common import SIDES, FixtureFailure, InvalidCandidate, SearchMiss, edge, rect_cells, step
import fixture_retry
from fixture_budget import bounded
from join2d import witness_pins
from leaf import cost, lean, normalized, translate
from network import network, save_state, solution
from placement import positions
from problem import geometry
from shared import key, model_key, output, read, record

ROUTER = (
    Path(os.environ.get("LOWER_BUILD_DIR", Path.home() / "zmd-work/build/下层"))
    / "bin/router"
)


def _tag(row):
    return row["边"], row["向"], row["货"]


def _sections(segments):
    sections = defaultdict(list)
    for side, io, item, lo, hi, needed in sorted(set(map(tuple, segments))):
        sections[side, io, item].append((lo, hi, needed))
    return sections


def _fixed(rows):
    taken = defaultdict(set)
    by_tag = defaultdict(list)
    free = defaultdict(list)
    for i, row in enumerate(rows):
        tag = _tag(row)
        if "格" in row:
            taken[tag[0]].add(row["格"])
            by_tag[tag].append(row["格"])
        else:
            free[tag].append(i)
    return taken, by_tag, free


def _slot_cells(q):
    f = q["框"]
    fixed = {
        c for _, bounds in geometry(q) for c in rect_cells(bounds)
    } | set(map(tuple, q.get("禁用格", ())))
    sides = {}
    for d, side in enumerate(SIDES):
        cells = {}
        for t in range(f[3] if side in "左右" else f[2]):
            c = edge(f, side, t)
            if c not in fixed and all(0 <= p < 70 for p in step(c, d)):
                cells[t] = c
        sides[side] = cells
    return sides


def force_full_segments(q, segments):
    """把指定货速相同的满段追加为必要钉格，保留原有钉格。"""
    if not segments:
        return q
    rows = [dict(row) for row in q["过界带"]]
    sections = _sections(segments)
    cells = _slot_cells(q)
    while True:
        taken, pinned, free = _fixed(rows)
        changed = False
        for tag, spans in sections.items():
            side = tag[0]
            pool = free[tag]
            # 分段按货种计数。不同速率落在哪格仍由精确模型决定。
            if not pool or len({rows[i]["速"] for i in pool}) > 1:
                continue
            for lo, hi, needed in spans:
                slots = [
                    t for t in cells[side] if lo <= t <= hi and t not in taken[side]
                ]
                left = needed - sum(lo <= t <= hi for t in pinned[tag])
                if 0 < left == len(slots) <= len(pool):
                    for t in slots:
                        rows[pool.pop(0)]["格"] = t
                    taken[side].update(slots)
                    pinned[tag].extend(slots)
                    changed = True
        if not changed:
            return dict(q, 过界带=rows)


def _sample_pins(q, segments, salt):
    """余口按段内等距目标和盐扰动一起分派，避免共享落格。"""
    if not segments:
        return q
    rows = [dict(row) for row in q["过界带"]]
    cells = _slot_cells(q)
    taken, pinned, free = _fixed(rows)
    occupied = {
        edge(q["框"], side, t) for side, slots in taken.items() for t in slots
    }
    rng = Random(salt)
    requests = []
    for tag, spans in _sections(segments).items():
        side = tag[0]
        covered = set()
        options = []
        for lo, hi, needed in spans:
            span = set(range(lo, hi + 1))
            if span & covered:
                raise SearchMiss("原生临时定格仅采样同货不重叠的真实边段")
            covered.update(span)
            options.append((span, needed - sum(t in span for t in pinned[tag])))
        rest = len(free[tag]) - sum(n for _, n in options)
        options.append((cells[side].keys() - covered, rest))
        if any(count < 0 for _, count in options):
            raise SearchMiss("已钉格或余口数与边段计数不合")
        indices = free[tag]
        rng.shuffle(indices)
        for span, count in options:
            candidates = {
                c: t for t, c in cells[side].items()
                if t in span and t not in taken[side] and c not in occupied
            }
            if not 0 <= count <= len(candidates):
                raise SearchMiss("边段内可供临时定格的独立格不足")
            slots = list(candidates.values())
            for j in range(count):
                middle = slots[(2 * j + 1) * len(slots) // (2 * count)]
                jitter = min(2, max(0.8, len(slots) / (4 * count)))
                goal = middle + rng.uniform(-jitter, jitter)
                requests.append((indices.pop(), candidates, goal))
    if not requests:
        return q
    places = sorted({c for _, opts, _ in requests for c in opts})
    weights = [
        [abs(opts[c] - goal) if c in opts else inf for c in places]
        for _, opts, goal in requests
    ]
    try:
        rs, cs = linear_sum_assignment(weights)
    except ValueError as e:
        raise SearchMiss("各边段无法同时取得互不冲突的临时格") from e
    if len(rs) != len(requests):
        raise SearchMiss("各边段无法同时取得互不冲突的临时格")
    for i, j in zip(rs, cs, strict=True):
        row, opts, _ = requests[i]
        rows[row]["格"] = opts[places[j]]
    return dict(q, 过界带=rows)


def _check_segments(pins, segments):
    for side, io, item, lo, hi, needed in segments:
        count = sum(
            _tag(row) == (side, io, item) and lo <= row["格"] <= hi for row in pins
        )
        if count != needed:
            raise InvalidCandidate("相邻边段计数不合")


def _attempt(q, trial, d, salt, deadline, seconds, segments, *, timed=False):
    units, nets, fixed = network(trial, False, salt, salt % 2)
    x, y, w, h = trial["框"]
    place = bounded(positions, max(0.001, deadline - monotonic())) if timed else positions
    place(
        dict(plot=[x, y, x + w - 1, y + h - 1]),
        units, nets, fixed, salt, min(0.35, max(0.01, deadline - monotonic())),
    )
    mats = save_state(d / "start", trial, units, nets)
    left = min(deadline - monotonic(), max(0.2, seconds * 0.4))
    if left < 0.04:
        raise SearchMiss("原生搜图剩余时间不足")
    proc = subprocess.run(
        [ROUTER, d / "start", d / "fit", str(salt), str(left), "8",
         str(min(0.8, left / 2)), "0", "0", "fit"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        env=dict(os.environ, REAL_REPAIR="1"),
        timeout=max(0.001, deadline - monotonic()) if timed else left + 3,
    )
    if proc.returncode:
        raise RuntimeError(proc.stderr.decode()[-500:].replace(str(Path.home()), '$HOME'))
    state = d / "fit.best.state"
    if not state.exists():
        raise SearchMiss("原生搜图未返回候选")
    bodies, paths = solution(state, trial, units, mats)
    for body in bodies:
        if "spec" in body:
            body["name"] = f"{body['spec']}@{body['x']},{body['y']}"
    check = bounded(certify, max(0.001, deadline - monotonic())) if timed else certify
    s = check(
        q, False, bodies, paths, d, 10, salt, allow_fixture_corners=True,
        make_fixture=lambda p, pins, unused: fixture_retry.mixed_fixture(p, pins, set()),
    )
    _check_segments(s["实际格位"], segments)
    output(d / "候选.json", dict(bodies=bodies, nets=paths))
    return lean(s)


def search_leaf(root, log, k, q, seconds, seed, segments=(), *, exclude=None):
    start = monotonic()
    q = normalized(q)
    segments = tuple(sorted(map(tuple, segments)))
    identity = model_key(q, segments)
    idx = root / "构造表" / key(identity)
    marker = idx / "已验.json"
    if exclude is None and marker.exists():
        r = read(marker)
        s = translate(read(root / r["记录"] / "见证.json"), r["框"], q["框"])
        _check_segments(s["实际格位"], segments)
        record(
            log,
            dict(叶=k, 框=q["框"], 结果="摆出", 复用=True, 记录=r["记录"], 阶段="搜图"),
        )
        return r, s

    d = idx / uuid4().hex[:12]
    output(d / "题目.json", q)
    output(d / "条件.json", identity)
    deadline = start + seconds
    attempt = 0
    why = ""
    s = None
    while monotonic() < deadline:
        attempt += 1
        salt = seed + 101 * attempt
        work = d / f"尝试-{attempt:04d}"
        try:
            trial = _sample_pins(q, segments, salt)
        except SearchMiss as e:
            why = shared.diagnostic(e)
            output(work / "回话.json", dict(种子=salt, 状态="没结论", 末因=why))
            break
        output(work / "临时定格题目.json", trial)
        try:
            if exclude is not None and all("格" in r for r in trial["过界带"]):
                if witness_pins({"实际格位": trial["过界带"]}) in exclude:
                    raise SearchMiss("段内临时格组已有见证")
            s = _attempt(q, trial, work, salt, deadline, seconds, segments, timed=exclude is not None)
            if exclude is not None and witness_pins(s) in exclude:
                s = None
                raise SearchMiss("已验端口格组重复")
        except (SearchMiss, InvalidCandidate, FixtureFailure, subprocess.TimeoutExpired) as e:
            why = shared.diagnostic(e)
            output(work / "回话.json", dict(种子=salt, 状态="没结论", 末因=why))
            if exclude is not None and all("格" in r for r in q["过界带"]):
                break
            continue
        output(work / "回话.json", dict(种子=salt, 状态="摆出"))
        break
    r = dict(
        状态="摆出" if s else "没结论",
        CP="构造零步" if s else "搜索未成",
        框=q["框"],
        记录=str(d.relative_to(root)),
        总秒=round(monotonic() - start, 3),
        尝试=attempt,
        时限=seconds,
        种子=seed,
    )
    if s:
        r.update(上界=cost(s), 成功尝试=work.name)
        for filename in ("候选.json", "sealed.json"):
            copyfile(work / filename, d / filename)
        output(d / "见证.json", s)
    else:
        r["末因"] = why
    output(d / "结果.json", r)
    if s and (exclude is None or not marker.exists()):
        output(marker, r)
    record(
        log,
        dict(叶=k, 框=q["框"], 结果=r["状态"], 复用=False, 记录=r["记录"], 阶段="搜图"),
    )
    return r, s
