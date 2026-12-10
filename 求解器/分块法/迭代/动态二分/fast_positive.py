"""三个互斥单核摆块。调用方只收到摆通见证，其余结果随临时目录销毁。"""

from collections import defaultdict, deque
from pathlib import Path
from tempfile import TemporaryDirectory
import os
from random import Random
import signal
import subprocess
from time import monotonic, sleep
from common_u import HERE, RUN, SIDES, step, accepted_segments, output, read, pole_coords, digest, edge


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


def guided_question(q, seg, seed, spaced):
    """二分匹配允许较窄子段抢回被宽段先选的格。整面带也预留容量。"""
    from split_u import side_slots
    rng = Random(seed)
    groups = defaultdict(deque)
    ports = [dict(p) for p in q["过界带"]]
    for i, p in enumerate(ports):
        groups[p["边"], p["向"], p["货"], p["速"]].append(i)
    choices, restrict = {}, set()
    for r in seg:
        side = r["side"]
        full = q["框"][2 + SIDES.index(side) % 2]
        slots = sorted(side_slots(q, side, r["slots"]))
        for j in range(r["n"]):
            i = groups[side, r["io"], r["item"], r["rate"]].popleft()
            options = slots.copy()
            rng.shuffle(options)
            if spaced:
                centre = (j + 0.5) * len(slots) / r["n"] - 0.5
                options.sort(key=lambda t: abs(slots.index(t) - centre))
            if "格" in ports[i]:
                options = [t for t in options if t == ports[i]["格"]]
            choices[i] = [(side, t) for t in options]
            if len(r["slots"]) < full:
                restrict.add(i)
    assigned = {}
    def place(i, visited):
        for slot in choices[i]:
            if slot in visited:
                continue
            visited.add(slot)
            if slot not in assigned or place(assigned[slot], visited):
                assigned[slot] = i
                return True
        return False
    if not all(place(i, set()) for i in sorted(choices, key=lambda i: len(choices[i]))):
        return q
    for (_, t), i in assigned.items():
        if i in restrict:
            ports[i]["格"] = t
    return dict(q, 过界带=ports)


def port_key(witness):
    return tuple(sorted((p["边"], p["向"], p["货"], p["速"], p["格"])
                        for p in witness["实际格位"]))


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
            spec = full.rsplit("/", 1)[-1].split("@")[0].rsplit(".", 1)[0].removesuffix("双口")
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
    seconds = min(2.0 if align else 1.6, end - monotonic())
    if seconds < 0.10:
        return [], None
    exe = HERE.parents[1] / "下层/摆块"
    with TemporaryDirectory(dir=os.environ["TMPDIR"]) as temp:
        tmp = Path(temp)
        partial = any(len(r["slots"]) < q["框"][2 + SIDES.index(r["side"]) % 2] for r in seg)
        found = {}
        stop_at = min(end, monotonic() + seconds)
        jobs = {}
        hint = None
        try:
            for i, cpu in enumerate(cpus[:3]):
                source = tmp / f"题{i}.json"
                mode, question = "free", q
                if align:
                    mode, question = "fixed", pin_question(q, seg)
                elif partial and i < 2:
                    mode, question = "auto", guided_question(q, seg, seed + i, i == 0)
                output(source, question)
                path = tmp / f"种子{i}.json"
                proc = subprocess.Popen(
                    ["taskset", "-c", str(cpu), exe, source, path, "--mode",
                     mode, "--seconds", str(seconds),
                     "--seed", str(seed + (0, 103, 251)[i])],
                    env=dict(os.environ, LOWER_RUN_DIR=str(tmp / str(i)),
                             LOWER_BUILD_DIR=str(RUN / "构建/下层"), ZMD_LIMIT=str(HERE / "同域执行")),
                    stdout=subprocess.DEVNULL)
                jobs[proc] = path
            while jobs and monotonic() < stop_at:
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
                        found.setdefault(port_key(witness), witness)
                        stop_at = min(stop_at, monotonic() + 0.10)
                    else:
                        hint = witness
                if jobs:
                    sleep(0.012)
            return list(found.values()), hint
        finally:
            for proc in jobs:
                stop_tree(proc)


def raw_search(q, seg, donors, end, seed):
    """三组冷摆位，共用墙钟；每个子进程只看真实邻桩及本叶的接缝段。"""
    import sys
    cpus = sorted(os.sched_getaffinity(0))[:3]
    jobs = []
    with TemporaryDirectory(dir=os.environ["TMPDIR"]) as temp:
        try:
            for i, cpu in enumerate(cpus):
                folder = Path(temp) / str(i)
                folder.mkdir()
                question = guided_question(q, seg, seed+i, i == 0) if i < 2 else pin_question(q, seg)
                output(folder/"合同", question)
                donor_text = " ".join(f'{x-q["框"][0]} {y-q["框"][1]}' for x,y in donors)
                jobs.append((folder,subprocess.Popen(["taskset","-c",str(cpu),sys.executable,
                    "-B",HERE/"native_worker.py",folder,str(seed+103*i),str(end)],
                    env=dict(os.environ,ZMD_DONORS=donor_text),start_new_session=True)))
            while jobs and monotonic() < end:
                for folder, proc in list(jobs):
                    if proc.poll() is None:
                        continue
                    jobs.remove((folder,proc))
                    if (folder/"candidate").exists():
                        bodies, nets = read(folder/"candidate")
                        yield bodies, [(a,b,it,rate,list(map(tuple,path))) for a,b,it,rate,path in nets]
                if jobs:
                    sleep(.008)
        finally:
            for _, proc in jobs:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                proc.wait()
