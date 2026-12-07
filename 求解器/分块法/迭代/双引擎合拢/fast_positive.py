"""三个互斥单核摆块。调用方只收到摆通见证，其余结果随临时目录销毁。"""

from collections import defaultdict, deque
from pathlib import Path
from tempfile import TemporaryDirectory
import os
import signal
import subprocess
from time import monotonic, sleep
from common_u import HERE, RUN, SIDES, step, accepted_segments, output, read, pole_coords


def pin_question(q, seg):
    ports = [dict(p) for p in q["过界带"]]
    groups = defaultdict(deque)
    for i, p in enumerate(ports):
        groups[p["边"], p["向"], p["货"], p["速"]].append(i)
    for s in seg:
        indices = groups[s["side"], s["io"], s["item"], s["rate"]]
        for _ in range(s["n"]):
            idx = indices.popleft()
            if len(s["slots"]) == s["n"] == 1:
                ports[idx]["格"] = s["slots"][0]
    if any(groups.values()):
        raise ValueError("错列配额与原合同不等量")
    return dict(q, 过界带=ports)


def candidate(q, seen):
    # Reconstruct the common certify() input entirely from the published witness.
    # Its route endpoints use the actual named pieces, including virtual core ports.
    doc = seen["施工清单"]
    pointers = {op[1]: op[-1] for op in doc["开局"] if op[0] == "指向"}
    bodies, ids = [], {}

    def add(full, kind, pos, d=0, **kw):
        ids[full] = len(bodies)
        bodies.append(dict(name=full.rsplit("/", 1)[-1], kind=kind,
                           x=pos[0], y=pos[1], active=True, d=d, **kw))
        return ids[full]

    core = None
    for obj in doc["施工"]:
        if "名" not in obj:
            continue
        full, k, pos = obj["名"], obj["种类"], obj["位置"]
        kind = k[0]
        if kind == "制造":
            spec = full.rsplit("/", 1)[-1].rsplit(".", 1)[0]
            i = add(full, k[1], pos, SIDES.index(k[2]), spec=spec)
            bodies[i]["name"] = f"{spec}@{pos[0]},{pos[1]}"
        elif kind == "协议核心":
            core = full
            add(full, kind, pos, axis=k[1])
        elif kind == "仓库取货口":
            add(full, kind, pos, SIDES.index(k[1]), item=pointers[full])
        elif kind == "协议储存箱":
            add(full, kind, pos, SIDES.index(k[1]), box=int(full.rsplit("箱", 1)[1]))
        elif kind == "分流器":
            add(full, kind, pos, (SIDES.index(k[1]) + 2) % 4)
        else:
            add(full, kind, pos, SIDES.index(k[1]) if len(k) > 1 else 0)
    for p in seen["实际格位"]:
        d = SIDES.index(p["边"])
        add(p["名"], "边口", step(p["位置"], d), d, pin=p["线"], virtual=True)
    nets = []
    for row in seen["线路"]:
        path = list(map(tuple, row["路径"]))
        ends = []
        for out, full, pos, peer in ((True, row["从"], path[0], path[1]),
                                     (False, row["到"], path[-1], path[-2])):
            if full == core:
                d = next(i for i in range(4) if step(pos, i) == peer)
                offset = pos[d % 2] - q["核心"]["位置"][d % 2]
                idx = add(f"{full}/{SIDES[d]}{offset}", "核口", pos, d,
                          side=SIDES[d], offset=offset, output=out, item=row["货"])
            else:
                idx = ids[full]
            ends.append(idx)
        nets.append((*ends, row["货"], row["速"], path))
    return bodies, nets


def stop_tree(proc):
    # The lower CLI gives its phase worker a new POSIX session. Stopping only
    # the CLI's process group would leave that worker and its native router alive.
    def stop(pid):
        task = Path(f"/proc/{pid}/task/{pid}")
        try:
            os.kill(pid, signal.SIGSTOP)
            while True:
                state = (task / "stat").read_text().rsplit(")", 1)[1].split()[0]
                if state in ("T", "t", "Z", "X"):
                    break
                sleep(0.001)
            for child in (task / "children").read_text().split():
                stop(int(child))
            os.kill(pid, signal.SIGKILL)
        except (ProcessLookupError, FileNotFoundError):
            pass
    if proc.poll() is None:
        stop(proc.pid)
    proc.wait()


def search(q, seg, req, end, seed, align):
    cpus = sorted(os.sched_getaffinity(0))
    seconds = min(2.0 if align else 1.8, end - monotonic())
    if seconds < 0.10:
        return None
    exe = HERE.parents[1] / "下层/摆块"
    with TemporaryDirectory(dir=os.environ["TMPDIR"]) as temp:
        tmp = Path(temp)
        source = tmp / "题.json"
        output(source, pin_question(q, seg) if align else q)
        jobs = {}
        hint = None
        try:
            for i, cpu in enumerate(cpus[:3]):
                path = tmp / f"种子{i}.json"
                proc = subprocess.Popen(
                    ["taskset", "-c", str(cpu), exe, source, path, "--mode",
                     "auto" if align else "free", "--seconds", str(seconds),
                     "--seed", str(seed + (0, 103, 251)[i])],
                    env=dict(os.environ, LOWER_RUN_DIR=str(tmp / str(i)),
                             LOWER_BUILD_DIR=str(RUN / "构建/下层"), ZMD_LIMIT=str(HERE / "同域执行")),
                    stdout=subprocess.DEVNULL)
                jobs[proc] = path
            while jobs and monotonic() < end:
                for proc, path in list(jobs.items()):
                    code = proc.poll()
                    if code is None:
                        continue
                    del jobs[proc]
                    if code:
                        continue
                    result = read(path)
                    if result["状态"] != "摆通":
                        continue
                    witness = {k: result[k] for k in ("施工清单", "线路", "实际格位")}
                    witness["新立桩"] = [list(p) for p in pole_coords(witness)]
                    if accepted_segments(q, seg, witness) and set(map(tuple, req)) <= set(pole_coords(witness)):
                        return witness
                    hint = witness
                if jobs:
                    sleep(0.012)
            return hint
        finally:
            for proc in jobs:
                stop_tree(proc)
