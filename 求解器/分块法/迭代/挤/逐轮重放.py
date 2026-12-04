"""沿现场接受的参数逐轮重做。只有全部叶上下界相等且零步通过才进入下一轮。"""

import argparse
import json
from leaf import RUN, cost, fixed, model_key, output, read, record, run, translate
from contracts import external_work
from fit import seal


def strongest(root, src, k, q, sol, bounds):
    candidates = [(sol, bounds)]
    for parent in (src / "加时最优",):
        if (parent / "用地.json").exists():
            s = read(parent / "叶见证.json")[k]
            ab = read(parent / "用地.json")["附加占格界"][k]
            candidates.append((s, ab))
    from contracts import key

    fp = fixed(q, sol)
    i = root / "叶缓存" / key(model_key(fp)) / "结论.json"
    if i.exists():
        v = read(i)
        if v["状态"] == "摆出":
            s = translate(read(root / v["记录"] / "见证.json"), v["框"], q["框"])
            candidates.append((s, [v.get("下界"), cost(s)]))
    best, bb = min(candidates, key=lambda c: cost(c[0]))
    lb = max([a[0] for _, a in candidates if a[0] is not None] or [0])
    assert lb <= cost(best)
    return best, [lb, cost(best)]


def replay(root, name, seconds):
    src = root / name / "基本"
    dest = root / name / "严格重放"
    accepted = [json.loads(l) for l in (src / "接受.jsonl").read_text().splitlines()]
    hist = []
    old = {}
    for row in accepted:
        d = src / row["目录"]
        target = dest / row["目录"]
        p, orig = read(d / "分法.json"), read(d / "叶见证.json")
        ss = {}
        cert = {}
        for k, q in p["叶"].items():
            s, ab = strongest(root, d, k, q, orig[k], row["附加占格界"][k])
            contract = fixed(q, s)
            topic = model_key(contract)
            if k in old and old[k][0] == topic:
                s = translate(old[k][2], old[k][1], q["框"])
                assert ab[0] <= cost(s)
                ab = [cost(s)] * 2
                record(
                    target / "重放叶账.jsonl",
                    dict(叶=k, 阶段="上轮同合同平移", 附加占格=cost(s)),
                )
            else:
                r, _ = run(root, target / "叶调用.jsonl", k, q, min(seconds, 12))
                assert r["状态"] != "证无解"
                if ab[0] != ab[1]:
                    r, new = run(
                        root,
                        target / "叶调用.jsonl",
                        k,
                        contract,
                        seconds,
                        minimize=True,
                        incumbent=s,
                    )
                    if new and cost(new) < cost(s):
                        s = new
                    ab = [max(ab[0], r.get("下界", 0)), cost(s)]
                record(
                    target / "重放叶账.jsonl", dict(叶=k, 阶段="新合同", 附加占格界=ab)
                )
            ss[k] = s
            cert[k] = ab
        if any(lo != hi for lo, hi in cert.values()):
            output(dest / "待证.json", dict(轮=row["轮"], 区间=cert))
            print(name, "未证齐", row["轮"], cert, flush=True)
            return False
        acc = seal(target, p, ss)
        acc["附加占格界"] = cert
        output(target / "用地.json", acc)
        hist.append(dict(轮=row["轮"], 动作=row["动作"], 目录=row["目录"], **acc))
        output(target / "接受.json", hist[-1])
        old = {
            k: (model_key(fixed(q, ss[k])), q["框"], ss[k]) for k, q in p["叶"].items()
        }
        # Replace the index atomically rather than appending duplicate rounds on resumption.
        index = dest / "接受.jsonl"
        temp = index.with_suffix(".part")
        temp.write_text("".join(json.dumps(v, ensure_ascii=False) + "\n" for v in hist))
        temp.replace(index)
        print(name, row["轮"], acc["占格"]["空格"], "全叶最优", flush=True)
    output(dest / "完成.json", dict(轮数=len(hist), 末框=hist[-1]["父框"]))
    return True


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("name", nargs="+")
    ap.add_argument("--root", type=external_work, default=RUN)
    ap.add_argument("--seconds", type=float, default=600)
    a = ap.parse_args()
    for n in a.name:
        replay(a.root, n, a.seconds)
