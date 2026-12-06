"""从逐案原始 JSON 生成报告，并在独立切线样本上重放割。"""

import argparse
import json
from collections import Counter
from math import ceil
from pathlib import Path
from statistics import mean, median
from ortools.sat.python import cp_model as cp
import ortools
from data import RUN, problem
from geometry import Features
from layout import Layout

DASH = "—"


def load_records(folder, pattern):
    return [json.loads(f.read_text()) for f in sorted((RUN / folder).glob(pattern))]


def table(headers, rows):
    return (
        "\n".join(
            [
                "| " + " | ".join(headers) + " |",
                "|" + "---|" * len(headers),
                *["| " + " | ".join(map(str, row)) + " |" for row in rows],
            ]
        )
        + "\n"
    )


def case(d):
    a = d["args"]
    return (a["width"], a["k"], a["cap"])


def title(key):
    w, k, c = key
    return f"{w}×{70 if w==70 else 36} / {k} / {c}"


def f(x):
    return DASH if x is None else f"{x:.3f}"


def hist(vs):
    return "、".join(f"{v}×{n}" for v, n in sorted(Counter(vs).items())) or DASH


def spread(vs):
    return f"{mean(vs):.1f} [{min(vs)},{max(vs)}]" if vs else DASH


def status(d):
    return {
        "OPTIMAL": "可行" if d["args"]["mode"] == "first" else "最优",
        "FEASIBLE": "可行",
        "INFEASIBLE": "证无解",
        "UNKNOWN": "未知",
        "LIMIT": "轮限" if len(d.get("rounds", [])) == 60 else "时限",
        "EXHAUSTED": "已排尽",
    }[d["status"]]


def packscore(d):
    if "verify" not in d:
        return DASH
    return f'{d["verify"]["裸机身"].get("摆出",0)}/{d["verify"]["含桩"].get("摆出",0)}/{d["args"]["k"]}'


def cores(d):
    return [r["core"] for r in d["rounds"] if "core" in r]


def spans(facts):
    blocks = set()
    edges = set()
    for key, op, v in facts:
        blocks.add(key[1])
        if key[0] in ("seam", "segment"):
            blocks.add(key[2])
            edges.add(tuple(sorted(key[1:3])))
    return len(facts), len(blocks), len(edges)


def coverage(d, pools):
    """仅评估窄割/充分割的谓词，不求解留出样本。"""
    a = d["args"]
    key = (a["width"], a["k"])
    if key not in pools:
        layout = Layout(problem(key[0]), key[1], "A1")
        pools[key] = []
        for seed in range(20000, 20256):
            cuts = layout.sample(seed, False)
            pools[key].append((cuts, Features(layout, cp.CpModel(), cuts)))
    union = set()
    sizes = []
    for row in d["rounds"]:
        if "core" not in row:
            continue
        pool = pools[key]

        def covered(cuts, g):
            if a["mode"] == "narrow":
                return row["cuts"] == cuts
            for key, op, old in row["core"]["kept"]:
                v = g.get(tuple(key))
                if isinstance(old, list):
                    old = tuple(old)
                if (
                    (op == "eq" and v != old)
                    or (op == "le" and v > old)
                    or (op == "ge" and v < old)
                ):
                    return False
            return True

        subset = {j for j, (c, g) in enumerate(pool) if covered(c, g)}
        sizes.append(len(subset))
        union |= subset
    return f"{mean(sizes):.1f} / {len(union)}" if sizes else DASH


def startname(d):
    a = d["args"]
    return "均分" if a["initial"] == "even" else f'随机 {a["seed"]}'


def order(d):
    return (*case(d), d["args"]["initial"], d["args"]["mode"])


def b_table(ds, pools):
    rows = []
    for d in sorted(ds, key=order):
        a = d["args"]
        rs = d["rounds"]
        solves = [r for row in rs for r in row["inner"] if r["stage"] == "full"]
        proofs = cores(d)
        rows.append(
            [
                title(case(d)),
                startname(d),
                "宽" if a["mode"] == "wide" else "窄",
                status(d),
                f'{len(rs)}/{sum(bool(r["inner"]) for r in rs)}',
                len(proofs),
                f(sum(r["elapsed"] for r in solves)),
                f(median([r["elapsed"] for r in solves]) if solves else None),
                f(sum(p["extract"] + p.get("probe_build", 0) + p["shrink"] for p in proofs)),
                f(d.get("solve_end")),
                f(d["total"]),
                d.get("cross", DASH),
                packscore(d),
                coverage(d, pools),
            ]
        )
    return table(
        [
            "框 / K / cap",
            "起点",
            "割",
            "终态",
            "外轮/内轮",
            "证无解轮",
            "完整内层累计 s",
            "单次中位 s",
            "取核及试删累计 s",
            "首解端到端 s",
            "总 s",
            "跨缝带",
            "裸/含桩/块",
            "留出命中 单割均值/并集",
        ],
        rows,
    )


def report(ad, bd):
    out = []
    write = out.append
    cases = sorted({case(d) for d in ad})
    by = {(case(d), d["args"]["method"], d["args"]["mode"], d["args"]["budget"]): d for d in ad}
    write("# 上层定法受控对比实验\n")
    medium = [d for d in ad if case(d)[0] != 70 and d["args"]["mode"] == "first"]
    factory = [d for d in ad + bd if case(d)[0] == 70]
    wide = [d for d in bd if d["args"]["mode"] == "wide"]
    medium_random = [d for d in bd if case(d)[0] != 70 and d["args"]["initial"] == "random"]
    successful_medium = [d for d in medium if d["history"]]
    times = [d["history"][0][0] for d in successful_medium]
    steel_opt = sorted(
        (
            d
            for d in ad
            if case(d)[0] != 70
            and d["args"]["method"] == "A1"
            and d["args"]["mode"] == "opt"
            and d["args"]["budget"] == 30
        ),
        key=case,
    )
    even_b = [d for d in bd if case(d)[0] != 70 and d["args"]["initial"] == "even"]
    write(
        f"44 台三个外框中，A1、A2 的六次纯可行性求解有 {len(successful_medium)} 次给出通过独立校验的合同。CP 首解为 {f(min(times) if times else None)}～{f(max(times) if times else None)} s。A1 在 29、32、36 三档宽度的 30 s 最佳跨带数依次为 {'、'.join(str(d.get('cross',DASH)) for d in steel_opt)}，其中 {sum(d['status']=='OPTIMAL' for d in steel_opt)} 档证明该拓扑内最优。B 的六次均分起点运行有 {sum('plan' in d and len(d['rounds'])==1 for d in even_b)} 次首轮成功。\n"
    )
    write(
        f"整厂主比较共 {len(factory)} 案，{sum('plan' in d for d in factory)} 案给出可行合同。36 块、每块 6 台的容量只有 216 台，该档的空核排除整片切线空间。其余未给出合同的限时结果保留为未知。44 台随机起点的四次窄割与宽割运行中，{sum('plan' in d for d in medium_random)} 次在预算内取得合同。\n"
    )
    for label, pred in [
        ("44 台", lambda d: case(d)[0] != 70),
        ("219 台（去掉容量不足档）", lambda d: case(d)[0] == 70 and case(d)[1:] != (36, 6)),
    ]:
        ps = [p for d in wide if pred(d) for p in cores(d)]
        if ps:
            size = [spans(p["kept"]) for p in ps]
            write(
                f"{label}记录 {len(ps)} 个经过限时试删的充分核，已证包含极小 {sum(p['minimal'] for p in ps)} 个。每核平均涉及 {mean(s[1] for s in size):.2f} 块、{mean(s[2] for s in size):.2f} 条接缝。覆盖 1～4 块的有 {sum(1<=s[1]<=4 for s in size)} 个，触及至少一半场地的有 {sum(spans(p['kept'])[1]>=ceil(case(d)[1]/2) for d in wide if pred(d) for p in cores(d))} 个。\n"
            )
    primary = ad + bd
    verified = [d for d in primary if "verify" in d]
    total = sum(case(d)[1] for d in verified)
    bare = sum(d["verify"]["裸机身"].get("摆出", 0) for d in verified)
    with_poles = sum(d["verify"]["含桩"].get("摆出", 0) for d in verified)
    write(
        f"主比较独立校验通过 {len(verified)} 份整案、{total} 份子合同。逐块调用原有裸机身快检得到 {bare}/{total}，追加电桩后为 {with_poles}/{total}（{with_poles/total:.1%}）。分母按交付合同的出现次数计算，含不同预算再次找到的合同。\n"
    )
    for width in (32, 29):
        pair = {d["args"]["mode"]: d for d in medium_random if case(d)[0] == width}
        narrow, wide_run = pair["narrow"], pair["wide"]
        write(
            f"{width}×36 从相同随机初始刀位出发，窄割用 {len(narrow['rounds'])} 轮、{f(narrow['total'])} s，宽割用 {len(wide_run['rounds'])} 轮、{f(wide_run['total'])} s。两者最终跨带数分别为 {narrow.get('cross',DASH)} 和 {wide_run.get('cross',DASH)}。\n"
        )
    write("## 同框首解横比\n")
    write(
        "A 列为建模加纯可行性首个回调的秒数，B 列为均分起点从外层开始到完整内层首解返回的秒数，均未计后续验收。未取得合同的格中列终态及整案耗时。\n"
    )
    side_by_side = []
    for key in cases:
        cells = []
        for method in ("A1", "A2"):
            d = by[key, method, "first", 30]
            cells.append(
                f(d["build"] + d["history"][0][0])
                if d["history"]
                else f"{status(d)} {f(d['total'])}"
            )
        for mode in ("narrow", "wide"):
            d = next(
                d
                for d in bd
                if case(d) == key and d["args"]["initial"] == "even" and d["args"]["mode"] == mode
            )
            cells.append(f(d["solve_end"]) if "solve_end" in d else f"{status(d)} {f(d['total'])}")
        side_by_side.append([title(key), *cells])
    write(table(["框 / K / cap", "A1 s", "A2 s", "B 窄割 s", "B 宽割 s"], side_by_side))
    write("## 计量口径\n")
    write(
        f"OR-Tools {ortools.__version__}，Linux x86-64，Intel Core i9-13900KS。所有 CP-SAT 均为 1 worker，计时搜索种子为 317，BLAS 与 OpenMP 线程数均为 1。使用仓库根目录的限内存脚本。单批至多 6 个求解进程，不同批次重叠时合计至多 8 个。每个组合一次独立冷建模，耗时为本机实测墙钟，未估算重复运行方差。\n"
    )
    write(
        "A1 按列分带，10 块用 3/3/4 行，38 块用 6/6/6/6/7/7 行。A2 在二叉树的相邻层轮换切割轴，两棵子树分别决定坐标。两种 A 每一刀都是自由整数变量，无机器分组或尺寸提示。纯可行性上限 30 s。优化从头独立运行 10 s 和 30 s，目标为所有内部有向线路的整数条数之和。A 的预算从调用 CP-SAT 起算，建模与校验单列。\n"
    )
    write(
        "B 与 A1 共用列拓扑、块编号和完整机器流约束。主比较直接求完整线性内层，单轮上限 5 s。外层没有机器或物流变量，墙口不可劈裂和口前格同属一块属于切线合法域。均分起点按子树的行列数分配长度并就近取合法刀位。随机起点在每刀的合法整数候选中打乱顺序，必要时回溯，未使用机型、面积负载或物流信息。同一比较对的第 r 轮共用同一个目标切线向量。若已加割拒绝目标，外层在 0.7 s 内按 L1 距离尽量贴近目标。树上的顺序抽样不保证所有完整切法等概率。\n"
    )
    write(
        "B 以先到的 60 轮或 60 s 为限。预算包括外层、建模、内层、取核、试删与加割，求解器收尾、一次已开始的建模或最后校验可能带来少量越限。未知轮只换下一组目标，不生成割。窄割仅禁当前切线向量。宽割从 CP-SAT 取得充分核，每个文字在完整内层尝试删除一次，每次最多 0.2 s。删除后仍证无解才永久删除，成功求得可行解才证明文字必要。未知或来不及试删都保留文字，并标记极小性未证。内置冲突分析用时已计入初次 Solve，取核只计 API 读取耗时。\n"
    )
    write(
        "面积、机身准入、方机容量、墙口数、对边距离、单格走廊共享、右边出料容量、有效接缝上界均可带入割。设施宿主和活动设施遮挡还依赖矩形或接缝位置，这些几何事实也由假设保护。潜在相邻但实际零重叠的边同样具有容量文字，解除其限制时允许通过。割翻译用原特征谓词的否定析取，避免把只在某份几何上成立的核心错误提升到全场。\n"
    )
    write(
        "设施按全局整数坐标入块，核心出矿同轴两侧各留至少一格。墙口占三格，口前格另计一格；活动固定件相互避让并避开墙口与口前格。两侧固定件遮同一段接缝时按并集扣除。B 的矩形面积和墙体裁剪后的重叠长度是常数，活动核心和空地造成的后续扣减以线性不等式和布尔条件表达。每个块按各货速、收发边累加借道与必经对侧中间格下界；同货同速进出可在相交边面共享端格，角格按面组合限量。可行合同以无格位子合同和带两端编号的聚合线路表共同表达。\n"
    )
    write("## A1、A2 首解与固定预算优化\n")
    write(
        "首解格为“状态 / CP 首解秒 / 跨带数”。优化格为“状态 / 最佳带数 / 最佳下界 / CP 总秒”。装箱格为“裸机身通过 / 含桩通过 / 总块数”，依次对应三个求解。无解或未知案没有装箱分母。未知案的数值下界为求解器返回值。\n"
    )
    rows = []
    for key in cases:
        for meth in ("A1", "A2"):
            d, a, b = [
                by[key, meth, mode, sec] for mode, sec in [("first", 30), ("opt", 10), ("opt", 30)]
            ]
            opt = lambda z: f"{status(z)} / {z.get('cross',DASH)} / {z['bound']:g} / {f(z['cp'])}"
            rows.append(
                [
                    title(key),
                    meth,
                    f"{status(d)} / {f(d['history'][0][0] if d['history'] else None)} / {d.get('cross',DASH)}",
                    opt(a),
                    opt(b),
                    " · ".join(packscore(z) for z in (d, a, b)),
                ]
            )
    write(table(["框 / K / cap", "方法", "首解", "优化 10 s", "优化 30 s", "装箱"], rows))
    write("## B 的成对对照与割的实际覆盖\n")
    write(
        "“证无解轮”只计具体切法内层已证无解的次数。全空间已排尽的最后一次外层调用不进入内层。留出检验用同拓扑 256 份额外随机合法几何，种子 20000～20255，两种割重放同一批样本。“单割均值/并集”分别为一条割平均排除的份数、全部已加割排除的不同份数，分母均为 256。此处测割谓词覆盖面，未将留出样本当成可行解。\n"
    )
    pools = {}
    write(b_table(bd, pools))
    for width in (32, 29):
        pair = {d["args"]["mode"]: d for d in medium_random if case(d)[0] == width}
        hits = {mode: coverage(d, pools).split(" / ")[-1] for mode, d in pair.items()}
        write(
            f"{width}×36 随机起点学得的宽割在留出样本上累计命中 {hits['wide']}/256 份几何，窄割命中 {hits['narrow']}/256。结合两者实测轮数，当前选样顺序下，扩大排除范围未缩短首解时间。\n"
        )
    write("## 冲突核大小分布\n")
    write(
        "仅统计主比较的宽割。接缝容量与接缝位置文字按同一对块去重，涉及块包含这条缝的两个端点。面积等块内几何只计本块。分布项的“值×频数”可直接查出局部核与大范围核的数量。全局空核计 0 块、0 缝。\n"
    )
    rows = []
    for d in sorted(wide, key=order):
        ps = cores(d)
        ls = [spans(p["kept"]) for p in ps]
        rows.append(
            [
                title(case(d)),
                startname(d),
                len(ps),
                sum(p["minimal"] for p in ps),
                spread([len(p["initial"]) for p in ps]),
                spread([s[0] for s in ls]),
                spread([s[1] for s in ls]),
                hist([s[1] for s in ls]),
                hist([s[2] for s in ls]),
                sum(t["status"] == "UNKNOWN" for p in ps for t in p["trials"]),
            ]
        )
    write(
        table(
            [
                "框 / K / cap",
                "起点",
                "核数",
                "已证极小",
                "原文字均值 [范围]",
                "留文字均值 [范围]",
                "块均值 [范围]",
                "块数分布",
                "接缝数分布",
                "试删未知",
            ],
            rows,
        )
    )
    examples = []
    for d in wide:
        if case(d)[0] == 32 and d["args"]["initial"] == "random":
            for r, row in enumerate(d["rounds"], 1):
                p = row.get("core")
                if (
                    p
                    and p["minimal"]
                    and p["kept"]
                    and all(k[0] == "fit" and v == 0 for k, op, v in p["kept"])
                ):
                    examples.append((len(p["kept"]), r, p))
    if examples:
        _, r, p = min(examples, key=lambda q: q[:2])
        body = ("3×3", "5×5", "6×4")
        names = "、".join(f"块 {k[1]} 准入 {body[k[2]]}" for k, op, v in p["kept"])
        write(
            f"32×36 随机起点第 {r} 轮的一条已证极小割要求下列条件至少满足一个，即{names}。每个被保留文字在删除后都有完整内层可行见证。块号从 0 起，此割可以跨多份几何复用。\n".replace(
                "至少满足一个：", "至少满足一个，即"
            )
        )
    return out


def append_raw(out, ad, bd, supp, probes):
    out.append("## 同一均分切法的延长观测\n")
    out.append(
        "整厂 38 块的均分几何保持固定，使用与主比较相同的完整线性内层，独立给予一次 60 s 可行性求解。此表单独检验轮内 5 s 截断的影响。\n"
    )
    out.append(
        table(
            ["cap", "状态", "CP 首解 s", "建模 s", "CP 总 s", "总 s", "跨带", "裸/含桩/块"],
            [
                [
                    d["args"]["cap"],
                    status(d),
                    f(d["history"][0][0] if d["history"] else None),
                    f(d["build"]),
                    f(d["cp"]),
                    f(d["total"]),
                    d.get("cross", DASH),
                    packscore(d),
                ]
                for d in probes
            ],
        )
    )
    out.append("## 诊断对照 · 在完整内层前先检查机身约束\n")
    out.append(
        "额外批次先求完整模型的必要条件投影，只保留三类机身、块容量、电桩与面积，单次最多 1.1 s。仅当投影已证无解才略过完整内层，否则仍解完整机器与物流。投影核是完整内层的充分核；宽割试删仍回到完整内层。此表不并入上面的主比较。形态投影在几何极偏的随机样本上可显著减少证无解时间。\n"
    )
    rows = []
    for d in sorted(supp, key=order):
        rounds = d["rounds"]
        rs = [z for row in rounds for z in row["inner"]]
        ps = cores(d)
        rows.append(
            [
                title(case(d)),
                startname(d),
                d["args"]["mode"],
                status(d),
                len(rounds),
                sum(z["stage"] == "shape" and z["status"] == "INFEASIBLE" for z in rs),
                sum(z["stage"] == "full" for z in rs),
                len(ps),
                sum(p["minimal"] for p in ps),
                f(sum(z["elapsed"] for z in rs)),
                f(sum(p["extract"] + p.get("probe_build", 0) + p["shrink"] for p in ps)),
                f(d["total"]),
                d.get("cross", DASH),
                packscore(d),
            ]
        )
    out.append(
        table(
            [
                "框 / K / cap",
                "起点",
                "割",
                "状态",
                "轮",
                "投影证无解",
                "完整内层次数",
                "核",
                "证极小",
                "内层求解 s",
                "取核及试删 s",
                "总 s",
                "跨带",
                "裸/含桩/块",
            ],
            rows,
        )
    )
    out.append("## 原始计时与逐轮记录\n")
    out.append(
        "表中秒数显示至毫秒。未舍入的单次计时、切线向量、每次改善的时间和目标值、初始及保留文字与阈值、每一次删除试验的状态与耗时、最终合同和逐块装箱状态均保存在相应 JSON。A 的首个及末个见证时间均为 CP-SAT 回调时钟。\n"
    )
    out.append("<details><summary>A 的逐案时间</summary>\n")
    rows = []
    for d in sorted(
        ad, key=lambda d: (case(d), d["args"]["method"], d["args"]["mode"], d["args"]["budget"])
    ):
        a = d["args"]
        h = d["history"]
        rows.append(
            [
                title(case(d)),
                a["method"],
                f'{a["mode"]} {a["budget"]}',
                d["variables"],
                d["constraints"],
                f(d["build"]),
                f(h[0][0] if h else None),
                f(h[-1][0] if h else None),
                f(d["elapsed"]),
                f(d["solve_end"]),
                f(d["total"]),
            ]
        )
    out.append(
        table(
            [
                "框 / K / cap",
                "方法",
                "模式 s",
                "变量",
                "约束",
                "建模 s",
                "首见证 s",
                "末次改善 s",
                "Solve 墙钟 s",
                "建模至返回 s",
                "含校验总 s",
            ],
            rows,
        )
    )
    out.append("</details>\n")
    for d in sorted(bd, key=order):
        a = d["args"]
        out.append(
            f'<details><summary>{title(case(d))}，{startname(d)}，{a["mode"]}，逐轮计时</summary>\n'
        )
        rows = []
        for n, r in enumerate(d["rounds"], 1):
            inner = r["inner"][-1] if r["inner"] else {}
            proof = r.get("core")
            rows.append(
                [
                    n,
                    f(sum(z["elapsed"] for z in r["outer"])),
                    f(inner.get("build")),
                    inner.get("status", DASH),
                    f(inner.get("elapsed")),
                    f(proof["extract"] if proof else None),
                    f(proof["shrink"] if proof else None),
                    f'{len(proof["initial"])}/{len(proof["kept"])}' if proof else DASH,
                    "/".join(map(str, spans(proof["kept"])[1:])) if proof else DASH,
                    f(r.get("end")),
                ]
            )
        out.append(
            table(
                [
                    "轮",
                    "外层 Solve 合计 s",
                    "内层建模 s",
                    "内层状态",
                    "内层 Solve s",
                    "取核 s",
                    "试删 s",
                    "原/留文字",
                    "块/缝",
                    "累计 s",
                ],
                rows,
            )
        )
        out.append("</details>\n")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--joint", default="正式")
    ap.add_argument("--layered", default="全内层")
    ap.add_argument("--supplement", default="正式")
    ap.add_argument("--probes", default="等分长测")
    a = ap.parse_args()
    ad = load_records(a.joint, "A*.json")
    bd = load_records(a.layered, "B*.json")
    supp = load_records(a.supplement, "B*.json")
    probes = load_records(a.probes, "*.json")
    if tuple(map(len, [ad, bd, supp, probes])) != (78, 34, 34, 2):
        raise ValueError(f"记录不齐 {tuple(map(len,[ad,bd,supp,probes]))}")
    for records, full_only in [(bd, True), (supp, False)]:
        pairs = {}
        for d in records:
            settings = d["args"]
            if settings.get("full_only", False) != full_only:
                raise ValueError("混入不同的内层协议")
            key = (case(d), settings["initial"], settings["seed"])
            pairs.setdefault(key, {})[settings["mode"]] = d
            for row in d["rounds"]:
                if "core" in row and row["inner"][-1]["status"] != "INFEASIBLE":
                    raise ValueError("缺少不可行证明")
        for pair in pairs.values():
            for x, y in zip(pair["narrow"]["rounds"], pair["wide"]["rounds"]):
                if x["target"] != y["target"]:
                    raise ValueError("成对对照的目标切线不同")
    out = report(ad, bd)
    append_raw(out, ad, bd, supp, probes)
    out.append(
        f"原始数据均位于 `$HOME/zmd-work/runs/分块迭代-上层定法/`。A 为 `{a.joint}/A*.json`，完整 B 为 `{a.layered}/B*.json`，形态投影诊断为 `{a.supplement}/B*.json`，38 块延长观测为 `{a.probes}/38-*.json`。命令和字段见[用法.md](用法.md)。\n"
    )
    Path(__file__).with_name("报告.md").write_text("\n".join(out))


if __name__ == "__main__":
    main()
