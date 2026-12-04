"""从磁盘重放每张接受图和每张冷搜正例，重新数物理占地、接点与功率覆盖。"""

import argparse
import hashlib
import json
import subprocess
from collections import Counter
from leaf import RUN, output, read, rect_cells
from contracts import cases, external_work
from common import SIM
from fit import good_segments
from joint_power import physical


def digest(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()


def replay(src, dest):
    dest.parent.mkdir(parents=True, exist_ok=True)
    with dest.open("w") as f:
        subprocess.run([SIM, src, "--走", "0"], stdout=f, check=True, timeout=120)
    return read(dest)


def verify(root):
    dst = root / "独立复账"
    index = []
    seen = set()

    def one(d, source, name):
        rel = str(d.relative_to(root))
        if rel in seen:
            return
        seen.add(rel)
        p, ss = read(d / "分法.json"), read(d / "叶见证.json")
        family = (
            "乙26x36"
            if name == "44台"
            else "甲3-17x17" if name == "18台" else "甲4-23x24"
        )
        base = dict(cases())[family]
        shape = p["父"]["框"]
        assert p["父"]["规格"] == base["规格"] and Counter(
            tuple(sorted(r.items())) for r in base["过界带"]
        ) == Counter(tuple(sorted(r.items())) for r in p["父"]["过界带"])
        if name == "44台":
            assert (
                shape[0:2] == [0, 0]
                and shape[3] == 36
                and p["父"]["墙口"] == base["墙口"]
            )
        assert all(good_segments(p, k, ss[k]) for k in p["叶"])
        dest = dst / rel / "复放零步.json"
        doc = read(d / "施工.json")
        data = replay(d / "封口.json", dest)
        assert data == read(d / "零步.json")
        used = set()
        counts = Counter()
        for obj, row in zip(doc["施工"], data["摆件"]):
            cells = rect_cells(row["矩形"])
            assert not (cells & used)
            used |= cells
            group = {
                "仓库取货口": "墙口",
                "传送带": "带桥",
                "桥接器": "带桥",
                "供电桩": "桩",
            }.get(row["种类"], "机身")
            counts[group] += len(cells)
        plot = rect_cells(shape)
        assert used <= plot
        counts["空格"] = len(plot - used)
        cross = "跨桩" in rel
        phys = physical(d, p, ss, local=not cross)
        shapepath = d.parent if d.name.startswith("压占格复验") else d
        if (shapepath / "实际分区.json").exists():
            from 借格 import check

            v = read(shapepath / "实际分区.json")
            nominal = read(shapepath / "原叶.json")
            k = next(k for k in p["叶"] if k not in nominal["叶"])
            mm = sorted(k.split("+"), key=lambda a: nominal["叶"][a]["框"][v["轴"]])
            check(d, nominal, p, k, v, mm, ss)
        if (shapepath / "多段实界.json").exists():
            from 借格 import check
            from territory import regions

            vv = read(shapepath / "多段实界.json")["分区"]
            nominal = read(shapepath / "原叶.json")
            members = {
                k: sorted(k.split("+"), key=lambda a: nominal["叶"][a]["框"][v["轴"]])
                for k, v in vv.items()
            }
            owners = {
                c: members[k][i]
                for k, v in vv.items()
                for c, i in regions(*p["叶"][k]["框"][:2], v).items()
            }
            for k, v in vv.items():
                check(d, nominal, p, k, v, members[k], ss, owners)
        if name == "44台":
            stocks = [a[2:] for a in doc["开局"] if a[0] == "放货"]
            assert stocks == [["砂叶种子", 40]] * 4
        index.append(
            dict(
                案例=name,
                来源=source,
                目录=rel,
                宽高=shape[2:],
                用地=dict(counts),
                **phys,
                施工摘要=digest(d / "施工.json"),
                封口摘要=digest(d / "封口.json"),
                重放与原图相同=True,
            )
        )

    for f in sorted(root.rglob("接受.jsonl")):
        name = f.relative_to(root).parts[0]
        if name not in ("整线横排", "前后工段", "工序纵列", "18台", "44台"):
            continue
        for line in f.read_text().splitlines():
            row = json.loads(line)
            d = f.parent / row["目录"]
            one(d, str(f.relative_to(root)), name)
            for tag in ("加时最优", "压占格复验"):
                if (d / tag / "用地.json").exists():
                    one(d / tag, "同接口压占格复验", name)
    # A verified optimization pass can live beside a joint feasible point.
    for f in sorted(root.glob("*/**/压占格复验*/用地.json")):
        one(f.parent, "对照图占格优化", f.relative_to(root).parts[0])
    searches = []
    for f in sorted((root / "不分块").glob("*台/*/*/结果.json")):
        r = read(f)
        q = read(f.parent / "题目.json")
        w, h = q["框"][2:]
        row = dict(
            案例=f.relative_to(root).parts[1],
            宽=w,
            高=h,
            面积=w * h,
            种子=r["种子"],
            秒=r["总秒"],
            时限=r["时限秒"],
            状态=r["状态"],
            目录=str(f.parent.relative_to(root)),
        )
        if r["状态"] == "摆通":
            d = dst / f.parent.relative_to(root)
            output(
                d / "封口.json",
                dict(
                    r["施工清单"],
                    施工=r["施工清单"]["施工"] + r["静态检查"]["临时施工"],
                ),
            )
            data = replay(d / "封口.json", d / "复放零步.json")
            assert len(data["摆件"]) == r["静态检查"]["正式摆件总数"]
            assert all(
                u["有电"] is not False
                for u in data["摆件"][: len(r["施工清单"]["施工"])]
            )
            row["重放零步"] = True
        searches.append(row)
    output(dst / "接受清单.json", index)
    output(dst / "不分块.json", searches)
    lines = [
        "# 全部接受图的正式零步清单",
        "",
        "清单与核对文件的链接相对本索引。严格重放与先前试验分别保留。",
        "",
        "|案例|记录目录|父框|机身／带桥／桩格／空格|清单与验证|",
        "|---|---|---:|---|---|",
    ]
    for row in index:
        rel = row["目录"]
        a = row["用地"]
        links = " · ".join(
            [
                f"[施工](../{rel}/施工.json)",
                f"[合同](../{rel}/定格合同.json)",
                f"[封口](../{rel}/封口.json)",
                f"[独立零步]({rel}/复放零步.json)",
            ]
        )
        w, h = row["宽高"]
        lines.append(
            f"|{row['案例']}|{rel}|{w}×{h}|"
            + "/".join(str(a.get(k, 0)) for k in ("机身", "带桥", "桩", "空格"))
            + f"|{links}|"
        )
    (dst / "接受清单.md").write_text("\n".join(lines) + "\n")
    print(
        "接受及优化见证",
        len(index),
        "冷搜",
        len(searches),
        "冷搜正例",
        sum(r["状态"] == "摆通" for r in searches),
    )


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--root", type=external_work, default=RUN)
    verify(ap.parse_args().root)
