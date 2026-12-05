"""复核末框每种直缩法。证否须对整个定边题或所有格组成立，有正例就接回原挤法。"""

import argparse
import time
from settings import ROOT, output, read
from contracts import key
from fit import Fit
from leaf import record
from plans import segments
from squeeze import proposal_order
from press import MapExperiment, obstruction, status
from 格组 import match
from 对格 import negotiate
from continued import align_after_cut


def finish(a):
    ex = MapExperiment(a)
    if not ex.setup():
        return
    while time.monotonic() < ex.end:
        p, ss = ex.p, ex.ss
        known = {}
        if (ex.base / "末轮核账.json").exists():
            table = read(ex.base / "末轮核账.json")
            if table["末框"] == p["父"]["框"]:
                for cut in table["逐刀"]:
                    row = cut["记录"]
                    if row and row["结果"] in (
                        "机身证无解",
                        "定边证无解",
                        "公共边格组证无解",
                        "定段证无解",
                    ):
                        known[key(read(ex.base / row["目录"] / "提案.json"))] = row
        accepted = False
        # A fully sealed replacement can survive an interruption between solving
        # and writing the parent journal. Revalidate it only for a current cut.
        current = {key(t): (lab, t) for lab, t in proposal_order(p, ss)}
        for pending in sorted(ex.base.glob("试验-*")):
            candidate = pending / "多组" / "施工"
            if (pending / "过程.json").exists() or not (
                candidate / "叶见证.json"
            ).exists():
                continue
            tt = read(candidate / "分法.json")
            if key(tt) not in current:
                continue
            name, _ = current[key(tt)]
            witness = read(candidate / "叶见证.json")
            row = dict(
                轮=ex.step,
                动作=name,
                类别="缩框",
                目录=pending.name,
                宽高=tt["父"]["框"][2:],
                复核=True,
                结果="零步通过",
            )
            output(pending / "过程.json", row)
            record(ex.journal, row)
            ex.accept(tt, witness, name + " 复核接续")
            ex.main()
            accepted = True
            break
        if accepted:
            continue
        for label, t in proposal_order(p, ss):
            if key(t) in known:
                continue
            if time.monotonic() >= ex.end:
                break
            ex.count += 1
            d = ex.base / f"试验-{ex.count:05d}"
            output(d / "提案.json", t)
            r = obstruction(t)
            fit = Fit(ROOT, d, a.seconds)
            news = None
            if not r:
                for k, q in t["叶"].items():
                    if q["框"][2:] == p["叶"][k]["框"][2:]:
                        continue
                    if time.monotonic() >= ex.end:
                        break
                    seg = segments(t, k)
                    leaf, sol = fit.ask(
                        t,
                        k,
                        q,
                        "定段复证",
                        seconds=min(a.seconds, ex.end - time.monotonic()),
                        segments=seg,
                    )
                    if leaf["状态"] == "证无解":
                        r = dict(
                            结果="定段证无解" if seg else "定边证无解",
                            挡叶=k,
                            证据=leaf["记录"],
                        )
                        break
            evidence = fit.steps[:]
            if not r and time.monotonic() < ex.end:
                news, trial = align_after_cut(
                    d / "多组" / "施工",
                    p,
                    ss,
                    t,
                    min(a.seconds, 12),
                    min(ex.end, time.monotonic() + a.bank),
                )
                output(d / "多组" / "过程.json", trial)
                if news or trial.get("结果") == "定边证无解":
                    r = trial
            if not r and time.monotonic() < ex.end:
                news, r, fit = negotiate(
                    ex,
                    p,
                    t,
                    ss,
                    d,
                    min(8, a.seconds),
                    16,
                    min(ex.end, time.monotonic() + 40),
                )
                evidence.extend(fit.steps)
            if (
                not news
                and (not r or r["结果"] == "对格未成")
                and time.monotonic() < ex.end
            ):
                news, r, fit = match(
                    ex,
                    p,
                    t,
                    ss,
                    d,
                    min(12, a.seconds),
                    min(ex.end, time.monotonic() + a.slots),
                    100,
                )
                evidence.extend(fit.steps)
            if not r:
                r = dict(结果="墙钟到，未判")
            if "轮" in r:
                r["协商轮"] = r.pop("轮")
            row = dict(
                轮=ex.step,
                动作=label,
                类别="缩框",
                目录=d.name,
                宽高=t["父"]["框"][2:],
                复核=True,
                **r,
            )
            output(d / "过程.json", dict(**row, 叶步=evidence))
            record(ex.journal, row)
            if news:
                ex.accept(t, news, label + " 经末轮复核摆通")
                ex.main()
                accepted = True
                break
        status(ex)
        if not accepted:
            break


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("name")
    ap.add_argument("--seconds", type=float, default=35)
    ap.add_argument("--bank", type=float, default=90)
    ap.add_argument("--slots", type=float, default=75)
    ap.add_argument("--budget", type=float, default=750)
    ap.set_defaults(
        root=ROOT, branch="基本", allow_interval=True, min_seconds=5, adjust=None
    )
    finish(ap.parse_args())
