"""冻结前十三代定稿冷核所验的 6,565 份合同，历史实物只作误杀门禁。"""

import json
import sqlite3
from common_u import RUN, ITER, output, read, digest
from wall import hits, strips
from importlib.util import spec_from_file_location, module_from_spec

spec = spec_from_file_location("archived_gate", ITER / "预表合拢/gate.py")
archive = module_from_spec(spec)
spec.loader.exec_module(archive)


def positives(root):
    data = {}
    for name in ("sealed.json", "封口.json"):
        for f in sorted(root.rglob(name)):
            record = read(f.with_name("合同.json"))
            q = record.get("q", record)
            data[digest(q)] = q
    return data


def historical():
    gen12 = RUN.with_name("分块迭代-动态二分")
    formal12 = gen12 / "定稿五档"
    data = {digest(q): q for q in read(formal12 / "门槛正例.json")}
    data.update(positives(formal12))
    data.update(positives(gen12 / "单测实物"))
    if len(data) != 6150:
        raise ValueError(f"十二代历史合同数量异常 {len(data)}")
    gen13 = RUN.with_name("分块迭代-宽避二分")
    data.update(positives(gen13 / "正式五档"))
    data.update(positives(gen13 / "单测实物"))
    if len(data) != 6565:
        raise ValueError(f"前十三代去重历史合同数量异常 {len(data)}")
    return data


def archived_rules():
    rules = {}
    for gen in ("消融宽割", "预表合拢", "双引擎合拢", "逐区合拢", "按机匀区",
                "全区交付", "软均宽割", "惰割调权", "简标跨割", "动态二分", "宽避二分"):
        for dbpath in RUN.with_name("分块迭代-" + gen).rglob("永久割.sqlite"):
            with sqlite3.connect(f"file:{dbpath}?mode=ro", uri=True) as db:
                rules.update((digest(r), r) for raw, in db.execute("SELECT rule FROM cuts")
                             for r in [json.loads(raw)])
    r = read(RUN.with_name("分块迭代-消融宽割") / "四档同口径/L3同源复核.json")["rule"]
    rules[digest(r)] = r
    return rules


def test(qs, rules=()):
    res = archive.test(qs, rules)
    for key, q in qs.items():
        if hit := hits(q):
            res["failures"].append([key, hit])
    res.update(walls=sum(bool(q.get("墙口")) for q in qs.values()),
               covered=sum(any(strips(q)) for q in qs.values()))
    return res


def main():
    qs = historical()
    res = test(qs, archived_rules().values())
    output(RUN / "快筛门槛.json", res)
    if res["failures"]:
        raise ValueError(res["failures"][:4])
    output(RUN / "门槛正例.json", list(qs.values()))
    print(res, flush=True)


if __name__ == "__main__":
    main()
