"""只读已结束的流水，独立核账、重放根图，按叶合同、根轮和试验三层汇总。"""

import argparse
from collections import Counter, defaultdict
import csv
import json
from pathlib import Path
from statistics import median
import subprocess
import sys
from types import SimpleNamespace

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from audit import audit_plan, save_audit, tally_cuts
from schedule import jobs, name
from common import SIM
from contracts import (
    area_account,
    external_work,
    key,
    normalized,
    output,
    read,
    shape_counts,
    rect_cells,
    edge,
    step,
    SIDES,
)
from guide import features
from policy import choose
from pin_audit import verify_pins

A, B, C = "放格证否", "放格可行且选格证否", "定格摆出"
D, E, F, G = "放格可行待同伴或未定", "放格未定而固定证否", "放格未定或未调用", "错误"
CATEGORIES = (A, B, C, D, E, F, G)


def lines(path):
    with path.open() as f:
        for line in f:
            yield json.loads(line)


def h2_reject(q):
    w, h = q["框"][2:]
    n3, n5, n64 = shape_counts(q)
    boxes = len(q.get("成品箱", []))
    power = int(bool(n3 + n5 + n64 + boxes))
    for a in range(1, 7):
        for b in range(1, 7):
            need = (
                (n3 + boxes) * (3 // a) * (3 // b)
                + n5 * (5 // a) * (5 // b)
                + n64 * min((6 // a) * (4 // b), (4 // a) * (6 // b))
                + power * (2 // a) * (2 // b)
            )
            if need > (w // a) * (h // b):
                return True
    return False


def route_book(children):
    owners = {pos: i for i, q in enumerate(children) for pos in rect_cells(q["框"])}
    routes = Counter()
    for i, q in enumerate(children):
        for r in q["过界带"]:
            side = r["边"]
            pos = step(edge(q["框"], side, r["格"]), SIDES.index(side))
            routes[i, owners.get(pos), side, r["向"], r["货"], r["速"]] += 1
    return routes


def signature(work, folder):
    kids = read(folder / "分法.json")
    rows = read(folder / "轮账.json")["子块"]
    owners = {p: tuple(q["框"]) for q in kids for p in rect_cells(q["框"])}
    coarse, fixed = [], []
    for q, r in sorted(zip(kids, rows), key=lambda qr: qr[0]["框"]):
        routes = []
        for a in q["过界带"]:
            side = a["边"]
            pos = step(edge(q["框"], side, a["格"]), SIDES.index(side))
            routes.append([owners.get(pos, ()), side, a["向"], a["货"], a["速"]])
        l, f = ("", "")
        if r["范围"] == "拼接":
            l, f = signature(work, work / r["文件"])
        coarse.append([normalized(q, True), sorted(routes), l])
        fixed.append([normalized(q), f])
    return key(coarse), key(fixed)


def root_proof(work, result):
    if result["状态"] != "摆出":
        return None
    folder = work / result["文件"]
    with (work / "根零步重放.json").open("w") as f:
        subprocess.run(
            [SIM, folder / "封口.json", "--走", "0"], stdout=f, check=True, timeout=120
        )
    assert read(work / "根零步重放.json") == read(folder / "零步.json")
    p = read(work / "输入.json")
    doc = read(work / "摆法.json")
    assert read(folder / "拼接见证.json")["施工清单"] == doc
    return dict(
        轮=int(folder.name),
        面积=area_account(p, doc),
        分法号=signature(work, folder),
        封口=str((folder / "封口.json").relative_to(work)),
        复放="根零步重放.json",
    )


def summarize(job, work):
    case, u, c, seed, h2 = job
    a = SimpleNamespace(**read(work / "参数.json"))
    assert (a.case, a.seed, a.workers, a.budget) == (case, seed, 4, 900)
    assert (
        getattr(a, "guide", "U0"),
        getattr(a, "coord", "C0"),
        getattr(a, "h2", False),
    ) == (u, c, h2)
    assert (
        a.upper_seconds,
        a.upper_budget,
        a.inner_rounds,
        a.phase_cap,
        a.fast_seconds,
        a.policy,
    ) == (5, 12, 2, None, 0, "measured")
    if not (work / "核账.json").exists():
        save_audit(work)
    ledger = read(work / "核账.json")
    r = read(work / "结果.json")
    rounds = list(lines(work / "逐轮明细.jsonl"))
    if c == "C1":
        conflicts = verify_pins(work, rounds)
        output(
            work / "初选与结算硬回话核对.json",
            dict(分法数=len(rounds), 命中既有格位硬回话=conflicts),
        )
        if conflicts:
            raise ValueError(f"{work.name} 出现已受硬回话禁止的接口，详见批次核对文件")

    phases, coord = defaultdict(dict), {}
    roots = {}
    probes = Counter()
    cache = Counter()
    calls = Counter()
    first_root = {}
    rootno = None
    for e in lines(work / "逐轮.jsonl"):
        k = e["事件"]
        node = e.get("节点")
        if c == "C1" and k == "运输下界":
            assert e["范围"] == "定边"
        if k == "分法":
            if e["层"] == 0:
                rootno = e["轮"]
            roots[node, e["轮"]] = rootno
        elif k == "精确块":
            phases[node][e["阶段"]] = e["状态"]
            calls[e["阶段"], e["状态"]] += int(not e["缓存"])
            cache["精确"] += int(e["缓存"])
            initial = first_root.setdefault(e["题号"], rootno)
            cache["跨根轮精确"] += int(e["缓存"] and initial != rootno)
        elif k == "协商结算":
            coord[node, e["轮"], e["序"]] = e
        elif k == "协商试题" and e["阶段"] != "放格":
            probes[e["状态"]] += 1
        elif k == "中间层缓存":
            cache["中间"] += 1
        elif k == "协商本轮复用":
            cache["协商"] += 1
    totals = Counter()
    root_cross, root_slack = [], []
    root_gate = Counter()
    by_round = defaultdict(Counter)
    children_rows = []
    replayed_cuts, extra_hits, cuts = 0, 0, 0
    for rd in rounds:
        node, turn = rd["节点"], rd["轮"]
        if c == "C1":
            folder = work / "节点" / str(node)
            initial = read(folder / str(turn) / "上层原格.json")
            audit_plan(read(folder / "父题.json"), initial, False)
            assert list(map(lambda q: normalized(q, True), initial)) == [
                normalized(q, True) for q in rd["子题"]
            ]
            assert route_book(initial) == route_book(rd["子题"])
        rc = Counter()
        if rd["层"] == 0 and c == "C1":
            sibling = [coord[node, turn, i] for i in range(len(rd["子题"]))]
            if all(e["放格"] == "摆出" for e in sibling):
                root_gate["全部放格可行"] += 1
            elif any(e["直解"] and e["放格"] == "证无解" for e in sibling):
                root_gate["含放格证否直叶"] += 1
            elif any(not e["直解"] and e["放格"] != "摆出" for e in sibling):
                root_gate["递归子块未取见证"] += 1
            else:
                root_gate["直叶未定或未调用"] += 1
        if rd["层"] == 0:
            root_in = sum(r["向"] == "进" for r in read(work / "输入.json")["过界带"])
            root_cross.append(
                sum(r["向"] == "进" for q in rd["子题"] for r in q["过界带"]) - root_in
            )
            fs = [features(q) for q in rd["子题"]]
            root_slack.append(min(s / m for m, s, _ in fs if m))
        subtree = roots[node, turn]
        blocked = sum(map(h2_reject, rd["子题"]))
        totals["H2会拒子合同"] += blocked
        totals["H2会拒分法"] += int(blocked > 0)
        totals["全部下发子合同"] += len(rd["子题"])
        assert not (h2 and blocked)
        for res, q in zip(rd["结果"], rd["子题"], strict=True):
            i = res["序"]
            if sum(q["规格"].values()) > choose(q, a)[1]:
                continue
            rc["叶"] += 1
            _, _, whole = features(q)
            rc["整组"] += int(whole)
            if c == "C0":
                phase = (
                    phases.get(res["子节点"], {})
                    if res["范围"] != "未调用" or res["依据"] != "总时限，未调用"
                    else {}
                )
                free = phase.get("放格")
                pinfail = res["状态"] == "证无解"
                placed = res["状态"] == "摆出"
                tried = bool("定格" in phase or placed)
            else:
                e = coord[node, turn, i]
                assert e["直解"]
                free, pinfail, placed = e["放格"], e["钉口有证否"], e["定格已摆"]
                tried = e["试过对格"] or placed
            if free == "证无解":
                kind = A
            elif placed:
                kind = C
            elif free == "摆出" and pinfail:
                kind = B
            elif "错误" in str(free) or "错误" in res["状态"]:
                kind = G
            elif free == "摆出":
                kind = D
            elif pinfail:
                kind = E
            else:
                kind = F
            rc[kind] += 1
            if whole:
                rc["整组/" + kind] += 1
            if free == "摆出":
                rc["放格可行"] += 1
                rc["有放格解且摆出"] += int(placed)
                rc["有放格解且到格位"] += int(tried)
        if rc["放格可行"] == len(rd["子题"]):
            rc["全叶放格可行轮"] += 1
            rc["全叶可行轮叶数"] += rc["叶"]
            rc["全叶可行轮定格摆出"] += rc[C]
        local = dict(rd, 回话=[dict(cut) for cut in rd["回话"]])
        tally_cuts([local])
        for cut, own in zip(rd["回话"], local["回话"], strict=True):
            n = cut["命中已出整张提案"] - own["命中已出整张提案"]
            assert n >= 0
            cuts += 1
            replayed_cuts += int(n > 0)
            extra_hits += n
        assert sum(rc[k] for k in CATEGORIES) == rc["叶"]
        totals.update(rc)
        by_round[subtree].update(rc)
        children_rows.append(dict(根轮=subtree, 节点=node, 层=rd["层"], 轮=turn, **rc))
    root = root_proof(work, r)
    return dict(
        批次=name(job),
        题=case,
        指引=u,
        格位=c,
        种子=seed,
        H2=h2,
        状态=r["状态"],
        根轮=len(ledger["根轮"]),
        首次成轮=root["轮"] if root else None,
        墙钟秒=r["墙钟秒"],
        叶账=totals,
        缓存=cache,
        回话数=cuts,
        复用句数=replayed_cuts,
        额外命中=extra_hits,
        协商钉口试题=probes,
        根图=root,
        按根轮=dict(sorted(by_round.items())),
        各分法=children_rows,
        最低余格比中位=median(root_slack) if root_slack else None,
        根跨线中位=median(root_cross) if root_cross else None,
        C1根放格=root_gate,
        口径版本=5,
        根未定原因=ledger["根子块未定原因"],
    )


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("work", type=Path)
    a = ap.parse_args()
    root = external_work(a.work)
    dest = root / "核算"
    dest.mkdir(exist_ok=True)
    rows = []
    for job in jobs():
        d = root / "批次" / name(job)
        if (d / "结果.json").exists():
            out = dest / (name(job) + ".json")
            if not out.exists() or read(out).get("口径版本") != 5:
                output(out, summarize(job, d))
            rows.append(read(out))
    output(root / "实测汇总.json", rows)
    for label, fields in [
        ("各轮叶账", ("根轮", "节点", "层", "轮")),
        ("各根轮叶账", ("根轮",)),
    ]:
        with (root / (label + ".tsv")).open("w") as f:
            writer = csv.writer(f, delimiter="\t")
            counts = ("叶", "整组", *CATEGORIES)
            writer.writerow(["批次", *fields, *counts, *[k + "%" for k in counts[1:]]])
            for b in rows:
                entries = (
                    b["各分法"]
                    if label == "各轮叶账"
                    else [dict(根轮=n, **r) for n, r in b["按根轮"].items()]
                )
                for rd in entries:
                    n = rd.get("叶", 0)
                    writer.writerow(
                        [
                            b["批次"],
                            *(rd[k] for k in fields),
                            *(rd.get(k, 0) for k in counts),
                            *(
                                round(100 * rd.get(k, 0) / n, 2) if n else ""
                                for k in counts[1:]
                            ),
                        ]
                    )
    print(f"{len(rows)} 个结束批次完成核账", flush=True)


if __name__ == "__main__":
    main()
