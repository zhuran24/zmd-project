"""在同一张自动分法上，只换格位。独立冷验 C0 初选与 C1 最终合同。"""

import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path
import sys
import time
from types import SimpleNamespace

from schedule import jobs, name

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from loop import Loop
from contracts import external_work, key, normalized, output, read


def select(work):
    probes = defaultdict(list)
    order = []
    with (work / "逐轮.jsonl").open() as f:
        for line in f:
            e = json.loads(line)
            if e["事件"] == "分法":
                order.append((e["节点"], e["轮"]))
            if e["事件"] == "协商结算":
                probes[e["节点"], e["轮"]].append(e)
    found = []
    for node, turn in order:
        rows = probes[node, turn]
        if not rows or not all(
            r["直解"] and r["放格"] == "摆出" and r["尝试次数"] for r in rows
        ):
            continue
        d = work / "节点" / str(node) / str(turn)
        blind, final = read(d / "上层原格.json"), read(d / "分法.json")
        assert len(rows) == len(blind) == len(final)
        assert [normalized(q, True) for q in blind] == [
            normalized(q, True) for q in final
        ]
        found.append((node, turn, blind, final))
        if len(found) == 2:
            break
    return found


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("work", type=Path)
    ap.add_argument("--wall", type=float, default=1800, help="本次调用的剩余墙钟上限")
    a = ap.parse_args()
    root = external_work(a.work)
    dest = root / "同分法换格冷验"
    e = Loop(SimpleNamespace(workers=1, search_hint=0, budget=a.wall), dest)
    record = dest / "逐对.json"
    results = read(record) if record.exists() else {}
    for job in jobs():
        batch = name(job)
        work = root / "批次" / batch
        if job[2] != "C1" or not (work / "结果.json").exists():
            continue
        for node, turn, blind, final in select(work):
            for i, (before, after) in enumerate(zip(blind, final)):
                item = f"{batch}/{node}/{turn}/{i}"
                if item in results:
                    continue
                if e.deadline - time.monotonic() < 90:
                    return
                row = dict(
                    批次=batch,
                    节点=node,
                    轮=turn,
                    序=i,
                    格位有改动=normalized(before) != normalized(after),
                )
                # 同一份完全固定的合同共用一次结果，包括超时；未知归入未判。
                for mode, q in [("C0", before), ("C1", after)]:
                    if mode == "C1" and not row["格位有改动"]:
                        row[mode] = dict(row["C0"])
                        continue
                    e.node += 1
                    ans = e.leaf_call(q, 15, "定格", e.node)
                    row[mode] = dict(
                        合同=key(normalized(q)), 状态=ans["状态"], 文件=ans.get("文件")
                    )
                results[item] = row
                output(record, results)
    print(f"{len(results)} 对叶合同", flush=True)


if __name__ == "__main__":
    main()
