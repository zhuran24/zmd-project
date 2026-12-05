"""独立复拼核题、读实际调用，逐刀复算裸机身阻挡。输出全部留在仓库外。"""

import argparse
from collections import Counter
import json
from grouping import NAMES
from contracts import cases, normalized, external_work
from leaf import output, read, model_key, key
from plans import cuts, owners
from common import SIDES, step
from fit import seal, line_counts
from joint_power import physical
from 终图用地 import transit
from 诊断 import raw_boxes


def fixed_digest(folder):
    return key({k: normalized(q) for k, q in read(folder / "定格合同.json").items()})


def rows(path):
    return (
        [json.loads(s) for s in path.read_text().splitlines()] if path.exists() else []
    )


def tally(directories):
    counts = Counter()
    for folder in directories:
        for r in rows(folder / "叶调用.jsonl"):
            counts["实际" if not r["复用"] else "取表"] += 1
            counts[r["结果"]] += 1
        for r in rows(folder / "查表.jsonl"):
            counts["取表"] += 1
            counts[r["状态"]] += 1
    return dict(counts)


def trace_whole(p, ss):
    """沿同货同速而且物理接通的缝，把局部线路追到真正的上下游端点。"""
    own = owners(p)
    rows_by_id = {}
    enters = {}
    exits = {}
    internal_starts = set()
    for k, sol in ss.items():
        pins = {r["名"]: r for r in sol["实际格位"]}
        for i, r in enumerate(sol["线路"]):
            node = (k, i)
            rows_by_id[node] = r
            for name, ingoing in ((r["从"], True), (r["到"], False)):
                if name not in pins:
                    continue
                pin = pins[name]
                cell = tuple(pin["位置"])
                adjacent = step(cell, SIDES.index(pin["边"]))
                if adjacent not in own:
                    continue
                assert own[adjacent] != k
                seam = (adjacent, cell) if ingoing else (cell, adjacent)
                edge = (*seam, r["货"], r["速"])
                if ingoing:
                    assert edge not in enters
                    enters[edge] = node
                    internal_starts.add(node)
                else:
                    exits[node] = edge
    assert set(enters) == set(exits.values()) and len(enters) == len(exits)
    visited = set()
    traces = []
    for start, wire in rows_by_id.items():
        if start in internal_starts:
            continue
        walk = []
        node = start
        while True:
            assert node not in visited
            visited.add(node)
            walk.append(node)
            if node not in exits:
                break
            node = enters[exits[node]]
        traces.append(
            dict(
                从=wire["从"],
                到=rows_by_id[node]["到"],
                货=wire["货"],
                速=wire["速"],
                叶序=[k for k, i in walk],
            )
        )
    circuits = []
    for start in set(rows_by_id) - visited:
        if start in visited:
            continue
        walk = []
        node = start
        while node not in visited:
            visited.add(node)
            walk.append(node)
            node = enters[exits[node]]
        assert node == start
        circuits.append(
            dict(货=rows_by_id[start]["货"], 叶序=[k for k, i in walk], 逐叶线号=walk)
        )
    return dict(整段线路=traces, 孤立运输环=circuits)


def physical_cuts(ss, trace):
    owner = {
        u["名"]: k
        for k, s in ss.items()
        for u in s["施工清单"]["施工"]
        if u["种类"][0] == "制造"
    }
    return sum(
        row["从"] in owner
        and row["到"] in owner
        and owner[row["从"]] != owner[row["到"]]
        for row in trace["整段线路"]
    )


def pair_account(base, stage, group, initial):
    d = base / stage["目录"]
    ss = read(d / "叶见证.json")
    p = read(d / "分法.json")
    audit = base / "独立复算" / d.name
    traced = read(audit / "全图逐线.json")
    stage["实物切断机间线"] = physical_cuts(ss, traced)
    if initial and not traced["孤立运输环"]:
        from salvage import rewired

        material, actual, paths = rewired(group, p, ss, traced)
        assert line_counts(actual) == line_counts(p)
        assert material["组间切断"] == stage["实物切断机间线"]
        output(
            audit / "实物逐口配对.json",
            dict(
                成员=material["成员"],
                逐口=material["逐口"],
                机间切断=material["组间切断"],
                逐条叶序=paths,
            ),
        )
    output(audit / "核账.json", stage)


def verify(parent, p, ss, dst):
    wanted = normalized(dict(parent, 框=p["父"]["框"]))
    assert normalized(p["父"]) == wanted
    actual = sum((Counter(q["规格"]) for q in p["叶"].values()), Counter())
    assert dict(actual) == wanted["规格"]
    if wanted.get("墙口"):
        assert wanted["框"][:2] == [0, 0] and wanted["框"][3] == 36
    acc = seal(dst, p, ss)
    phys = physical(dst, p, ss, True)
    manifest = read(dst / "施工.json")
    pieces = [u for u in manifest["施工"] if u["种类"][0] == "制造"]
    measured = Counter(
        u["名"].split("/")[-1].split("@")[0].split(".")[0] for u in pieces
    )
    assert measured == actual and len(pieces) == sum(actual.values())
    if wanted.get("墙口"):
        assert sum(u["种类"][0] == "仓库取货口" for u in manifest["施工"]) == 12
        stock = [a for a in manifest["开局"] if a[0] == "放货"]
        assert len(stock) == 4 and all(a[2:] == ["砂叶种子", 40] for a in stock)
    per_leaf = transit(ss)
    traced = trace_whole(p, ss)
    output(dst / "全图逐线.json", traced)
    return dict(
        核对实物规格=dict(actual),
        全图端到端线数=len(traced["整段线路"]),
        孤立运输环数=len(traced["孤立运输环"]),
        占格=acc["占格"],
        分叶=acc["分叶"],
        接缝=acc["接缝"],
        实测路过={
            f: sum(v[f] for v in per_leaf.values())
            for f in ("边到边线数", "路过格", "只供路过", "兼用")
        },
        逐叶路过=per_leaf,
        **phys,
    )


def body_blocks(p, account):
    out = []
    blocked = set()
    axes = {"行": set(), "列": set()}
    for action, trial in cuts(p):
        blockers = []
        details = {}
        for k, q in trial["叶"].items():
            if q["框"][2:] == p["叶"][k]["框"][2:]:
                continue
            st = raw_boxes(q)
            details[k] = st
            if st == "INFEASIBLE":
                blockers.append(k)
                blocked.add(k)
                axes["行" if q["框"][3] != p["叶"][k]["框"][3] else "列"].add(k)
        out.append(
            dict(一刀=action, 框=trial["父"]["框"], 裸机身=details, 已证挡叶=blockers)
        )
    return dict(
        逐刀=out,
        任一直接刀裸机身已证挡叶=sorted(blocked),
        分方向已证叶={a: sorted(v) for a, v in axes.items()},
        双向挡叶内空格=sum(account[k]["空格"] for k in axes["行"] & axes["列"]),
        挡叶内现有空格=sum(account[k]["空格"] for k in blocked),
        有机身阻挡刀数=sum(bool(v["已证挡叶"]) for v in out),
    )


def summarize(root, name, diagnose=True):
    base = root / name
    n = int(name[:-1])
    question = dict(cases())[NAMES[n]]
    groups = read(base / "分组.json")
    hist = rows(base / "逐轮.jsonl")
    if not hist:
        stop = base / "搜索停止.json"
        if not stop.exists():
            raise ValueError("尚无完整的一轮")
        result = dict(
            题=name,
            组数=len(groups["成员"]),
            切断=groups["组间切断"],
            过缝=None,
            路过=None,
            统计轮=0,
            树=None,
            轮数=0,
            上层问答=tally(sorted(base.glob("轮-*"))),
            挤问答={},
            不同自由宽高合同=0,
            末轮失败=[read(stop)],
            源分法=None,
            停止=read(stop),
            首次=None,
            末次=None,
        )
        output(base / "实测总账.json", result)
        return result
    initial = next((r for r in hist if r["结果"] == "正式零步通过"), None)
    current = initial or hist[-1]
    last_dir = base / f"轮-{current['轮']:05d}"
    squeeze = base / "基本"
    attempts = rows(squeeze / "尝试.jsonl")
    accepted = rows(squeeze / "接受.jsonl")
    result = dict(
        题=name,
        组数=len(groups["成员"]),
        切断=groups["组间切断"],
        过缝=current["过缝"],
        路过=current["路过"],
        统计轮=current["轮"],
        树=current["树"],
        轮数=len(hist),
        上层问答=tally(sorted(base.glob("轮-*"))),
        挤问答=tally(
            sorted(squeeze.glob("接受-*"))
            + sorted(squeeze.glob("试验-*"))
            + [base / "终图", base / "终图/加时最优"]
        ),
        不同自由宽高合同=len(
            {
                key(model_key(normalized(r["合同"], True)))
                for r in rows(base / "宽高表.jsonl")
            }
        ),
        末轮失败=current["失败"],
        源分法=last_dir.name,
        停止=read(squeeze / "停止.json") if (squeeze / "停止.json").exists() else None,
        首次=None,
        末次=None,
    )
    discarded = base / "宽松挤原账"
    if discarded.exists():
        result["过滤前挤问答"] = tally(
            sorted(discarded.glob("接受-*")) + sorted(discarded.glob("试验-*"))
        )
    if initial:
        accepted_files = [last_dir] + [squeeze / r["目录"] for r in accepted]
        last_polish = base / "终图"
        if (
            (last_polish / "取自.json").exists()
            and accepted
            and read(last_polish / "取自.json")["接受目录"] == accepted[-1]["目录"]
        ):
            accepted_files.append(last_polish)
            extra = last_polish / "加时最优"
            if (extra / "取自.json").exists():
                meta = read(extra / "取自.json")
                if (
                    meta["接受目录"] == accepted[-1]["目录"]
                    and meta["实口摘要"]
                    in (
                        key(read(last_polish / "定格合同.json")),
                        fixed_digest(last_polish),
                    )
                    and fixed_digest(extra) == fixed_digest(last_polish)
                    and read(extra / "用地.json")["占格"]["空格"]
                    >= read(last_polish / "用地.json")["占格"]["空格"]
                ):
                    accepted_files.append(extra)
        for i, d in enumerate(accepted_files):
            p, ss = read(d / "分法.json"), read(d / "叶见证.json")
            if any(
                sum(q["规格"].values()) > groups["叶上限"] for q in p["叶"].values()
            ):
                raise ValueError(f"{d.name} 有叶超过初分上限")
            check = verify(question, p, ss, base / "独立复算" / d.name)
            orig = d / "用地.json"
            if orig.exists():
                assert check["占格"] == read(orig)["占格"]
            stage = dict(目录=str(d.relative_to(base)), 框=p["父"]["框"], **check)
            output(base / "独立复算" / d.name / "核账.json", stage)
            if not i:
                result["首次"] = dict(轮=initial["轮"], **stage)
        result["末次"] = stage
        pair_account(base, result["首次"], groups, True)
        pair_account(base, result["末次"], groups, False)
        if diagnose:
            result["末图机身"] = body_blocks(p, check["分叶"])
            terminal = [
                r for r in attempts if r["轮"] == len(accepted) and r["类别"] == "缩框"
            ]
            result["末刀结果"] = [
                {k: r[k] for k in ("动作", "结果", "挡叶", "证据", "目录") if k in r}
                for r in terminal
            ]
        result["挤接受缩框数"] = max(0, len(accepted) - 1)
        if accepted:
            result["占格界"] = read(accepted_files[-1] / "用地.json")["附加占格界"]
    output(base / "实测总账.json", result)
    return result


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("root", type=external_work)
    ap.add_argument("case", nargs="+")
    ap.add_argument("--skip-bodies", action="store_true")
    ap.add_argument(
        "--pairs-only", action="store_true", help="从既有独立零步逐线账再对实际机间配对"
    )
    a = ap.parse_args()
    for name in a.case:
        if a.pairs_only:
            folder = a.root / name
            r = read(folder / "实测总账.json")
            if r["首次"]:
                group = read(folder / "分组.json")
                pair_account(folder, r["首次"], group, True)
                pair_account(folder, r["末次"], group, False)
                output(folder / "实测总账.json", r)
        else:
            r = summarize(a.root, name, not a.skip_bodies)
        print(name, r["上层问答"], r["末次"] and r["末次"]["占格"])
