"""从零步见证沿一格缩线更新。等面积变换须在下一次缩线成功后才提交。"""

import argparse
import itertools
import os
from unittest.mock import patch
import time
from pathlib import Path
from leaf import RUN, cost, fixed, key, output, read, record
from contracts import external_work
from fit import Fit, seal
from plans import border_moves, cuts, flow_moves, machine_moves, start
from 起图 import original, SEEDS, TAGS


def proposal_order(p, ss):
    trials = list(cuts(p))

    def priority(entry):
        _, t = entry
        frac = []
        for k, q in p["叶"].items():
            w, h = q["框"][2:]
            if [w, h] != t["叶"][k]["框"][2:]:
                from contracts import area_account

                frac.append(area_account(q, ss[k]["施工清单"])["空格"] / (w * h))
        return -min(frac)

    return sorted(trials, key=priority)


class Experiment:
    def __init__(self, args):
        self.args = args
        self.root = external_work(args.root)
        self.base = self.root / args.name / args.branch
        self.base.mkdir(parents=True, exist_ok=True)
        self.journal = self.base / "尝试.jsonl"
        self.end = time.monotonic() + args.budget
        self.count = sum(1 for _ in self.base.glob("试验-*"))
        self.step = 0
        self.p = self.ss = None

    def attempt(self, label, t, old, ss, role="缩框", **options):
        self.count += 1
        d = self.base / f"试验-{self.count:05d}"
        output(d / "提案.json", t)
        fit = Fit(self.root, d, self.args.seconds, min_seconds=self.args.min_seconds)
        if self.args.branch == "跨桩" and old:
            from relax import cross_supply

            fit.electric = cross_supply(old, ss, t, options.pop("parity", 0))
            options["changed_extra"] = list(fit.electric)
        if role == "等面积调整" and label.startswith("并块 "):
            from relax import merge_witness

            new = merge_witness(old, t, ss)
            seal(d, t, new)
            resp = dict(
                结果="零步通过", 对格=[dict(方法="接缝接成块内实线", 结果="零步通过")]
            )
        else:
            new, resp = fit.test(t, old, ss, **options)
        row = dict(
            轮=self.step,
            动作=label,
            类别=role,
            目录=d.name,
            宽高=t["父"]["框"][2:],
            **resp,
        )
        output(d / "过程.json", dict(**row, 叶步=fit.steps))
        record(self.journal, row)
        print(self.count, self.step, role, label, row["宽高"], resp["结果"], flush=True)
        return new, fit

    def press(self, d, t, ss, label, electric=None):
        fit = Fit(self.root, d, self.args.seconds, min_seconds=self.args.min_seconds)
        if electric:
            fit.electric = electric
        acc = fit.minimize(t, ss, deadline=self.end)
        if not self.args.allow_interval:
            bounds = acc["附加占格界"]
            while (
                any(lo != hi for lo, hi in bounds.values())
                and time.monotonic() < self.end
            ):
                before = dict(ss)
                with patch.dict(os.environ, SQUEEZE_FLOW="1", SQUEEZE_LP="1"):
                    for k, (lo, hi) in list(bounds.items()):
                        left = self.end - time.monotonic()
                        if lo == hi or left <= 0:
                            continue
                        q = t["叶"][k]
                        r, sol = fit.ask(
                            t,
                            k,
                            fixed(q, ss[k]),
                            "最优加时",
                            seconds=min(left, max(30, 2 * self.args.min_seconds)),
                            minimize=True,
                            incumbent=ss[k],
                        )
                        if sol and cost(sol) <= cost(ss[k]):
                            ss[k] = sol
                        bounds[k] = [max(lo or 0, r.get("下界", 0)), cost(ss[k])]
                try:
                    acc = seal(d, t, ss)
                except Exception:
                    ss.update(before)
                    acc = seal(d, t, ss)
                    for k, s0 in ss.items():
                        bounds[k][1] = cost(s0)
                acc["附加占格界"] = bounds
                output(d / "用地.json", acc)
            if any(lo != hi for lo, hi in bounds.values()):
                output(d / "待压占格.json", dict(动作=label, 附加占格界=bounds))
                output(
                    self.base / "停止.json",
                    dict(
                        原因="占格加时结束仍有未闭合区间",
                        待证目录=d.name,
                        待证框=t["父"]["框"],
                        末框=self.p["父"]["框"] if self.p else None,
                        接受数=self.step,
                        试验数=self.count,
                    ),
                )
                print("候选图已过零步，最优未证齐", d.name, flush=True)
                raise SystemExit(0)
        return acc

    def accept(self, t, ss, label, electric=None):
        d = self.base / f"接受-{self.step:02d}"
        acc = self.press(d, t, ss, label, electric)
        output(
            d / "接受.json",
            dict(轮=self.step, 动作=label, 附加条件=electric or {}, **acc),
        )
        self.p, self.ss = t, ss
        record(
            self.base / "接受.jsonl", dict(轮=self.step, 动作=label, 目录=d.name, **acc)
        )
        print("接受", self.step, label, t["父"]["框"], acc["占格"], flush=True)
        self.step += 1

    def setup(self):
        records = self.base / "接受.jsonl"
        if records.exists():
            import json

            last = json.loads(records.read_text().splitlines()[-1])
            d = self.base / last["目录"]
            strict = self.base.parent / "严格重放" / last["目录"]
            if (
                self.args.branch == "基本"
                and not self.args.allow_interval
                and (strict / "用地.json").exists()
                and read(strict / "定格合同.json") == read(d / "定格合同.json")
            ):
                d = strict
            self.p, self.ss = read(d / "分法.json"), read(d / "叶见证.json")
            self.step = last["轮"] + 1
            if not self.args.allow_interval and any(
                lo != hi for lo, hi in read(d / "用地.json")["附加占格界"].values()
            ):
                extra = read(d / "接受.json").get("附加条件", {})
                self.press(
                    self.base / "接续压格" / last["目录"],
                    self.p,
                    self.ss,
                    "接续上一轮",
                    extra,
                )
            return True
        if self.args.branch != "基本":
            base = self.base.parent / "基本"
            if not (base / "停止.json").exists():
                raise ValueError("先完成基本分支")
            import json

            row = json.loads((base / "接受.jsonl").read_text().splitlines()[-1])
            d = base / row["目录"]
            self.p, self.ss = read(d / "分法.json"), read(d / "叶见证.json")
            dest = self.base / "接受-00"
            dest.mkdir(parents=True, exist_ok=True)
            acc = seal(dest, self.p, self.ss)
            assert acc["占格"] == row["占格"]
            acc["附加占格界"] = row["附加占格界"]
            output(dest / "用地.json", acc)
            first = dict(轮=0, 动作="基本分支末图", 目录=dest.name, **acc)
            output(dest / "接受.json", first)
            record(records, first)
            self.step = 1
            return True
        if self.args.name in TAGS:
            p, s = original(self.args.name, self.args.source)
            self.accept(p, s, "原手工起图")
            return True
        if self.args.name == "44台":
            from 种乙 import seed_beta

            return seed_beta(self)
        starts = [(17, 17), (20, 18), (23, 18), (25, 18)]
        for w, h in starts:
            if time.monotonic() > self.end:
                break
            p = start(3, w, h)
            s, _ = self.attempt(f"试起点 {w}×{h}", p, None, {}, "起点")
            if s:
                self.accept(p, s, "放宽取得起点")
                return True
        return False

    def shrink(self, p, ss, prefix="", role="缩框", parity=0):
        for label, t in proposal_order(p, ss):
            if time.monotonic() > self.end:
                return False
            opts = {"parity": parity} if self.args.branch == "跨桩" else {}
            new, fit = self.attempt(prefix + label, t, p, ss, role, **opts)
            if new:
                self.accept(t, new, prefix + label, fit.electric)
                return True
        return False

    def adjustments(self, p):
        if self.args.branch == "并块" and not any("+" in k for k in p["叶"]):
            from relax import merges

            return merges(p)
        streams = [iter(border_moves(p)), iter(machine_moves(p)), iter(flow_moves(p))]
        return (
            v
            for batch in itertools.zip_longest(*streams)
            for v in batch
            if v is not None
        )

    def main(self):
        if not self.setup():
            output(self.base / "停止.json", dict(原因="起点未拼成", 试验数=self.count))
            return
        reason = "本次调整预算用完"
        while time.monotonic() < self.end:
            p, ss = self.p, self.ss
            initial_merge = self.args.branch == "并块" and not any(
                "+" in k for k in p["叶"]
            )
            if not initial_merge and self.shrink(p, ss):
                continue
            if self.args.branch == "跨桩" and self.shrink(
                p, ss, "交换供电侧 ", parity=1
            ):
                continue
            accepted = False
            seen = set()
            tested = 0
            for label, t in self.adjustments(p):
                if time.monotonic() > self.end or (
                    self.args.adjust is not None and tested >= self.args.adjust
                ):
                    break
                sig = key(t)
                if sig in seen:
                    continue
                seen.add(sig)
                tested += 1
                temp, fit = self.attempt(label, t, p, ss, "等面积调整")
                if temp and self.shrink(t, temp, label + " 后 ", "调整后缩框"):
                    accepted = True
                    break
            if not accepted:
                if self.args.adjust is None or tested < self.args.adjust:
                    reason = "枚举的等面积调整已试完"
                break
        if time.monotonic() >= self.end:
            reason = "墙钟预算到"
        output(
            self.base / "停止.json",
            dict(
                原因=reason,
                接受数=self.step,
                末框=self.p["父"]["框"],
                试验数=self.count,
            ),
        )


def cli():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("name", choices=[*TAGS, "18台", "44台"])
    ap.add_argument("--root", type=Path, default=RUN)
    ap.add_argument("--source", type=Path, default=SEEDS)
    ap.add_argument("--branch", choices=["基本", "跨桩", "并块"], default="基本")
    ap.add_argument("--seconds", type=float, default=22)
    ap.add_argument("--min-seconds", type=float, default=150)
    ap.add_argument("--budget", type=float, default=2700)
    ap.add_argument(
        "--adjust", type=int, help="本轮等面积调整数上限，默认穷尽枚举或到墙钟预算"
    )
    ap.add_argument(
        "--allow-interval",
        action="store_true",
        help="复现实验初测，允许保留占格区间后探索下一轮",
    )
    return ap.parse_args()


if __name__ == "__main__":
    Experiment(cli()).main()
