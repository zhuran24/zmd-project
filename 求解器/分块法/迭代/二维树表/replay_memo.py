"""用当时的实物、回话和文件时刻重放加速对格，补核初版同刀内存命中。"""

import argparse
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import accelerated_press as press
import join2d
from audit2d import compare_contracts, condition_signature, reuse_witness
from leaf import key, model_key, output, read, translate
from press2d import rows


class DeadlineEdge(Exception):
    """历史回话用尽，调用位置邻近原时限。"""


def check(test, message):
    if not test:
        raise ValueError(message)


@dataclass
class HistoricalStep:
    step: dict
    log: dict
    physical: list


def align_steps(root, folder, event):
    calls = rows(folder / "叶调用.jsonl")
    steps, loose, unmatched = [], [], []
    left = 0
    plan = read(folder / "提案.json")
    for current in calls:
        if current["阶段"] == "实物删线":
            source = root / current["记录"]
            actual = read(source / "题目.json")
            conditions = model_key(actual)
            expected = plan["叶"][current["叶"]]
            check(actual["框"] == expected["框"] and key(conditions) == key(model_key(expected)),
                  f"删线施工合同与提案不合 {folder.name}")
            check(read(source / "结果.json")["状态"] == current["结果"], "删线结果与原记录不同")
            if current["结果"] == "摆出":
                reuse_witness(source, actual, expected, conditions)
            loose.append(dict(叶=current["叶"], 记录=current["记录"], 目标合同=actual,
                              目标条件=conditions, 目标键=key(conditions), 状态=current["结果"]))
        else:
            target = current["目标合同"]
            conditions = current["目标条件"]
            check(key(condition_signature(target, conditions)) == key(conditions), "叶调用目标键无效")
    for step in event["叶步"]:
        match = next((i for i in range(left, len(calls)) if (
            calls[i]["叶"], calls[i]["记录"], calls[i]["结果"], calls[i]["阶段"] == "本刀同合同取表"
        ) == (step["叶"], step["记录"], step["状态"], bool(step.get("取表")))), None)
        check(match is not None, f"叶步无对应调用 {folder.name} {step}")
        physical = calls[left:match + 1]
        end = calls[match]
        for prior in physical[:-1]:
            if prior["阶段"] in ("实物删线", "当轮已接受实物平移"):
                continue
            check(prior["叶"] == end["叶"] and key(prior["目标条件"]) == key(end["目标条件"]),
                  f"下层串联请求目标不同 {folder.name}")
        steps.append(HistoricalStep(step, end, physical))
        left = match + 1
    for call in calls[left:]:
        if call["阶段"] not in ("实物删线", "当轮已接受实物平移"):
            unmatched.append(call)
    check(not unmatched, f"叶调用没有归入历史叶步 {folder.name}")
    return steps, calls, loose


class History:
    def __init__(self, root, source, event, known, original_deadline, envelope):
        self.root, self.source, self.event = root, source, event
        self.events = known
        self.position = 0
        self.memo, self.hits, self.proof = {}, [], None
        self.deep = event["补试档"] != "原生"
        self.now = (source / "提案.json").stat().st_mtime
        self.deadline = original_deadline
        self.finished = (source / "过程.json").stat().st_mtime
        self.logger_enabled = any(step.step.get("取表") for step in known)
        self.edge = False
        self.envelope = envelope

    def clock(self):
        if self.envelope and self.at_limit():
            return min(self.now, self.deadline - 0.001)
        return self.now

    def at_limit(self):
        return self.position == len(self.events) and self.finished >= self.deadline - 0.13

    def advance(self, calls):
        for call in calls:
            if not call["复用"] and call["记录"]:
                stamp = (self.root / call["记录"] / "结果.json").stat().st_mtime
                self.now = max(self.now, stamp)

    def reuse(self, k, q, band, reference, phase):
        observed = [r for r in rows(self.source / "叶调用.jsonl") if r["阶段"] == phase and r["叶"] == k]
        check(len(observed) == 1, f"平移日志无法定位 {self.source.name} {k}")
        row = observed[0]
        check(row["记录"] == reference and key(row["目标条件"]) == key(model_key(q, band)),
              f"原叶平移目标不合 {self.source.name} {k}")

    def matches_step(self, current, k, q, band, phase, memo):
        return (current.step["叶"], current.step["用途"], bool(current.step.get("取表")),
                current.log["目标合同"]["框"], key(current.log["目标条件"])) == (
                    k, phase, memo, q["框"], key(model_key(q, band)))

    def request(self, plan, k, q, band, seed, phase):
        target = model_key(q, band)
        token = key(target)
        current = self.events[self.position] if self.position < len(self.events) else None
        if token in self.memo:
            previous, r, witness = self.memo[token]
            logged = current is not None and self.matches_step(current, k, q, band, phase, True)
            if self.logger_enabled and not logged:
                self.at_edge()
                raise ValueError(f"启用记账的同刀命中无历史叶步 {self.source.name} {k}")
            if logged:
                check(current.log["记录"] == previous.log["记录"], "同刀命中引用与首次回话不同")
                self.position += 1
            first = previous.log
            source = self.root / r["记录"]
            q0 = read(source / "题目.json")
            c0 = read(source / "条件.json") if (source / "条件.json").exists() else None
            check(token == key(first["目标条件"]), "同刀先问与命中的模型键不同")
            compare_contracts(q0, q, c0, target, r["状态"])
            if witness:
                reuse_witness(source, q0, q, target)
            self.hits.append(dict(
                叶=k, 用途=phase, 阶段="本刀同合同取表", 状态=r["状态"], 记录=r["记录"],
                目标合同=q, 目标条件=target, 目标键=token, 首问叶=first["叶"], 首问合同=first["目标合同"],
                首问条件=first["目标条件"], 首问键=key(first["目标条件"]), 原题合同=q0, 原题条件=c0,
                截至叶步=self.position, 此后仍有落盘叶步=self.position < len(self.events),
                已见落盘=logged, 正例独立核目标=bool(witness),
                初版返回见证绝对框=first["目标合同"]["框"] if witness and not self.logger_enabled else None,
            ))
            if self.logger_enabled and witness:
                witness = translate(witness, first["目标合同"]["框"], q["框"])
            return r, witness
        if current is None or not self.matches_step(current, k, q, band, phase, False):
            if self.envelope and self.at_limit():
                self.edge = True
                # At most the original sub-50 ms preflight can follow the last archival call.
                return dict(状态="没结论", 原因="本刀时限"), None
            self.at_edge()
            raise ValueError(f"历史下一叶步与复算不合 {self.source.name} {self.position} {k} {token}")
        self.position += 1
        self.advance(current.physical)
        path = self.root / current.log["记录"]
        r = dict(read(path / "结果.json"), 记录=current.log["记录"])
        witness = None
        if r["状态"] == "摆出":
            q0 = read(path / "题目.json")
            witness = translate(read(path / "见证.json"), q0["框"], q["框"])
        self.memo[token] = current, r, witness
        if r.get("CP") == "INFEASIBLE" and all("格" not in v for v in q["过界带"]):
            self.proof = dict(结果="定段证无解" if band else "定边证无解", 挡叶=k, 证据=r["记录"])
        return r, witness

    def at_edge(self):
        if self.at_limit():
            self.edge = True
            raise DeadlineEdge

def replay_cut(root, out, folder, actual, observed, calls, deadline, *, envelope=False):
    prior = folder.parent / f"接受-{actual['轮'] - 1:02d}"
    old = read(prior / "分法.json")
    p = read(folder / "提案.json")
    if not observed:
        return [], "未发实际叶步，内存初始为空", False
    x = History(root, folder, actual, observed, deadline, envelope)
    shadows = SimpleNamespace(root=root, p=old, ss=read(prior / "叶见证.json"),
                              count=int(folder.name.rsplit("-", 1)[1]))
    refs = {k: str((prior / "平移来源" / k).relative_to(root)) for k in old["叶"]}
    notes = []
    counter = 0

    def variants(_before, _after, _old, _axis, _root, _dest, k, _stop):
        for row in calls:
            if row["叶"] == k and row["阶段"] == "实物删线":
                x.advance([row])
                if row["结果"] == "摆出":
                    yield read(root / row["记录"] / "见证.json")

    def seal(_folder, plan, witnesses):
        nonlocal counter
        counter += 1
        return join_seal(out / f"复拼-{counter}", plan, witnesses)

    join_seal = join2d.seal
    with (patch.object(press, "monotonic", x.clock),
          patch.object(join2d, "monotonic", x.clock), patch.object(press, "variants", variants),
          patch.object(press, "seal", seal), patch.object(join2d, "seal", seal)):
        try:
            chosen = press.FastPress.connect(shadows, p, out, x, refs, notes)
        except DeadlineEdge:
            chosen = None
    check(x.position == len(observed), f"历史叶步未重演完 {folder.name}: {x.position}/{len(observed)}")
    if chosen:
        check(key(read(folder / "叶见证.json")) == key(chosen), f"重演拼图与落盘不同 {folder.name}")
    success = actual["结果"] == "零步通过"
    check(bool(chosen) == success, f"重演结果与历史不同 {folder.name}")
    if not x.edge and not envelope:
        check(key(notes) == key(actual["对格"]), f"对格回话与历史不同 {folder.name}")
    return x.hits, "截至末叶步" if x.edge else "重演到返回", x.now


def terminal_overran(root, observed, native_limit):
    if not observed:
        return None
    row = observed[-1].log
    if row["阶段"] != "搜图" or row["复用"] or row["结果"] != "没结论":
        return None
    call = read(root / row["记录"] / "结果.json")
    # The caller passed the remaining cut time when this limit was smaller than
    # the regular native slice. The stored runtime is rounded to milliseconds.
    if call["时限"] < native_limit and call["总秒"] - 0.0005 > call["时限"]:
        return dict(末原生调用=row["记录"], 当时剩余时限秒=call["时限"], 原生墙钟秒=call["总秒"],
                    记时精度秒=0.001, 结论="最后实问已经越过本刀时限，下一个对格入口来不及执行")
    return None


def hit_identity(hit):
    return (hit["叶"], hit["用途"], hit["目标键"], hit["记录"], hit["截至叶步"])


def audit_case(root, name, out):
    base = root / name
    start = base / "挤加速启动.jsonl"
    [settings] = rows(start)
    absolute = start.stat().st_mtime + settings["总预算秒"]
    case = []
    confirmed, uncertain, ruled_out = [], [], []
    for path in sorted((base / "基本").glob("试验-*/过程.json")):
        actual = read(path)
        if "补试档" not in actual:
            continue
        folder = path.parent
        observed, calls, trim = align_steps(root, folder, actual)
        per_cut = settings["基础或加时单刀秒"][actual["补试档"] != "原生"]
        deadline = min(absolute, (folder / "提案.json").stat().st_mtime + per_cut)
        description = dict(试验=folder.name, 叶步数=len(observed), 原日志数=len(calls), 删线合同=trim,
                           目标字段齐全=sum("目标合同" in r and "目标条件" in r for r in calls),
                           原日志内存命中=sum(bool(s.step.get("取表")) for s in observed),
                           下层实问=sum(not r["复用"] and r["阶段"] != "实物删线" for r in calls),
                           实物删线数=len(trim), 原日志取表=sum(r["复用"] for r in calls))
        if name == "44甲细":
            memo = {}
            for s in observed:
                k = key(s.log["目标条件"])
                if s.step.get("取表"):
                    old = memo[k]
                    check(s.log["记录"] == old["记录"], "已记录的同刀命中来源并非原查询")
                    source = root / s.log["记录"]
                    q0 = read(source / "题目.json")
                    q, status = s.log["目标合同"], s.log["结果"]
                    c0 = read(source / "条件.json") if (source / "条件.json").exists() else None
                    compare_contracts(q0, q, c0, s.log["目标条件"], status)
                    if status == "摆出":
                        reuse_witness(source, q0, q, s.log["目标条件"])
                else:
                    check(k not in memo, "同键已执行却没有标成同刀内存命中")
                    memo[k] = s.log
            description["锚点"] = "新版逐条对账，原日志已列"
        else:
            hits, anchor, last = replay_cut(root, out / name / folder.name, folder, actual, observed, calls, deadline)
            description["锚点"] = anchor
            near = path.stat().st_mtime >= deadline - 0.13 and actual["结果"] != "零步通过"
            for hit in hits:
                if hit["已见落盘"]:
                    continue
                row = dict(hit, 试验=folder.name, 提案=str((folder / "提案.json").relative_to(root)))
                if not hit["此后仍有落盘叶步"] and near:
                    uncertain.append(dict(
                        row, 锚点="末实问后且原时限附近",
                        最后原回话到过程写入毫秒=round(1000 * (path.stat().st_mtime - last), 3),
                        条件相等=True, 是否实际发生="未能断言",
                    ))
                else:
                    confirmed.append(dict(row, 锚点="下一落盘叶步" if hit["此后仍有落盘叶步"] else anchor))
            if near:
                hypothetical, _, _ = replay_cut(
                    root, out / name / folder.name / "时限包络", folder, actual, observed, calls, deadline,
                    envelope=True,
                )
                budget = Counter(hit_identity(hit) for hit in hits)
                overrun = terminal_overran(root, observed, settings["单问原生秒"])
                for hit in hypothetical:
                    token = hit_identity(hit)
                    if budget[token]:
                        budget[token] -= 1
                        continue
                    row = dict(hit, 试验=folder.name, 提案=str((folder / "提案.json").relative_to(root)),
                               锚点="时限包络中的后续对格", 条件相等=True)
                    if overrun:
                        ruled_out.append(dict(row, 排除依据=overrun))
                    else:
                        uncertain.append(dict(row, 是否实际发生="未能断言"))
        case.append(description)
    logged = sum(r["原日志内存命中"] for r in case)
    result = dict(
        案例=name, 逐刀=case, 补核确认=confirmed, 边沿未能确定=uncertain, 时限排除=ruled_out,
        同刀内存命中区间=[logged + len(confirmed), logged + len(confirmed) + len(uncertain)],
        原下层实问=sum(r["下层实问"] for r in case), 原实物删线=sum(r["实物删线数"] for r in case),
        原日志取表=sum(r["原日志取表"] for r in case), 原已记同刀内存命中=logged,
    )
    output(out / f"{name}.json", result)
    print(name, "试刀", len(case), "叶步", sum(d["叶步数"] for d in case),
          "已记内存", sum(d["原日志内存命中"] for d in case),
          "补核确认", len(confirmed), "边沿未确定", len(uncertain), flush=True)
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("cases", nargs="*", default=["44丁", "44甲细"])
    args = parser.parse_args()
    root = args.root.resolve()
    if root == press.RUN.resolve() or not root.is_relative_to(press.RUN.resolve()):
        parser.error("须指定运行批子目录")
    press.install(press.FIXTURE_SECONDS)
    for name in args.cases:
        audit_case(root, name, root / "补核" / "内存复用")
