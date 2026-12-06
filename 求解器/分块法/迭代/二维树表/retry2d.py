"""对前若干轮最接近全叶摆出的真实树加时，保留其全部分组、尺寸和路由。"""
import argparse
from time import monotonic
import driver
from driver import key, lines, output, read, record, ident, LeafTable, Journal
from leaf import model_key, translate
from join2d import join_candidate


def retry(root, case_name, through, seconds, budget, count):
    source = root / case_name
    dest = root / (case_name + "加时")
    if dest.exists():
        raise ValueError(f"{dest.name} 已有现场，请在新的复跑批执行")
    g = read(source / "分组.json")
    history = [r for r in lines(source / "逐轮.jsonl") if r["轮"] <= through]
    if len(history) != through:
        raise ValueError("所选来源轮尚未完成")
    output(dest / "分组.json", g)
    by_geometry = {}
    for row in history:
        failed = row["失败"]
        if not any(n["状态"] == "证无解" for n in failed):
            by_geometry[row["几何"]] = row
    def priority(row):
        w, h = row["父框"][2:]
        return len(row["失败"]), w * h, row["轮"]
    selected = sorted(by_geometry.values(), key=priority)[:count]
    output(dest / "来源.json", dict(案例=case_name, 截至轮=through,
                                   候选=[u["轮"] for u in selected], 单叶秒=seconds,
                                   总预算秒=budget))
    table = LeafTable(root, dest)
    deadline = monotonic() + budget
    for i, old in enumerate(selected, 1):
        if monotonic() >= deadline:
            break
        src = source / f"轮-{old['轮']:05d}"
        d = dest / f"轮-{i:05d}"
        p, tree = read(src / "提案.json"), read(src / "选树.json")
        output(d / "提案.json", p)
        output(d / "选树.json", tree)
        # 初轮实际问过各自由叶，完整模型和原实物都随引用核对。
        hits = {}
        for row in lines(src / "叶调用.jsonl"):
            if row.get("结果") != "摆出":
                continue
            q = p["叶"][row["叶"]]
            if key(model_key(q)) == key(row["目标条件"]):
                hits[row["叶"]] = row
        free = {}
        failures = []
        for k, q in sorted(p["叶"].items(), key=lambda item: item[0] in hits):
            if k in hits:
                row = hits[k]
                folder = root / row["记录"]
                source_q = read(folder / "题目.json")
                if ident(source_q) != ident(q):
                    raise ValueError("来源正例合同不合")
                r = read(folder / "结果.json")
                sol = translate(read(folder / "见证.json"), source_q["框"], q["框"])
                record(Journal(d / "叶调用.jsonl", q, ()), dict(
                    叶=k, 框=q["框"], 阶段="来源轮放格实物", 结果="摆出", 复用=True,
                    记录=row["记录"]))
                proof = dict(合同=q, 状态="摆出", 档=3, 记录=row["记录"], 见证原框=source_q["框"],
                             CP=r.get("CP"))
                record(table.log, proof)
                table.known[ident(q)] = proof
            else:
                r, sol = table.ask(d, k, q, (), 103 + i, seconds, 3)
            if sol:
                free[k] = sol
            else:
                failures.append(dict(叶=k, 状态=r["状态"], 记录=r["记录"]))
        chosen = None
        if not failures:
            def fetch(k, q, seg, seed):
                return table.ask(d, k, q, seg, seed, seconds, 3)
            chosen, notes = join_candidate(p, d, fetch, free, min(deadline, monotonic() + 120))
            output(d / "对格.json", notes)
        record(dest / "逐轮.jsonl", dict(轮=i, 来源轮=old["轮"], 档=3, 几何=old["几何"],
               父框=p["父"]["框"], 自由通过=len(free), 叶数=len(p["叶"]), 失败=failures,
               拼成=chosen is not None))
        print(dest.name, i, "来源轮", old["轮"], len(free), "/", len(p["叶"]), bool(chosen), flush=True)
        if chosen:
            output(dest / "首次.json", dict(轮=i, 目录=d.name, 父框=p["父"]["框"]))
            return
    output(dest / "搜索停止.json", {"状态": "没结论"})


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("case", choices=["44甲", "44甲细", "44丁"])
    parser.add_argument("--batch", default="主试")
    parser.add_argument("--through", type=int, default=16)
    parser.add_argument("--seconds", type=float, default=20)
    parser.add_argument("--budget", type=float, default=320)
    parser.add_argument("--count", type=int, default=6)
    args = parser.parse_args()
    root = (driver.RUN / args.batch).resolve()
    if root == driver.RUN or not root.is_relative_to(driver.RUN):
        parser.error("批必须位于指定运行根内")
    driver.install()
    import fixture_retry, construct, transfer
    construct.mixed_fixture = transfer.mixed_fixture = fixture_retry.mixed_fixture
    retry(root, args.case, args.through, args.seconds, args.budget, args.count)
