"""只按各轮当时的真实叶合同与证据，重建已问过的二维切树表。"""

import argparse
from collections import Counter, defaultdict
from datetime import datetime, timezone
from itertools import pairwise
from pathlib import Path
import json

from audit2d import (
    RUN,
    compare_contracts,
    condition_signature,
    enclosed,
    geometry,
    key,
    model_key,
    need,
    normalized,
    output,
    read,
    result_file,
    reuse_witness,
    rows,
    same_walls_and_load,
    segments,
)

FOLDER = "轮-"
RETRY = "定段复试-"
FILE = "实问根表.json"
FREE_STATES = ("证无解", "没结论", "未问")
ALL_LEAVES = "全叶有见证"


class Evidence:
    def __init__(self, root):
        self.root = root
        self.origins = {}
        self.checked_witnesses = set()

    def check(self, row, base, actual_sections):
        target, conditions = row["目标合同"], row["目标条件"]
        need(
            target["框"] == base["框"] and same_walls_and_load(target, base),
            "叶调用目标与该轮真实叶合同不同",
        )
        need(not row.get("框") or row["框"] == target["框"], "叶调用日志的框不同")
        need(not row.get("题号") or row["题号"] == key(conditions), "叶调用题号不同")
        condition_signature(target, conditions)
        if conditions["分段"]:
            need(
                Counter(map(tuple, conditions["分段"])) == Counter(map(tuple, actual_sections)),
                "定段条件和该轮真实共边不一致",
            )
        free = key(conditions) == key(model_key(base))
        status, ref = row["结果"], row["记录"]
        path, source, origin, result = result_file(self.root, ref, status, self.origins)
        if origin is None and status == "没结论":
            # A failed constructive extension stores the new target and the
            # extension attempt, but has no solver model or certificate.
            need(
                row["阶段"] == "母图延长" and not row["复用"]
                and normalized(source) == normalized(target)
                and (path / "平移延长.json").is_file(),
                "未判记录缺同框构造尝试或精确条件",
            )
        else:
            compare_contracts(source, target, origin, conditions, status)
        if status == "摆出":
            need((path / "sealed.json").is_file(), "正例缺本次源题的零步封口施工")
            identity = path, key(conditions), tuple(target["框"])
            if identity not in self.checked_witnesses:
                reuse_witness(path, source, target, conditions)
                self.checked_witnesses.add(identity)
        return free, dict(
            状态=status,
            来源=ref,
            阶段=row["阶段"],
            复用=row["复用"],
            条件键=key(conditions),
            CP=result.get("CP"),
        )


def leaf_status(entries):
    states = {e["状态"] for e in entries}
    need(not {"证无解", "摆出"} <= states, "同一轮的同一放格合同正反证冲突")
    return next((s for s in ("摆出", *FREE_STATES) if s in states), "未问")


class CaseTable:
    def __init__(self, root):
        self.evidence = Evidence(root)
        self.nodes = {}
        self.rounds = []
        self.roots = defaultdict(dict)
        self.missing = []

    def node(self, tree, plan, statuses, attempt, visited, route_key=None):
        if isinstance(tree, str):
            need(tree in plan["叶"] and tree not in visited, "直切树叶未知或重复")
            visited.add(tree)
            q = plan["叶"][tree]
            parts = dict(叶=tree, 框=q["框"], 合同键=key(model_key(q)))
            state = statuses[tree]
        else:
            axis, low, high = tree
            need(axis in (0, 1), "直切轴非法")
            a, ast = self.node(low, plan, statuses, attempt, visited)
            b, bst = self.node(high, plan, statuses, attempt, visited)
            left, right = self.nodes[a]["框"], self.nodes[b]["框"]
            cross = 1 - axis
            need(
                left[axis] + left[axis + 2] == right[axis]
                and (left[cross], left[cross + 2]) == (right[cross], right[cross + 2]),
                "实际子框没有共同整边，无法合表",
            )
            rect = list(left)
            rect[axis + 2] += right[axis + 2]
            parts = dict(切轴=axis, 框=rect, 子尺寸=[left[2:], right[2:]], 子项=[a, b])
            state = next((s for s in FREE_STATES if s in (ast, bst)), ALL_LEAVES)
        if route_key is not None:
            parts["根路由键"] = route_key
        token = key(parts)
        node = self.nodes.setdefault(token, dict(**parts, 状态逐轮=[]))
        node["状态逐轮"].append(dict(序=attempt["序"], 轮=attempt["轮"], 阶段=attempt["阶段"], 状态=state))
        return token, state

    def add_round(self, folder, ix, group, event, *, stage, origin=None, conclusion=None):
        plan = read(folder / "提案.json")
        choice = read(folder / "选树.json")
        written = datetime.fromtimestamp((folder / "提案.json").stat().st_mtime, timezone.utc)
        attempt = dict(序=len(self.rounds) + 1, 轮=ix, 阶段=stage, 目录=folder.name,
                       提案落盘UTC=written.isoformat(timespec="milliseconds"))
        antecedent_calls = set()
        if origin is not None:
            source = origin["目录"]
            need(
                read(source / "提案.json") == plan and read(source / "选树.json") == choice,
                "续试改变了来源轮的实际提案、树或路由",
            )
            attempt["来源"] = dict(案例=source.parent.name, 轮=origin["轮"], 目录=source.name)
            antecedent_calls = {
                (r["叶"], r["记录"], key(r["目标条件"]))
                for r in rows(source / "叶调用.jsonl") if r["结果"] == "摆出"
            }
        leaves = plan["叶"]
        need({k: q["规格"] for k, q in leaves.items()} == group["规格"], "提案改变机器成员规格")
        need(not any("格" in r for q in leaves.values() for r in q["过界带"]), "初始提案已定格")
        geometry(plan, group["父"], group["叶上限"])
        roads = Counter((a, b, item) for item, path in choice["路由"] for a, b in pairwise(path))
        need(roads == Counter({(a, b, item): n for a, b, item, n in plan["线路"]}),
             "实路线逐段计数与提案合同不合")
        visits = Counter(k for _, path in choice["路由"] for k in path[1:-1])
        need(visits == choice["路过"], "实路线的路过叶计数与选树账不合")
        target_sections = {k: segments(plan, k) for k in leaves}
        free = defaultdict(list)
        fixed = defaultdict(list)
        for name in ("叶调用.jsonl", "查表.jsonl"):
            log = folder / name
            reference = str(Path(folder.name) / name)
            for line, row in enumerate(rows(log), 1):
                leaf = row["叶"]
                need(leaf in leaves, "叶调用的叶号不在实际提案中")
                try:
                    is_free, entry = self.evidence.check(row, leaves[leaf], target_sections[leaf])
                    if row["阶段"] == "来源轮放格实物":
                        need(
                            is_free and (leaf, row["记录"], entry["条件键"]) in antecedent_calls,
                            "加时所取放格见证不在来源轮实问账中",
                        )
                except (ValueError, KeyError, FileNotFoundError) as exc:
                    raise ValueError(f"{folder.name}/{name} 第 {line} 条证据：{exc}") from exc
                (free if is_free else fixed)[leaf].append(dict(entry, 日志=reference, 行=line))

        states = {k: leaf_status(free[k]) for k in leaves}
        junction = "未试"
        all_free = all(s == "摆出" for s in states.values())
        if event is not None:
            need(
                event["父框"] == plan["父"]["框"]
                and event["叶数"] == len(leaves)
                and event["自由通过"] == sum(s == "摆出" for s in states.values())
                and {r["叶"]: r["状态"] for r in event["失败"]}
                == {k: s for k, s in states.items() if s != "摆出"},
                "完成轮的放格核算与逐叶调用不符",
            )
            for failure in event["失败"]:
                need(
                    any(r["来源"] == failure["记录"] and r["状态"] == failure["状态"]
                        for r in free[failure["叶"]]),
                    "完成轮的失败记录没有对应放格调用证据",
                )
        if conclusion is not None:
            need(conclusion["父框"] == plan["父"]["框"] and all_free, "定段续试结论与实际父框或放格证据不合")
        completed = event if event is not None else conclusion
        if completed is not None:
            if completed["拼成"]:
                need(
                    all_free
                    and all((folder / f).is_file() for f in ("分法.json", "叶见证.json", "施工.json", "零步.json"))
                    and read(folder / "分法.json") == plan,
                    "正式零步的资料不全或与该轮提案不一致",
                )
                junction = "正式零步通过"
            elif all_free:
                junction = "未拼成"
        elif fixed or (folder / "对格.json").is_file():
            junction = "对格记录未结束"

        visited = set()
        token, root_state = self.node(choice["树"], plan, states, attempt, visited, key(plan["线路"]))
        rect = plan["父"]["框"]
        need(visited == leaves.keys() and self.nodes[token]["框"] == rect, "所选切树没有合成原父框")
        alternatives = self.roots[tuple(rect[2:])]
        alternatives.setdefault(token, []).append(dict(**attempt, 自由状态=root_state, 对格状态=junction))
        self.rounds.append(dict(
            **attempt,
            轮账已完成=completed is not None,
            根项=token,
            自由状态=root_state,
            对格状态=junction,
            对格详情=str(Path(folder.name) / "对格.json") if (folder / "对格.json").is_file() else None,
            叶={k: dict(状态=states[k], 放格调用=free[k], 定格定段调用=fixed[k]) for k in leaves},
        ))

    def result(self, name):
        catalog = []
        for (w, h), variants in sorted(self.roots.items(), key=lambda item: (item[0][0] * item[0][1], item[0])):
            choices = [dict(
                根项=token,
                切轴=self.nodes[token].get("切轴"),
                子尺寸=self.nodes[token].get("子尺寸", []),
                逐轮=trials,
            ) for token, trials in variants.items()]
            sizes = {(row["切轴"], tuple(map(tuple, row["子尺寸"]))) for row in choices}
            catalog.append(dict(宽高=[w, h], 不同直接子尺寸组数=len(sizes), 备选=choices))
        return dict(
            案例=name,
            口径="只合并同一次提案按实际路由取得的叶证据。全叶有见证仍须对格和父图零步，证无解只挡该条备选及其合同。普通轮按编号，定段续试依据提案落盘时刻插入。",
            根尺寸表=catalog,
            结点项=self.nodes,
            逐轮=self.rounds,
            未完整记树=self.missing,
        )


def numbered_folders(base, prefix):
    folders = {}
    for folder in base.glob(f"{prefix}*"):
        suffix = folder.name[len(prefix):]
        if folder.is_dir() and suffix.isdigit():
            ix = int(suffix)
            need(ix not in folders, "提案目录有重号")
            folders[ix] = folder
    return folders


def origin_round(base, completed, ix):
    need(ix in completed, f"{base.name} 的来源轮 {ix} 未完成")
    return dict(目录=base / f"{FOLDER}{ix:05d}", 轮=ix)


def rebuild(root, base, through=None, through_event=None):
    group = read(base / "分组.json")
    events = rows(base / "逐轮.jsonl")
    history = {row["轮"]: row for row in events}
    need(len(history) == len(events), "逐轮账有重号")
    folders = numbered_folders(base, FOLDER)
    report = CaseTable(root)
    timeline = []
    written = {}
    source_path = base / "来源.json"
    source = read(source_path) if source_path.is_file() else None
    if source is not None:
        antecedent = enclosed(root, source["案例"])
        need(antecedent.parent == root and antecedent != base, "加时来源案例路径无效")
        need(read(antecedent / "分组.json") == group, "加时改变来源案例的分组")
        completed = {row["轮"] for row in rows(antecedent / "逐轮.jsonl") if row["轮"] <= source["截至轮"]}

    for ix in sorted(set(history) | folders.keys()):
        if through is not None and ix > through:
            break
        folder = folders.get(ix)
        event = history.get(ix)
        complete_tree = folder is not None and all((folder / f).is_file() for f in ("提案.json", "选树.json"))
        if not complete_tree:
            need(ix not in history, f"完成轮 {ix} 缺少提案或选树文件")
            report.missing.append(ix)
            continue
        written[ix] = (folder / "提案.json").stat().st_mtime_ns
        stage = "上层选树"
        origin = None
        if source is not None:
            stage = "加时"
            need(1 <= ix <= len(source["候选"]), "加时轮号超出来源候选顺序")
            old_ix = source["候选"][ix - 1]
            need(event is None or event["来源轮"] == old_ix, "加时轮账来源与候选顺序不合")
            origin = origin_round(antecedent, completed, old_ix)
        else:
            need(event is None or "来源轮" not in event, "加时轮缺案例级来源账")
        timeline.append(((ix, 0, 0), folder, ix, event, stage, origin, None))

    if through is None:
        for stamp, folder in numbered_folders(base, RETRY).items():
            complete_tree = all((folder / f).is_file() for f in ("提案.json", "选树.json", "来源.json"))
            conclusion_file = folder / "结论.json"
            if not complete_tree:
                need(not conclusion_file.is_file(), "定段续试有结论但缺提案、树或来源")
                report.missing.append(folder.name)
                continue
            old_ix = read(folder / "来源.json")["原轮"]
            origin = origin_round(base, history, old_ix)
            conclusion = read(conclusion_file) if conclusion_file.is_file() else None
            started = (folder / "提案.json").stat().st_mtime_ns
            preceding = max((i for i, time in written.items() if time <= started), default=old_ix)
            order = (max(old_ix, preceding), started, stamp)
            timeline.append((order, folder, old_ix, None, "定段续试", origin, conclusion))

    for order, folder, ix, event, stage, origin, conclusion in sorted(timeline, key=lambda row: row[0]):
        if through_event is not None and len(report.rounds) >= through_event:
            break
        report.add_round(folder, ix, group, event, stage=stage, origin=origin, conclusion=conclusion)

    first_file = base / "首次.json"
    if through is None and through_event is None and first_file.is_file():
        first = read(first_file)
        matching = next((row for row in report.rounds if row["目录"] == first["目录"]), None)
        need(
            matching is not None and matching["对格状态"] == "正式零步通过"
            and matching["轮"] == first["轮"]
            and report.nodes[matching["根项"]]["框"] == first["父框"],
            "首次账的见证目录、轮号或父框与实际实问不合",
        )
    return report.result(base.name)


def query(table, fit=None):
    catalog = [row for row in table["根尺寸表"] if fit is None or all(a <= b for a, b in zip(row["宽高"], fit))]

    def smallest(field, value):
        for group in catalog:
            matches = [
                (trial, candidate)
                for candidate in group["备选"] for trial in candidate["逐轮"]
                if trial[field] == value
            ]
            if matches:
                trial, candidate = min(matches, key=lambda item: item[0]["序"])
                return dict(宽高=group["宽高"], **candidate, 命中轮=trial["轮"],
                            命中序=trial["序"], 命中目录=trial["目录"], 命中阶段=trial["阶段"])
        return None

    return dict(
        案例=table["案例"],
        根尺寸表=catalog,
        最小全叶有见证=smallest("自由状态", ALL_LEAVES),
        最小正式零步=smallest("对格状态", "正式零步通过"),
    )


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("root", type=Path, help="二维树表运行根下的批目录")
    ap.add_argument("case", nargs="*")
    ap.add_argument("--fit", type=int, nargs=2, metavar=("宽", "高"))
    cutoff = ap.add_mutually_exclusive_group()
    cutoff.add_argument("--through-round", type=int, help="只看轮目录编号不超过该值的记录")
    cutoff.add_argument("--through-event", type=int, help="只看发生顺序不超过该值的记录，含定段续试")
    args = ap.parse_args()
    root = args.root.resolve()
    if not root.is_relative_to(RUN.resolve()) or root == RUN.resolve():
        ap.error("批目录须在二维树表指定运行根内")
    if (args.fit and min(args.fit) <= 0) or any(v is not None and v < 0 for v in (args.through_round, args.through_event)):
        ap.error("宽高须为正，轮号须非负")
    names = args.case or sorted(f.parent.name for f in root.glob("*/分组.json"))
    if not names:
        ap.error("批目录下没有带分组账的案例")
    summaries = []
    for name in names:
        base = enclosed(root, name)
        if base.parent != root:
            ap.error("案例须为单级目录名")
        table = rebuild(root, base, args.through_round, args.through_event)
        summary = query(table, args.fit)
        if args.fit is None and args.through_round is None and args.through_event is None:
            output(base / FILE, {**table, **summary})
            print(name, "根尺寸", len(summary["根尺寸表"]), "逐轮", len(table["逐轮"]), FILE)
        else:
            summaries.append(summary)
    if summaries:
        print(json.dumps(summaries[0] if len(summaries) == 1 else summaries, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
