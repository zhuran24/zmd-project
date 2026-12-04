#!/usr/bin/env python3
import argparse
import fcntl
import hashlib
import json
import math
import sys
from pathlib import Path
from time import monotonic

sys.dont_write_bytecode = True
from geometry import Instance, FixedBlock, SIZES, rect_cells
from feedback import separate, geometry_certificate, missing_ports
from exact import decode
from seal import certify_exact
from config import external_work, read, output
from stage import FirstStep, timed_solve
from model import Block


def extract_geometry(witness, inst):
    # A witness is an optional external positive control; only read manufacturing and pole poses.
    from common import SIDES

    poses = []
    for piece in witness["施工清单"]["施工"]:
        kind = piece["种类"]
        if kind[0] == "制造":
            spec = piece["名"].split("/")[-1].split("@")[0].split(".")[0]
            if spec not in inst.roles:
                raise ValueError("提示的规格角色不明确")
            poses.append((spec, *piece["位置"], SIDES.index(kind[2])))
    poles = tuple(
        tuple(u["位置"])
        for u in witness["施工清单"]["施工"]
        if u["种类"][0] == "供电桩"
    )
    from collections import Counter

    if Counter(p[0] for p in poses) != Counter(
        {k: v[0] for k, v in inst.roles.items()}
    ):
        raise ValueError("指定几何的规格数与题目不符")
    rects = [inst.rect(p) for p in poses] + [(x, y, 2, 2) for x, y in poles]
    occupied = {c for r in rects for c in rect_cells(r)}
    if not occupied <= inst.cells or len(occupied) != sum(r[2] * r[3] for r in rects):
        raise ValueError("指定几何存在重叠或出框")
    return tuple(poses), poles


def write_reply(work, p, res):
    digest = hashlib.sha256(
        json.dumps(
            p, sort_keys=True, ensure_ascii=False, separators=(",", ":")
        ).encode()
    ).hexdigest()
    reply = {
        "结论": res["status"],
        "题目": "problem.json",
        "契约SHA256": digest,
        "轮数": res["rounds"],
    }
    if res["status"] == "证出摆不出":
        reply["证明"] = {
            "范围": "本题原框、规格和边口，框内供电，只用带与桥，逐口点对点配平",
            "终止条件": "完整第一步在全部已证回话下无解",
            "逐轮证据": "rounds.jsonl",
        }
        if (work / "first.jsonl").exists():
            reply["证明"]["第一步内部记录"] = "first.jsonl"
        if res.get("scan_nodes"):
            reply["证明"]["逐格节点数"] = res["scan_nodes"]
    elif res["status"] == "摆出":
        reply.update(见证="witness.json", 正式零步输入="sealed.json")
    else:
        reply.update(停处=res["stall"], 可排除整题=False)
    output(work / "给上层.json", reply)


def run(args):
    work = external_work(args.work)
    work.mkdir(parents=True, exist_ok=True)
    log = work / "rounds.jsonl"
    if (
        log.exists()
        or (work / "first.jsonl").exists()
        or (work / "result.json").exists()
    ):
        raise ValueError("此目录已有本轮记录，请换一个新的运行目录")
    p = read(args.problem)
    output(work / "problem.json", p)
    start = monotonic()
    end = start + args.seconds
    inst = Instance(p, args.tier)
    if args.auto:
        area = sum(
            n * SIZES[f["kind"]][0] * SIZES[f["kind"]][1]
            for n, _, _, f in inst.roles.values()
        )
        if p["框"][2] <= 63 and 3 * p["框"][2] * p["框"][3] < 4 * area:
            args.scan_pack = args.bin_dir / "packscan"
        else:
            args.proposer = args.bin_dir / "propose"
            args.enhanced = True
            args.probe_seconds = 2 if sum(p["规格"].values()) <= 12 else 3
    if args.proposer and (
        not inst.roles
        or min(p["框"][2:]) < 2
        or any(
            not any(a <= p["框"][2] and b <= p["框"][3] for a, b in (dims, dims[::-1]))
            for dims in [SIZES[f["kind"]] for _, _, _, f in inst.roles.values()]
        )
    ):
        args.proposer = None
    for binary in (args.proposer, args.scan_pack):
        if binary and not binary.is_file():
            raise ValueError(
                f"缺少候选或枚举程序 {binary.name}，请先运行 bench.py 编译"
            )
    output(
        work / "settings.json",
        dict(
            tier=args.tier,
            workers=args.workers,
            seconds=args.seconds,
            packing=(
                "逐格"
                if args.scan_pack
                else ("全域姿势" if args.flat else "CP无名装箱")
            ),
            proposer=bool(args.proposer),
            enhanced=args.enhanced,
            probe_seconds=args.probe_seconds,
            known_geometry=bool(args.geometry),
            study=args.study,
            lift_all=args.lift_all,
        ),
    )
    warm = extract_geometry(read(args.geometry), inst) if args.geometry else None
    first = FirstStep(
        inst,
        args.workers,
        args.proposer,
        warm,
        args.probe_seconds,
        args.scan_pack,
        args.enhanced,
        args.flat,
    )
    tried_global = False
    state = "到时限"
    stall = "第一步"
    r = 0

    def record(data):
        data["elapsed"] = round(monotonic() - start, 4)
        with log.open("a") as f:
            print(json.dumps(data, ensure_ascii=False), file=f)

    while monotonic() < end:
        r += 1
        t = monotonic()
        calls = []

        def trace(source, st, sec, variables):
            calls.append(dict(source=source, status=st, cp=sec, variables=variables))
            entry = dict(round=r, **calls[-1])
            if source == "全域逐格装箱":
                entry["nodes"] = first.native_nodes
                if st == "FEASIBLE":
                    entry["rects"] = first.rects
            with (work / "first.jsonl").open("a") as f:
                print(json.dumps(entry, ensure_ascii=False), file=f)

        status, geom = first.next(end, trace)
        row = dict(
            round=r,
            first=status,
            first_cp=round(sum(v["cp"] for v in calls), 4),
            first_s=round(monotonic() - t, 4),
            first_calls=len(calls),
            source=first.source,
        )
        if status in ("INFEASIBLE", "UNKNOWN"):
            record(row)
            if status == "INFEASIBLE":
                state, stall = "证出摆不出", "第一步证毕"
            else:
                stall = "第一步"
            break
        row["geometry"] = geom
        t = monotonic()
        b = FixedBlock(inst, *geom)
        s, status, seconds = timed_solve(b.m, end, args.workers)
        row.update(
            second=status,
            second_cp=seconds,
            second_s=round(monotonic() - t, 4),
            second_vars=len(b.m.proto.variables),
        )
        if status in ("FEASIBLE", "OPTIMAL"):
            t = monotonic()
            bodies, nets, removed = decode(b, s)
            output(work / "candidate.json", dict(bodies=bodies, nets=nets))
            import signal

            def timed_out(*_):
                raise TimeoutError("验收总时限")

            old = signal.signal(signal.SIGALRM, timed_out)
            try:
                if monotonic() >= end:
                    raise TimeoutError("验收总时限")
                signal.setitimer(signal.ITIMER_REAL, end - monotonic())
                witness = certify_exact(p, bodies, nets, work)
            except TimeoutError:
                row.update(seal_s=round(monotonic() - t, 4), seal_timeout=True)
                stall = "封口验收"
                record(row)
                break
            finally:
                signal.setitimer(signal.ITIMER_REAL, 0)
                signal.signal(signal.SIGALRM, old)
            output(work / "witness.json", witness)
            row.update(seal_s=round(monotonic() - t, 4), removed_axes=removed)
            state, stall = "摆出", "验收通过"
        elif status == "UNKNOWN":
            stall = "第二步"
        else:
            t = monotonic()
            cuts = missing_ports(inst, geom) if args.study or args.tier < 4 else []
            if not cuts:
                cuts = separate(inst, geom, end)
                if args.study or args.tier < 4:
                    cuts = [geometry_certificate(inst, geom, c) for c in cuts]
            if not cuts and monotonic() < end:
                # Remove all pole obstacles and relax power. An UNSAT here covers every pole set.
                relaxed = FixedBlock(inst, geom[0], (), ignore_power=True)
                _, pst, psec = timed_solve(
                    relaxed.m, min(end, monotonic() + 2), args.workers
                )
                row["pole_relax"] = dict(status=pst, cp=psec)
                cuts = [
                    dict(
                        poses=geom[0],
                        poles=() if pst == "INFEASIBLE" else geom[1],
                        kind="机身" if pst == "INFEASIBLE" else "机身与指定桩",
                    )
                ]
            if not cuts:
                cuts = [dict(poses=geom[0], poles=geom[1], kind="机身与指定桩")]
            if (
                args.lift_all
                and first.n <= 12
                and r >= 3
                and not tried_global
                and monotonic() + 10 < end
            ):
                # Test whether every pose can be released in one proof. Account for joint CP explicitly.
                tried_global = True
                joint = Block(p, False)
                _, gst, gsec = timed_solve(
                    joint.m,
                    min(end, monotonic() + (60 if first.n <= 8 else 120)),
                    args.workers,
                )
                row["all_free"] = dict(status=gst, cp=gsec)
                if gst == "INFEASIBLE":
                    cuts.append({"global": True})
            first.learn(cuts)
            row.update(feedback=cuts, feedback_s=round(monotonic() - t, 4))
            stall = "回话后继续"
        record(row)
        if status != "INFEASIBLE":
            break
    if first.scanner:
        first.scanner.close()
    result = dict(
        scan_nodes=first.native_nodes,
        status=state,
        rounds=r,
        seconds=round(monotonic() - start, 4),
        stall=stall,
        tier=args.tier,
        study=args.study,
        lift_all=args.lift_all,
        workers=args.workers,
        budget=args.seconds,
        witness_geometry=bool(args.geometry),
    )
    output(work / "result.json", result)
    write_reply(work, p, result)
    print(json.dumps(result, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("problem", type=Path)
    ap.add_argument("work", type=Path)
    ap.add_argument("--seconds", type=float, default=600)
    ap.add_argument("--workers", type=int, default=1)
    ap.add_argument("--geometry", type=Path, help="阳性对照：只取已知见证的机身、桩")
    ap.add_argument("--proposer", type=Path, help="几何候选器可执行文件")
    ap.add_argument("--probe-seconds", type=float, default=0.8)
    ap.add_argument("--tier", type=int, choices=(1, 2, 3, 4), default=4)
    ap.add_argument(
        "--study", action="store_true", help="各档同用裸装箱搜索与几何分隔回话"
    )
    ap.add_argument(
        "--lift-all", action="store_true", help="小题第三次失败后试一次全放开的联合证明"
    )
    ap.add_argument("--scan-pack", type=Path, help="用逐格矩形枚举器代替装箱 CP")
    ap.add_argument(
        "--enhanced",
        action="store_true",
        help="候选评分使用同标签一对一距离匹配，尝试原位和邻域修补",
    )
    ap.add_argument(
        "--flat", action="store_true", help="每轮在全部姿势上一次求完第一步"
    )
    ap.add_argument(
        "--auto", action="store_true", help="按机身占地倍率选择主测的第一步"
    )
    ap.add_argument(
        "--bin-dir", type=Path, default=Path.home() / "zmd-work/runs/先摆后连"
    )
    args = ap.parse_args()
    if args.auto and (
        args.flat
        or args.proposer
        or args.scan_pack
        or args.study
        or args.geometry
        or args.enhanced
        or args.tier != 4
    ):
        ap.error("--auto 已包含主测策略；请单独使用")
    if args.flat and (args.proposer or args.scan_pack or args.geometry):
        ap.error("--flat 为独立的全域入口，不能搭配候选或指定几何")
    if args.enhanced and not args.proposer:
        ap.error("--enhanced 需要 --proposer")
    if (args.study or args.tier < 4) and args.proposer:
        ap.error("分档测量固定使用无布线评分的装箱发生器，不能搭配 --proposer")
    if (
        args.workers < 1
        or not math.isfinite(args.seconds)
        or args.seconds <= 0
        or not math.isfinite(args.probe_seconds)
        or args.probe_seconds <= 0
    ):
        ap.error("线程和总时限须为正数")
    directory = external_work(args.work)
    directory.mkdir(parents=True, exist_ok=True)
    with (directory / ".run.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            ap.error("这个运行目录已有进程在求解")
        run(args)
