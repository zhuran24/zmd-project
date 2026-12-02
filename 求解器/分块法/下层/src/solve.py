import argparse, json, math, os, re, signal, subprocess, sys, tempfile, time
from collections import Counter
from pathlib import Path
from common import *
from problem import validate, precheck, core_bound, core_options

NOW = time.monotonic
DIRECT = "能直接判定摆不下"
TIMEOUT = "限时没摆出"


def atomic(path, value):
    tmp = path.with_suffix(".writing")
    write(tmp, value)
    tmp.replace(path)


def worker(p, free, deadline, seed, work, search):
    from placement import positions
    from network import network, save_state, solution
    from certify import certify

    start = NOW()
    n = steps = rejects = 0
    reason = None
    fixture_issue = None

    def stats():
        return {
            "尝试次数": n,
            "搜索迭代": steps,
            "候选被拒数": rejects,
            "末次原因": reason,
            **({"封口困难": fixture_issue} if fixture_issue else {}),
        }

    while NOW() < deadline:
        n += 1
        atomic(work / "stats.json", stats())

        rect = p["框"]
        x, y, w, h = rect
        try:
            units, nets, fixed = network(p, free, seed, seed % 2)
            positions(
                {"plot": [x, y, x + w - 1, y + h - 1]},
                units,
                nets,
                fixed,
                seed,
                min(0.8, max(0.01, deadline - NOW())),
            )
        except SearchMiss as e:
            reason = str(e)
            seed += 101
            continue
        mats = save_state(search / "start", p, units, nets)
        best = search / "fit.best.state"
        best.unlink(missing_ok=True)
        budget = min(
            max(0, deadline - NOW() - 0.06), max(0.1, min(15.0, (deadline - start) * 0.45))
        )
        if not budget:
            break
        env = dict(os.environ, REAL_REPAIR="1")
        run = subprocess.run(
            [
                Path(os.environ["LOWER_BUILD_DIR"]) / "bin/router",
                search / "start",
                search / "fit",
                str(seed),
                str(budget),
                "8",
                str(min(1.2, budget / 2)),
                "0",
                "0",
                "fit",
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            env=env,
        )
        log = run.stderr.decode()
        if run.returncode:
            raise RuntimeError(f"原生搜索器退出 {run.returncode} {log[-400:]}")
        match = re.search(r"ITERATIONS (\d+) FEASIBLE (\d+)", log)
        if not match:
            raise RuntimeError("原生搜索器缺少结算字段")
        steps += int(match[1])
        if int(match[2]) and best.exists():
            try:
                bodies, paths = solution(best, p, units, mats)
                witness = certify(p, free, bodies, paths, work, deadline - NOW(), seed)
            except FixtureFailure as e:
                fixture_issue = reason = str(e)
                rejects += 1
            except InvalidCandidate as e:
                reason = str(e)
                rejects += 1
            except subprocess.TimeoutExpired:
                reason = "正式零步组装尚未返回"
                break
            else:
                atomic(work / "phase.json", dict(成功=True, **stats(), 见证=witness))
                return
        else:
            reason = (
                log.split("last state:")[-1].strip() if "last state:" in log else "没有完整候选"
            )
        seed += 101
        atomic(work / "stats.json", stats())
    result = dict(成功=False, 判定=TIMEOUT, **stats())
    if fixture_issue:
        result["封口困难"] = fixture_issue
    atomic(work / "phase.json", result)


def phase(p, free, end, seed, work, search):
    t = NOW()
    name = "放口" if free else "定口"
    work.mkdir()
    search.mkdir()
    stat = dict(阶段=name, 尝试次数=0, 搜索迭代=0)
    if why := precheck(p, free):
        return dict(stat, 成功=False, 判定=DIRECT, 证据=why, 秒=round(NOW() - t, 6))
    if end - NOW() <= 0.002:
        return dict(
            stat,
            成功=False,
            判定=TIMEOUT,
            末次原因="剩余预算不足以启动子进程",
            秒=round(NOW() - t, 6),
        )
    write(work / "p.json", p)
    proc = subprocess.Popen(
        [
            sys.executable,
            "-B",
            __file__,
            "--worker",
            work,
            "1" if free else "0",
            str(end),
            str(seed),
            search,
        ],
        start_new_session=True,
    )
    try:
        rc = proc.wait(timeout=max(0, end - NOW()))
    except subprocess.TimeoutExpired:
        os.killpg(proc.pid, signal.SIGKILL)
        proc.wait()
        rc = None
    finally:
        if proc.poll() is None:
            os.killpg(proc.pid, signal.SIGKILL)
            proc.wait()
    if rc not in (None, 0):
        raise RuntimeError("求解进程异常，未生成割")
    if (work / "phase.json").is_file():
        stat.update(read(work / "phase.json"))
    else:
        if (work / "stats.json").is_file():
            stat.update(read(work / "stats.json"))
        stat.update(成功=False, 判定=TIMEOUT)
    stat["秒"] = round(NOW() - t, 6)
    return stat


def wide(p):
    edges = Counter((r["边"], r["货"]) for r in p["过界带"])
    return {
        "宽至多": p["框"][2],
        "高至多": p["框"][3],
        "规格至少": p["规格"],
        "各边各货带数至少": [{"边": s, "货": i, "数": n} for (s, i), n in sorted(edges.items())],
        "墙口至少": sum(r["数"] for r in p.get("墙口", [])),
        "核心至少": int("核心" in p),
        "空地至少": int("空地" in p),
        "成品箱至少": len(p.get("成品箱", [])),
    }


def solve(p, seconds, seed, mode, work, search):
    start = NOW()
    end = start + seconds
    validate(p)
    phases = []
    options = core_options(p)
    core = p.get("核心")
    if (
        core
        and rect_cells([*core["位置"], 9, 9]) <= rect_cells(p["框"])
        and all(core_bound(p, o) for o in options)
    ):
        phases.append(
            {
                "阶段": "核心几何预检",
                "尝试次数": 0,
                "搜索迭代": 0,
                "成功": False,
                "判定": DIRECT,
                "秒": round(NOW() - start, 6),
            }
        )
        result = {
            "状态": "核心引矿割",
            "判定": DIRECT,
            "割": {
                "框": p["框"],
                "核心": p["核心"],
                "过界带": p["过界带"],
                "各朝向证据": [
                    {"轴": axis, "分面": feeds, "瓶颈": core_bound(p, (axis, feeds))}
                    for axis, feeds in options
                ],
            },
        }
    else:
        first_free = mode == "free"
        split = mode != "free"
        t = phase(
            p,
            first_free,
            start + seconds * 0.53 if split else end,
            seed,
            work / "one",
            search / "one",
        )
        phases.append(t)
        if not t["成功"] and split:
            t = phase(p, True, end, seed + 1, work / "two", search / "two")
            phases.append(t)
        if t["成功"]:
            witness = t.pop("见证")
            matches = all(
                v.get("格", r["格"]) == r["格"]
                for v, r in zip(p["过界带"], witness["实际格位"], strict=True)
            )
            if len(phases) == 2 and not matches:
                result = {
                    "状态": "口位割",
                    "判定": phases[0]["判定"],
                    "割": {"精确题目": p},
                    "放口见证": witness,
                    "实际格位": witness["实际格位"],
                }
            else:
                result = {"状态": "摆通", **witness}
        else:
            result = {"状态": "宽割", "判定": t["判定"], "割": wide(p)}
    result.update(
        阶段=phases,
        尝试次数=sum(r["尝试次数"] for r in phases),
        总秒=round(NOW() - start, 6),
        时限秒=seconds,
        种子=seed,
    )
    return result


def main():
    if sys.argv[1:2] == ["--worker"]:
        _, _, d, free, end, seed, search = sys.argv
        d = Path(d)
        worker(read(d / "p.json"), free == "1", float(end), int(seed), d, Path(search))
        return
    ap = argparse.ArgumentParser()
    ap.add_argument("problem", type=Path)
    ap.add_argument("out", type=Path)
    ap.add_argument("--seconds", type=float, default=30)
    ap.add_argument("--seed", type=int, default=17)
    ap.add_argument("--mode", choices=["auto", "fixed", "free"], default="auto")
    a = ap.parse_args()
    if not math.isfinite(a.seconds) or a.seconds <= 0 or not 0 <= a.seed < 2**31:
        ap.error("时限须为正数，种子为非负 31 位整数")
    if a.out.resolve() == a.problem.resolve():
        ap.error("题目和结果必须用不同文件")
    with tempfile.TemporaryDirectory(
        prefix="block-", dir=os.environ["LOWER_RUN_DIR"]
    ) as d, tempfile.TemporaryDirectory(
        prefix="route-", dir=Path(os.environ["LOWER_RUN_DIR"]) / "search"
    ) as search:
        r = solve(read(a.problem), a.seconds, a.seed, a.mode, Path(d), Path(search))
        output(a.out, r)
        print(json.dumps({k: r[k] for k in ("状态", "尝试次数", "总秒")}, ensure_ascii=False))


if __name__ == "__main__":
    main()
