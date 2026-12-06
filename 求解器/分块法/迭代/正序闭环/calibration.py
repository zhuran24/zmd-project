"""从本次 A 直接投出的合同补充证明样本。与在线短路计时分账。"""

import argparse
import json
from time import monotonic
from modules import Block, batch, key, leaf, output, read, record, solve, validate_contract
from master import transit, margin
from proofs_closed import generalize, pack_with_poles, own_proof, edge_proof
from recheck import signature


def collect(sources):
    result = {}
    for src in sources:
        for path in src.glob("*-*/轮-*/提案.json"):
            if path.parent.parent.name.split("-")[-1] not in ("wide", "narrow"):
                continue
            p = read(path)
            for i, q in p["叶"].items():
                ident = key(leaf.model_key(q))
                result.setdefault(ident, (q, int(i), str(path.relative_to(src)), src.name))
    return result


def supplement(sources, dest, level, target):
    root = dest / f"补证{level}-wide"
    root.mkdir(parents=True, exist_ok=True)
    known = set()
    seen = set()
    certificates = root / "永久割.jsonl"
    if certificates.exists():
        known.update(
            key(signature(r["割"])) for r in map(json.loads, certificates.read_text().splitlines())
        )
    progress = root / "已查.jsonl"
    if progress.exists():
        seen = {r["键"] for r in map(json.loads, progress.read_text().splitlines())}
    candidates = collect(sources)

    def order(pair):
        ident, (q, *_) = pair
        return (margin(q) / max(1, len(q["过界带"])), ident)

    for ident, (q, i, ref, src) in sorted(candidates.items(), key=order):
        if len(known) >= target:
            break
        if ident in seen or not q["规格"] or (level == 2 and not transit(q)):
            continue
        validate_contract(q)
        result = pack_with_poles(q)
        if level == 1:
            status = result
        elif result == "INFEASIBLE":
            status = "更粗裸机身割"
        elif level == 2:
            status = own_proof(q, 2)
        else:
            status = edge_proof(q, 1)
        record(progress, dict(键=ident, 初筛=status))
        if status != "INFEASIBLE":
            continue
        started = monotonic()
        s, st = solve(Block(q, False, True).m, 10)
        if st != "INFEASIBLE":
            continue
        tests = []
        c = generalize(q, {"i": i}, "wide", 2, tests)
        if c["level"] != level or key(signature(c)) in known:
            continue
        known.add(key(signature(c)))
        local = "原证/" + ident
        output(root / local / "题目.json", q)
        output(root / local / "结果.json", dict(CP=st, 工作线程=1, 时限=10, 状态="证无解"))
        record(
            root / "永久割.jsonl",
            dict(
                割=c,
                合同=q,
                实证=local,
                轮=len(known),
                提升=tests,
                父提案=[src, ref, i],
                全松原题求解秒=s.wall_time,
                总秒=monotonic() - started,
            ),
        )
    output(root / "汇总.json", dict(级=level, 可用不同割=len(known), 原合同池=len(candidates)))


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("level", type=int, choices=(1, 2, 3))
    ap.add_argument("sources", nargs="+")
    ap.add_argument("--batch", default="合同复证")
    ap.add_argument("--target", type=int, default=18)
    args = ap.parse_args()
    supplement(list(map(batch, args.sources)), batch(args.batch), args.level, args.target)
