"""在基本挤压的末图复试逐刀。只用各叶的回话和实口，成功后再从新图枚举。"""

import argparse
import os
import time
from types import SimpleNamespace
from unittest.mock import patch
from grouping import read, output
from contracts import external_work
from leaf import key, record, model_key, normalized
from press import Experiment
from squeeze import proposal_order
from fit import Fit
from 对格 import negotiate
from 格组 import match
from measure import rows, raw_boxes


class Refit(Fit):
    """格组允许自由重摆时，还可以从原生搜索器取得符合已钉格的正例。"""

    def ask(self, p, k, q, phase, **kwargs):
        seg = kwargs.get("segments", ())
        idx = self.root / "叶缓存" / key(model_key(normalized(q), seg)) / "结论.json"
        if (
            not idx.exists()
            and not kwargs.get("forbidden")
            and not kwargs.get("minimize")
        ):
            from construct import search_leaf

            r, s = search_leaf(
                self.root,
                self.log,
                k,
                q,
                min(4, self.sec * 0.25),
                kwargs.get("seed", 17),
                seg,
            )
            if s:
                self.steps.append(
                    dict(
                        叶=k,
                        阶段=phase,
                        结果=r["状态"],
                        记录=r["记录"],
                        CP=r["CP"],
                        宽高=q["框"][2:],
                    )
                )
                return r, s
        return super().ask(p, k, q, phase, **kwargs)


@patch("对格.Fit", Refit)
@patch("格组.Fit", Refit)
def finish(args):
    ex = Experiment(
        SimpleNamespace(
            root=args.root,
            name=args.case,
            branch="基本",
            allow_interval=True,
            min_seconds=12,
            seconds=args.seconds,
            budget=args.budget,
        )
    )
    base = ex.base
    source = read(base / "停止.json")
    out = base.parent / "末端"
    if not (out / "基本停止.json").exists():
        output(out / "基本停止.json", source)
    ex.setup()
    recent = {}
    for row in rows(ex.journal):
        if row["结果"] not in ("定边证无解", "裸机身证无解", "公共边格组证无解"):
            continue
        d = base / row["目录"]
        recent[key(read(d / "提案.json"))] = row
    stop = None
    while time.monotonic() < ex.end:
        p, ss = ex.p, ex.ss
        changed = False
        check = []
        geometries = proposal_order(p, ss)
        for label, t in geometries:
            if time.monotonic() >= ex.end:
                break
            token = key(t)
            details = {}
            for k, q in t["叶"].items():
                if q["框"][2:] == p["叶"][k]["框"][2:]:
                    continue
                st = raw_boxes(q)
                details[k] = st
                if st == "INFEASIBLE":
                    break
            if "INFEASIBLE" in details.values():
                check.append(dict(动作=label, 结果="裸机身证无解", 裸机身=details))
                continue
            if token in recent:
                check.append(
                    dict(
                        动作=label,
                        结果=recent[token]["结果"],
                        旧试验=recent[token]["目录"],
                    )
                )
                continue
            # A frozen-neighbour rejection may disappear when the other leaf
            # moves its pins. These two searches allow the neighbours to change.
            for method in ("实物删线", "逐邻回退", "格组"):
                if time.monotonic() >= ex.end:
                    break
                ex.count += 1
                d = base / f"试验-{ex.count:05d}"
                output(d / "提案.json", t)
                until = min(ex.end, time.monotonic() + args.per_cut)
                try:
                    if method == "实物删线":
                        from compress import repair

                        found, reply, fit = repair(
                            ex,
                            p,
                            t,
                            ss,
                            d,
                            args.seconds,
                            until,
                            Refit(ex.root, d, args.seconds),
                        )
                    elif method == "逐邻回退":
                        found, reply, fit = negotiate(
                            ex, p, t, ss, d, args.seconds, 45, until
                        )
                    else:
                        found, reply, fit = match(
                            ex, p, t, ss, d, args.seconds, until, 35
                        )
                except Exception as exc:
                    from assemble import Rejected
                    from common import InvalidCandidate, FixtureFailure

                    if not isinstance(
                        exc,
                        (
                            Rejected,
                            InvalidCandidate,
                            FixtureFailure,
                            AssertionError,
                            ValueError,
                        ),
                    ):
                        raise
                    found = None
                    reply = dict(结果="拼验未过", 原因=repr(exc))
                    fit = None
                row = dict(
                    轮=ex.step,
                    动作=label + "，" + method,
                    类别="缩框",
                    目录=d.name,
                    宽高=t["父"]["框"][2:],
                    **reply,
                )
                output(d / "过程.json", dict(**row, 叶步=fit.steps if fit else []))
                record(ex.journal, row)
                print(ex.count, row["动作"], row["结果"], flush=True)
                if found:
                    ex.accept(t, found, row["动作"])
                    changed = True
                    break
                if row["结果"] in ("定边证无解", "公共边格组证无解"):
                    recent[token] = row
                    break
            if changed:
                break
            check.append(
                dict(
                    动作=label,
                    结果=recent[token]["结果"] if token in recent else "没结论",
                )
            )
        stop = dict(
            末框=ex.p["父"]["框"],
            接受数=ex.step,
            试验数=ex.count,
            直接刀总数=len(geometries),
            终轮是否查完=not changed and len(check) == len(geometries),
            逐刀=check,
        )
        if not changed:
            break
    if not stop:
        return
    stop["原因"] = (
        "末轮直接刀全有证明"
        if stop["终轮是否查完"] and all("证无解" in v["结果"] for v in stop["逐刀"])
        else "末轮仍有未判或到时"
    )
    output(base / "停止.json", stop)
    output(out / "末刀.json", stop)


def polish(root, name, seconds, budget):
    base = root / name / "基本"
    last = rows(base / "接受.jsonl")[-1]
    src = base / last["目录"]
    p, ss = read(src / "分法.json"), read(src / "叶见证.json")
    end = time.monotonic() + budget
    d = base.parent / "终图"
    fit = Fit(root, d, seconds, min_seconds=seconds)
    report = fit.minimize(p, ss, deadline=end)
    for k, (lo, hi) in last["附加占格界"].items():
        bounds = report["附加占格界"][k]
        bounds[0] = max(lo or 0, bounds[0] or 0)
        if bounds[0] > bounds[1]:
            raise AssertionError("上下界交错")
    output(d / "用地.json", report)
    output(
        d / "取自.json",
        dict(接受目录=last["目录"], 框=p["父"]["框"], 界=report["附加占格界"]),
    )


if __name__ == "__main__":
    from fixture_budget import install

    install()
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("root", type=external_work)
    ap.add_argument("case")
    ap.add_argument("--budget", type=float, default=1200)
    ap.add_argument("--seconds", type=float, default=14)
    ap.add_argument("--per-cut", type=float, default=120)
    ap.add_argument("--polish", type=float, default=90, help="末图每叶目标求解秒数")
    a = ap.parse_args()
    if a.budget > 0:
        finish(a)
    if a.polish > 0:
        os.environ.update(SQUEEZE_FLOW="1", SQUEEZE_LP="1")
        polish(a.root, a.case, a.polish, 1200)
