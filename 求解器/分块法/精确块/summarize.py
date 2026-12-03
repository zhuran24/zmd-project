"""从运行目录重建实测表。在标准输出打印 Markdown。"""

import argparse
import sys

sys.dont_write_bytecode = True
from config import RUN, problem_cases, read


def rows():
    for name, p in problem_cases():
        for suffix in ("", "定格", "移三格", "/order"):
            folder = RUN / (name + suffix)
            if suffix and not folder.exists():
                continue
            exact_file = folder / "exact.json"
            model_file = folder / "model.json"
            search_file = (
                folder if suffix != "/order" else folder.parent
            ) / "search.json"
            exact = read(exact_file) if exact_file.exists() else {}
            model = read(model_file) if model_file.exists() else {}
            search = read(search_file) if search_file.exists() else {}
            yield name, suffix, p, model, exact, search


def run_table(details, dataset):
    if details:
        print(
            "|题目|框|实际倍率|变量|约束|建模 s|CP-SAT|求解 s|删去轴格|搜索状态|搜索 s|"
        )
        print("|---|---|---:|---:|---:|---:|---|---:|---:|---|---:|")
    else:
        print("|内容|目标倍率|框|CP-SAT|求解 s|搜索|搜索 s|")
        print("|---|---:|---|---|---:|---|---:|")
    for name, suffix, p, model, exact, search in rows():
        if (
            dataset == "base"
            and suffix
            or dataset == "pins"
            and suffix not in ("定格", "移三格")
            or dataset == "order"
            and suffix != "/order"
        ):
            continue
        family, ratio = name.split("-")
        w, h = p["框"][2:]
        area = (84 if family.startswith("植物") else 69) * int(family[-1])
        state = exact.get("状态", "待测")
        elapsed = exact.get("求解秒", "—")
        search_state = search.get("状态", "待测")
        if search_state in ("宽割", "口位割"):
            search_state += f"（{search['判定']}）"
        search_time = search.get("总秒", "—")
        if details:
            row = [
                name + suffix,
                f"{w}×{h}",
                f"{w*h/area:.3f}",
                *[model.get(k, "—") for k in ("变量数", "约束数", "建模秒")],
                exact.get("CP", "—"),
                elapsed,
                exact.get("删除运输轴数", "—"),
                search_state,
                search_time,
            ]
        else:
            row = [
                family + suffix,
                ratio,
                f"{w}×{h}",
                state,
                elapsed,
                search_state,
                search_time,
            ]
        print("|" + "|".join(map(str, row)) + "|")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--details", action="store_true")
    ap.add_argument(
        "--dataset", choices=["all", "base", "pins", "order"], default="base"
    )
    a = ap.parse_args()
    run_table(a.details, a.dataset)
