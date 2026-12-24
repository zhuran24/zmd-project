"""命令行只选题、配置实验和保存证据。求解策略见 policy.Search。"""

import argparse
from dataclasses import replace, asdict
import hashlib
from tempfile import mkdtemp
import json
from pathlib import Path
from traceback import format_exc

from . import verify, native
from .catalog import MIN_EMPTY_SIDE
from .verify.factory import prepare as prepare_verification
from .cases import problem
from .contract import BlockContract, GridLayout
from .engine import solve
from .policy import Search
from .paths import outside_repo
from .upper import Choices


def pack(data):
    return json.dumps(data, ensure_ascii=False, sort_keys=True, allow_nan=False, indent=2) + "\n"


def save(folder: Path, name: str, data):
    path = folder / name
    tmp = path.with_suffix(".tmp")
    tmp.write_text(pack(data), encoding="utf-8")
    tmp.replace(path)


def begin(base: Path, q, choices, settings, factory):
    base = outside_repo(base)
    base.mkdir(exist_ok=True, parents=True)
    folder = Path(mkdtemp(prefix="run-", dir=base)).resolve()
    save(
        folder,
        "request.json",
        {
            "question": q.to_dict(),
            "choices": asdict(choices),
            "settings": asdict(settings),
            "factory": factory,
        },
    )
    return folder


def digest(folder: Path, report: dict):
    """校验一次交付内文件和摘要是否仍匹配。它不能代替独立重验。"""
    fields = {k: v for k, v in report.items() if k not in ("run", "digest")}
    h = hashlib.sha256(pack(fields).encode())
    for name in (
        "request.json",
        "resolved.json",
        "layout.json",
        "manifest.json",
        "verification.json",
        "events.jsonl",
    ):
        path = folder / name
        if path.is_file():
            h.update(name.encode())
            h.update(path.stat().st_size.to_bytes(8, "big"))
            with path.open("rb") as data:
                for chunk in iter(lambda: data.read(1024 * 1024), b""):
                    h.update(chunk)
    return h.hexdigest()


def finish(folder, report):
    answer = report.answer
    summary = {
        "run": str(folder),
        "status": report.status,
        "terminal": report.terminal,
        "tasks": report.tasks,
        "elapsed_s": report.elapsed_s,
        "counters": report.counters,
        "reason": answer.result.reason,
        "acceptance": "unverified",
        "proof_complete": False,
    }
    if answer.result.layout is not None:
        picture = answer.result.layout
        save(folder, "resolved.json", answer.question.to_dict())
        save(folder, "layout.json", picture.to_dict())
        save(folder, "manifest.json", picture.manifest)
        summary["acceptance"] = "static"
        if answer.verification is not None:
            if not answer.verification["passed"]:
                raise ValueError("不能发布未通过的整厂候选")
            save(folder, "verification.json", answer.verification)
            summary.update(acceptance="sampled_cycles", score=answer.verification["score"])
    summary["digest"] = digest(folder, summary)
    save(folder, "report.json", summary)
    return summary


def recheck(folder: Path):
    def read(name):
        return json.loads((folder / name).read_text(encoding="utf-8"))

    report = read("report.json")
    if report["status"] != "FEASIBLE" or digest(folder, report) != report["digest"]:
        raise ValueError("当前目录没有可核验的原始交付")
    request = read("request.json")
    original = BlockContract.from_dict(request["question"])
    selected = BlockContract.from_dict(read("resolved.json"))
    Choices(**request["choices"]).check_selection(original, selected)
    picture = GridLayout.from_dict(read("layout.json"))
    if picture.manifest != read("manifest.json"):
        raise ValueError("交付清单与实际图不一致")
    verify.check(selected, picture)
    factory = original.is_factory
    expected = "sampled_cycles" if factory else "static"
    if (
        request["factory"] != factory
        or report["acceptance"] != expected
        or report["proof_complete"] is not False
    ):
        raise ValueError("报告声明的验收范围与原始任务不符")
    if report["terminal"] != "SOLVED":
        raise ValueError("交付状态不一致")
    if not factory and ("score" in report or (folder / "verification.json").exists()):
        raise ValueError("局部静态图不产生整厂成绩")
    if factory:
        evidence = read("verification.json")
        if not evidence["passed"] or evidence["score"] != report["score"]:
            raise ValueError("保存的验证证据与成绩不符")
        current = verify.factory(
            selected,
            picture,
            target=original.required_size,
            check_offline=request["settings"]["check_offline"],
        )
        if not current["passed"] or list(current["score"]) != report["score"]:
            raise ValueError("重验的恢复、稳定运行或空地成绩不符")
    return {"passed": True, "acceptance": expected, "digest": report["digest"]}


def numbers(text):
    return tuple(int(x) for x in text.split(","))


def parser():
    defaults = Search()
    p = argparse.ArgumentParser(description="递归分块求解器")
    task = p.add_mutually_exclusive_group(required=True)
    task.add_argument(
        "--prepare", action="store_true", help="在计时之前准备 C++ 构造与 Rust 验收程序"
    )
    task.add_argument("--case", type=int, choices=(18, 24, 44, 219))
    task.add_argument("--contract", type=Path, help="全局坐标子题 JSON")
    task.add_argument("--recheck", type=Path, help="独立重验一次已有交付")
    p.add_argument("--run-dir", type=Path, default=Path.home() / "zmd-work/runs/blocks")
    p.add_argument("--store", type=Path, help="显式共享的割和图库，缺省仅在本次进程内使用")
    p.add_argument("--width", type=int)
    p.add_argument("--height", type=int)
    p.add_argument(
        "--empty-rect", type=numbers, default=(MIN_EMPTY_SIDE, MIN_EMPTY_SIDE), metavar="W,H"
    )
    _search_options(p,defaults)
    return p


def _search_options(p,defaults):
    p.add_argument("--budget", type=float, default=defaults.seconds)
    p.add_argument("--workers", "--total-workers", type=int, default=defaults.workers)
    p.add_argument("--leaf-workers", type=int)
    p.add_argument("--seed", type=int, default=defaults.seed)
    p.add_argument("--task-limit", type=int)
    p.add_argument("--root-k", type=int)
    p.add_argument("--counts", type=numbers, default=defaults.counts, help="各节点轮试的框数")
    p.add_argument(
        "--caps",
        "--split-caps",
        type=numbers,
        default=defaults.caps,
        help="从根开始每层的单块台数上限",
    )
    p.add_argument("--plan-s", type=float, default=defaults.plan_s)
    p.add_argument(
        "--constructor", choices=("auto", "python", "native"), default=defaults.constructor
    )
    p.add_argument("--direct-s", type=float, default=defaults.direct_s)
    p.add_argument("--replay-s", type=float, default=defaults.replay_s)
    p.add_argument("--screen-s", type=float, default=defaults.screen_s)
    p.add_argument("--join-s", type=float, default=defaults.join_s)
    p.add_argument("--plan-work", type=float)
    p.add_argument(
        "--direct-first",
        type=int,
        default=defaults.direct_first,
        help="不超过此台数先试直摆，其他块先试切",
    )
    p.add_argument(
        "--check-offline", action="store_true", help="在在线停收与恢复之外，加验六种离线重建顺序"
    )
    p.add_argument("--split-machines", action="store_true", help="额外要求至少两块各分到制造机")
    p.add_argument("--repeat", action="store_true", help="额外先试一次可整套复制的构造")
    p.add_argument("--encoding", choices=("totals", "lanes"), default="totals")
    p.add_argument("--limited-rates", action="store_true", help="实验性地限制非成品口的带速")
    p.add_argument("--fixed-children", action="store_true", help="上层选定后不再授权单区换位")
    p.add_argument("--move-core", action="store_true", help="仅导入题，允许本区重选没有钉面的核心")
    p.add_argument("--turn-core", action="store_true", help="仅导入题，允许重选核心出矿轴")
    p.add_argument("--move-reserve", action="store_true", help="仅导入题，允许在本框挪动完整空地")



def _request(a, p):
    if len(a.empty_rect) != 2 or min(a.empty_rect) < MIN_EMPTY_SIDE:
        p.error("空地尺寸须为 W,H 且短边至少六格")
    if not a.contract and (a.move_core or a.turn_core or a.move_reserve):
        p.error("挪动已有的固定设施只适用于 --contract")
    if a.contract:
        if a.width is not None or a.height is not None:
            p.error("导入题的尺寸以文件中的框为准")
        q = BlockContract.from_dict(json.loads(a.contract.read_text(encoding="utf-8")))
        choices = Choices(
            move_core=a.move_core or bool(q.core and q.core.xy is None),
            turn_core=a.turn_core,
            move_reserve=a.move_reserve,
        )
    else:
        q = problem(a.case, width=a.width, height=a.height, target=a.empty_rect)
        choices = Choices.factory() if a.case == 219 else Choices()
    choices = replace(choices, encoding=a.encoding, all_rates=not a.limited_rates)
    return q, choices


def _settings(a):
    return Search(
        seconds=a.budget,
        workers=a.workers,
        leaf_workers=a.leaf_workers,
        seed=a.seed,
        task_limit=a.task_limit,
        root_count=a.root_k,
        counts=a.counts,
        caps=a.caps,
        split_machines=a.split_machines,
        plan_s=a.plan_s,
        screen_s=a.screen_s,
        direct_s=a.direct_s,
        join_s=a.join_s,
        work_limit=a.plan_work,
        direct_first=a.direct_first,
        constructor=a.constructor,
        repeat=a.repeat,
        check_offline=a.check_offline,
        replay_s=a.replay_s,
        allow_reposition=not a.fixed_children,
    )


def main():
    p = parser()
    a = p.parse_args()
    if a.prepare:
        tools = (native.prepare(), *prepare_verification())
        print(json.dumps({p.name: str(p) for p in tools}, ensure_ascii=False))
        return
    if a.recheck:
        print(json.dumps(recheck(a.recheck), ensure_ascii=False))
        return
    q, choices = _request(a, p)
    settings = _settings(a)
    factory = q.is_factory
    folder = begin(a.run_dir, q, choices, settings, factory)
    try:
        with (folder / "events.jsonl").open("x", encoding="utf-8") as log:
            result = solve(q, settings, choices=choices, store=a.store, events=log, factory=factory)
        output = finish(folder, result)
    except Exception:
        save(folder, "error.json", dict(status="CRASH_ERROR", trace=format_exc()))
        raise
    print(json.dumps(output, ensure_ascii=False))


if __name__ == "__main__":
    main()
