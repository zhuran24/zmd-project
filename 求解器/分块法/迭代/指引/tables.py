"""为报告输出同一口径的逐次表、各题汇总及配对比较。"""

import argparse
from collections import Counter
import csv
import json
from pathlib import Path

from schedule import CASES, COORDS, MODES, SEEDS, jobs, name


def pct(n, d):
    return f"{100*n/d:.1f}" if d else "—"


def frac(n, d):
    return f"{n}/{d}（{pct(n,d)}%）" if d else "0/0"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("work", type=Path)
    root = ap.parse_args().work.resolve()
    if root.is_relative_to(Path(__file__).resolve().parents[4]):
        ap.error("输出须在仓库外")
    done = json.loads((root / "实测汇总.json").read_text())
    by_id = {r["批次"]: r for r in done}
    main_rows = [r for r in done if not r["H2"]]
    pair_keys = {
        (r["题"], r["指引"], r["种子"]) for r in main_rows if r["格位"] == "C0"
    } & {(r["题"], r["指引"], r["种子"]) for r in main_rows if r["格位"] == "C1"}
    paired = {
        c: [
            r
            for r in main_rows
            if r["格位"] == c and (r["题"], r["指引"], r["种子"]) in pair_keys
        ]
        for c in COORDS
    }

    def totals(rows):
        a = Counter()
        for r in rows:
            a.update(r["叶账"])
        return a

    with (root / "逐次表.md").open("w") as f, (root / "逐次表.tsv").open("w") as stream:
        writer = csv.writer(stream, delimiter="\t")
        fields = [
            "题",
            "指引",
            "格位",
            "种",
            "H2",
            "根结果",
            "首成轮",
            "根轮数",
            "秒",
            "叶数",
            "放格否%",
            "格位否%",
            "摆出%",
            "其余%",
            "严格整组/叶",
            "缓存¹",
            "复用句/全部回话",
            "额外命中",
        ]
        writer.writerow(fields)
        f.write(
            "# 逐次实测\n\n放格否、格位否、摆出及其余的分母是本次下发的全部直解叶位，含零机叶及截止时未调用的叶。"
            "格位否要求先有放格见证、已试格位获得确证、且最终合同未摆出。其余包含待同伴、超时、放格未定而定格证否、未发与错误。"
            "整组还要求边界加设施恰好补足组内净缺口、接走净产出。同一叶在不同分法中分别计数。\n\n"
            "¹ 缓存依次为精确结果／中间层／本轮协商结果。复用句只数至少命中过同批另一张提案的回话，额外命中把各句命中的其他提案数相加。"
            "根轮数是实际发出的轮数，成功后立即停。未运行行的测量栏留空。\n\n"
        )
        f.write(
            "|" + "|".join(fields) + "|\n|" + "|".join(["---"] * len(fields)) + "|\n"
        )
        for job in sorted(
            jobs(),
            key=lambda j: (j[4], CASES.index(j[0]), MODES.index(j[1]), j[2], j[3]),
        ):
            case, u, c, seed, h2 = job
            r = by_id.get(name(job))
            row = [case, u, c, seed, "开" if h2 else "关"]
            if r:
                a = Counter(r["叶账"])
                n = a["叶"]
                x, y, z = (a[k] for k in ("放格证否", "放格可行且选格证否", "定格摆出"))
                cache = Counter(r["缓存"])
                row += [
                    r["状态"],
                    r["首次成轮"] or "—",
                    r["根轮"],
                    f'{r["墙钟秒"]:.1f}',
                    n,
                    *(pct(v, n) for v in (x, y, z, n - x - y - z)),
                    frac(a["整组"], n),
                    "/".join(str(cache[k]) for k in ("精确", "中间", "协商")),
                    f'{r["复用句数"]}/{r["回话数"]}',
                    r["额外命中"],
                ]
            else:
                row += [
                    "进行中" if (root / "批次" / name(job)).exists() else "未运行"
                ] + [""] * (len(fields) - 6)
            writer.writerow(row)
            f.write("|" + "|".join(map(str, row)) + "|\n")
    with (root / "分题统计.md").open("w") as f:
        f.write(
            "## 分题结果\n\n下表只含 H2 关闭的主试验。各题累计的运行次数见第二列。\n\n"
            "|题|已跑/16|根成|根轮|严格整组/叶|放格证否|放格可行而格位证否|确定格位摆出|其余|\n"
            "|---|---:|---:|---:|---:|---:|---:|---:|---:|\n"
        )
        for case in CASES:
            rows = [r for r in main_rows if r["题"] == case]
            a = totals(rows)
            x, y, z = (a[k] for k in ("放格证否", "放格可行且选格证否", "定格摆出"))
            f.write(
                f"|{case}|{len(rows)}/16|{sum(bool(r['根图']) for r in rows)}|{sum(r['根轮'] for r in rows)}|"
                f"{frac(a['整组'],a['叶'])}|{x}|{y}|{z}|{a['叶']-x-y-z}|\n"
            )
        f.write(
            "\n## 同配置的格位比较\n\n同题、同指引、同种子、H2 均关且 C0/C1 都已结束才入表。"
            "上层各自运行，生成的合同可以不同。全叶可行轮还要求同张提案的全部直接子块都达到直解规模并取得放格见证。\n\n"
            "|格位|配对运行|全部放格有解叶中满足最后格位|其中试到格位|全叶可行轮|这些轮中满足最后格位|\n"
            "|---|---:|---:|---:|---:|---:|\n"
        )
        for c in COORDS:
            a = totals(paired[c])
            f.write(
                f"|{c}|{len(pair_keys)}|{frac(a['有放格解且摆出'],a['放格可行'])}|{a['有放格解且到格位']}|"
                f"{a['全叶放格可行轮']}|{frac(a['全叶可行轮定格摆出'],a['全叶可行轮叶数'])}|\n"
            )
        f.write(
            "\n## H2 配对\n\n均为 U0/C0。末两列分别是未加 H2 的已发分法中，重算后会被 H2 排掉的子合同数和分法数。\n\n"
            "|题|种|不开/开根成|不开/开根轮|不开/开摆出叶|H2 会拒子合同|H2 会拒分法|\n|---|---:|---|---:|---:|---:|---:|\n"
        )
        for r in done:
            if not r["H2"]:
                continue
            q = by_id.get(name((r["题"], "U0", "C0", r["种子"], False)))
            if q is None:
                continue
            f.write(
                f'|{r["题"]}|{r["种子"]}|{q["状态"]}/{r["状态"]}|{q["根轮"]}/{r["根轮"]}|'
                f'{q["叶账"].get("定格摆出",0)}/{r["叶账"].get("定格摆出",0)}|'
                f'{q["叶账"]["H2会拒子合同"]}|{q["叶账"]["H2会拒分法"]}|\n'
            )
    with (root / "根轮归因.md").open("w") as f:
        f.write(
            "## C1 在哪一步停下\n\n以下按根提案计数。每轮只记一列，优先记直接子叶的放格否定，其次记递归子块未取得见证，"
            "其余未取得全套见证的轮归入直叶未定或截止。\n\n"
            "|题|已跑 C1|根轮|含放格证否直叶|递归子块未取见证|直叶未定或未调用|全部子块放格可行|\n"
            "|---|---:|---:|---:|---:|---:|---:|\n"
        )
        for case in CASES:
            rows = [r for r in main_rows if r["题"] == case and r["格位"] == "C1"]
            gate = Counter()
            for r in rows:
                gate.update(r["C1根放格"])
            n = sum(r["根轮"] for r in rows)
            assert sum(gate.values()) == n
            f.write(
                f'|{case}|{len(rows)}|{n}|{gate["含放格证否直叶"]}|{gate["递归子块未取见证"]}|'
                f'{gate["直叶未定或未调用"]}|{gate["全部放格可行"]}|\n'
            )
        f.write(
            "\n## 23×24 的上层提案\n\n过线数和余格比先在每次运行的所有根提案上取中位数，再列该指引各次中位数的范围。"
            "整组在全部递归深度的直解叶中计数。\n\n"
            "|指引|运行|根轮|跨公共边条数|最差块余格比|严格整组/全部叶|整组放格证否|整组定格摆出|\n"
            "|---|---:|---:|---:|---:|---:|---:|---:|\n"
        )
        for u in MODES:
            rows = [r for r in main_rows if r["题"] == CASES[0] and r["指引"] == u]
            if not rows:
                continue
            a = totals(rows)

            def span(field):
                vs = [r[field] for r in rows if r[field] is not None]
                return f"{min(vs):.3g}–{max(vs):.3g}" if vs else "—"

            f.write(
                f'|{u}|{len(rows)}|{sum(r["根轮"] for r in rows)}|{span("根跨线中位")}|{span("最低余格比中位")}|'
                f'{frac(a["整组"],a["叶"])}|{a["整组/放格证否"]}|{a["整组/定格摆出"]}|\n'
            )
        pairfile = root / "同分法换格冷验/逐对.json"
        if pairfile.exists():
            pairs = json.loads(pairfile.read_text()).values()
            cross = Counter((r["C0"]["状态"], r["C1"]["状态"]) for r in pairs)
            with_machine = Counter()
            for r in pairs:
                folder = (
                    root / "批次" / r["批次"] / "节点" / str(r["节点"]) / str(r["轮"])
                )
                q = json.loads((folder / "分法.json").read_text())[r["序"]]
                with_machine[r["C0"]["状态"], r["C1"]["状态"]] += int(bool(q["规格"]))
            f.write(
                "\n## 相同合同只换格位\n\n逐格合同在独立单线程精确块上重解，每题 15 秒。每个结束的 C1 批次按时间取最先两张全直解、"
                "全放格可行且已开始协商的提案，逐叶成对比较。\n\n|上层原格|协商终格|叶对数|其中有机器|\n|---|---|---:|---:|\n"
            )
            for (before, after), n in sorted(cross.items()):
                f.write(f"|{before}|{after}|{n}|{with_machine[before,after]}|\n")
    with (root / "成图.md").open("w") as f:
        f.write("## 已复放根图\n\n")
        wins = [r for r in done if r["根图"]]
        if not wins:
            f.write("这批结束的运行没有根图可作跨种子分法比较。\n")
        else:
            f.write(
                "|批次|根轮|机身|带桥|桩格|固定|空格|分法指纹|格位指纹|另一种子|\n|---|---:|---:|---:|---:|---:|---:|---|---|---|\n"
            )
            for r in wins:
                g = r["根图"]
                other = by_id.get(
                    name((r["题"], r["指引"], r["格位"], 18 - r["种子"], r["H2"]))
                )
                status = "未完成"
                if other:
                    status = (
                        "未拼成"
                        if not other["根图"]
                        else (
                            "同种分法"
                            if other["根图"]["分法号"][0] == g["分法号"][0]
                            else "分法不同"
                        )
                    )
                a = g["面积"]
                f.write(
                    f'|{r["批次"]}|{g["轮"]}|{a["机身"]}|{a["带桥"]}|{a["桩"]}|{a["固定及预留"]}|{a["空格"]}|'
                    f'{g["分法号"][0][:12]}|{g["分法号"][1][:12]}|{status}|\n'
                )


if __name__ == "__main__":
    main()
