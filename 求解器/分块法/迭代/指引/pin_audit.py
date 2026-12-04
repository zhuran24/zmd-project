"""按下发时刻重建已有硬回话，检查 C1 初选和最终格位，含允许的平移。"""

from collections import defaultdict
import json
from types import SimpleNamespace

from align import pin, prior_pin_rules
from contracts import geometry_class, read


def verify_pins(work, rounds):
    probe = {}
    returned = {}
    for line in (work / "逐轮.jsonl").open():
        e = json.loads(line)
        kind = e["事件"]
        if kind == "协商试题" and e["阶段"] != "放格" and e["状态"] == "证无解":
            probe.setdefault((e["节点"], e["轮"], e["序"], e["文件"]), e["墙钟秒"])
        elif kind == "子块结果":
            returned[e["节点"], e["轮"], e["序"]] = e["墙钟秒"]
    timed = []
    for rd in rounds:
        for cut in rd["回话"]:
            if (
                cut["类别"] != "证明"
                or "题" not in cut
                or cut["范围"] in ("定边", "三机身八边计数")
            ):
                continue
            idx = rd["节点"], rd["轮"], cut["序"]
            if cut.get("来源") == "协商试题":
                t = probe[(*idx, cut["证据文件"])]
            else:
                t = returned[idx]
            timed.append((t, cut))
    timed.sort(key=lambda row: row[0])
    books = SimpleNamespace(proofs=defaultdict(dict), translations=defaultdict(dict))
    pos = 0
    conflicts = []
    for rd in sorted(rounds, key=lambda r: r["提案秒"]):
        while pos < len(timed) and timed[pos][0] < rd["提案秒"]:
            _, cut = timed[pos]
            frame = tuple(cut["题"]["框"])
            books.proofs[frame][cut["题号"]] = cut
            if cut["范围"] in ("定格", "部分格"):
                books.translations[geometry_class(frame)][cut["题号"]] = cut
            pos += 1
        node, number = rd["节点"], rd["轮"]
        raw = read(work / "节点" / str(node) / str(number) / "上层原格.json")
        for i, (first, last) in enumerate(zip(raw, rd["子题"], strict=True)):
            rules = prior_pin_rules(books, first)
            for stage, q in [("初选", first), ("结算", last)]:
                chosen = {pin(r) for r in q["过界带"]}
                matched = [sorted(rule) for rule in rules if rule <= chosen]
                if matched:
                    conflicts.append(
                        dict(节点=node, 轮=number, 序=i, 阶段=stage, 命中=matched)
                    )
    return conflicts
