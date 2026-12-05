"""末图删线仅剩少数错位时，冻结已对齐的缝，沿实际冲突边逐组枚举格位。"""

import argparse
from collections import Counter
from pathlib import Path
import time
from settings import ROOT, read, output
from leaf import record
from plans import segments
from fit import Fit, pin_rows, satisfies, seal
from press import MapExperiment, status
from rescue import with_hint_pins
from 格组 import Slots
from untangle import resolve
from seam_cycles import cycles


def match(p, ss, d, end, seconds):
    qs = p["叶"]
    old = {
        k: {
            (r["边"], r["向"], r["货"], r["速"], r["格"])
            for nb, r in pin_rows(p, k, s)
            if nb in qs
        }
        for k, s in ss.items()
    }
    preferred = {k: dict(q, 过界带=ss[k]["实际格位"]) for k, q in qs.items()}
    hist = []
    for relax in (False, True):
        master = Slots(p, preferred)
        votes = Counter()
        names = {}
        members = {}
        for k, terms in master.terms.items():
            for t, v in terms.items():
                members.setdefault(v.index, []).append((k, t))
                votes[v.index] += int(t in old[k])
                names[v.index] = v
        badpairs = {
            frozenset(k for k, t in members[i]) for i, n in votes.items() if n == 1
        }
        # Restrict all other shared segments to their mutually witnessed slots.
        for i, v in names.items():
            pair = frozenset(k for k, t in members[i])
            if pair not in badpairs or (votes[i] == 2 and not relax):
                master.m.add(v == int(votes[i] == 2))
        while time.monotonic() < end:
            code, pins = master.ask()
            if not pins:
                hist.append(dict(格组主问题=code, 放开同缝已对口=relax))
                break
            chosen = {}
            # Start at an actual conflict, without re-solving independent leaves.
            items = sorted(qs, key=lambda k: (not any(k in z for z in badpairs), k))
            for k in items:
                q = master.contract(qs[k], pins.get(k, []))
                if satisfies(q, ss[k]):
                    chosen[k] = ss[k]
                    continue
                fit = Fit(ROOT, d, seconds)
                r, s = fit.ask(
                    p,
                    k,
                    q,
                    "冻结无冲突公边",
                    segments=segments(p, k),
                    incumbent=with_hint_pins(ss[k], q),
                    seconds=max(0.1, min(seconds, end - time.monotonic())),
                )
                if not s:
                    signature = tuple(sorted(pins[k]))
                    master.cut(k, signature)
                    hist.append(
                        dict(
                            叶=k,
                            结果=r["状态"],
                            内部口=signature,
                            证据=r["记录"],
                            放开同缝已对口=relax,
                        )
                    )
                    break
                chosen[k] = s
            if len(chosen) != len(qs):
                continue
            try:
                acc = seal(d, p, chosen)
                return chosen, dict(结果="零步通过", 用地=acc, 试格=hist)
            except Exception as exc:
                hist.append(dict(父图验收=repr(exc)))
                if cycles(p, chosen):
                    alt, r = resolve(
                        p, chosen, d, min(end, time.monotonic() + 30), min(seconds, 12)
                    )
                    if alt:
                        return alt, dict(结果="零步通过", 解圈=r, 试格=hist)
            active = [
                names[i]
                for i, ends in members.items()
                if all(t in pins.get(k, []) for k, t in ends)
                and frozenset(k for k, t in ends) in badpairs
            ]
            master.m.add(sum(active) < len(active))
    return None, dict(结果="冻结无冲突边未成", 试格=hist)


def run(a):
    ex = MapExperiment(a)
    if not ex.setup():
        return
    while time.monotonic() < ex.end:
        table = read(ex.base / "末轮核账.json")
        accepted = False
        for cut in table["逐刀"]:
            r = cut["记录"]
            if not r or r["结果"] in (
                "机身证无解",
                "定边证无解",
                "定段证无解",
                "公共边格组证无解",
            ):
                continue
            t = read(ex.base / r["目录"] / "提案.json")
            options = []
            for f in ex.base.glob("试验-*/多组/邻口基准.json"):
                prior = read(f)
                if prior["分法"] == t and 0 < prior["错位端数"] <= a.mismatch:
                    options.append((prior["错位端数"], str(f), prior["叶见证"]))
            if not options or time.monotonic() >= ex.end:
                continue
            delta, ref, ss = min(options, key=lambda v: v[:2])
            ex.count += 1
            d = ex.base / f"试验-{ex.count:05d}"
            output(d / "提案.json", t)
            found, row = match(
                t, ss, d, min(ex.end, time.monotonic() + a.slice), a.seconds
            )
            event = dict(
                轮=ex.step,
                类别="缩框",
                复核=True,
                动作=cut["动作"],
                目录=d.name,
                宽高=t["父"]["框"][2:],
                参考=str(Path(ref).relative_to(ROOT)),
                起始错位端数=delta,
                **row,
            )
            output(d / "过程.json", event)
            record(ex.journal, event)
            if found:
                ex.accept(t, found, cut["动作"] + " 冻结其余接缝")
                ex.main()
                status(ex)
                accepted = True
                break
        if not accepted:
            break
    status(ex)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("name")
    ap.add_argument("--seconds", type=float, default=10)
    ap.add_argument("--slice", type=float, default=240)
    ap.add_argument("--budget", type=float, default=700)
    ap.add_argument("--mismatch", type=int, default=8)
    ap.set_defaults(
        root=ROOT, branch="基本", allow_interval=True, min_seconds=5, adjust=None
    )
    run(ap.parse_args())
