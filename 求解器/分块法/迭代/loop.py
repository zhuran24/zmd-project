"""递归 LBBD。各节点的日志独立，只有已证明的否定可以向上冒泡为证明。"""

import argparse
import json
import hashlib
import os
import resource
import subprocess
import sys
import time
from collections import Counter
from pathlib import Path

from contracts import (
    ROOT,
    EXACT,
    cases,
    key,
    read,
    output,
    external_work,
    normalized,
    shape_counts,
    area_account,
    validate_contract,
)
from geometry_master import Covers, pack
from master import Master, cp
from assemble import join, Rejected
from proofs import (
    anonymous,
    orientations,
    pin_core,
    side_counts,
    variants,
    shrink_counts,
)
from transport import lower_bound
from contracts import SIDES, geometry_class, relocate
from audit import audit_plan
from policy import choose, max_descendant
import fastproof
from contracts import body_area

YES = "摆出"
NO = "证无解"
UNK = "没结论"
ERR = "程序或验收错误"


def seconds(t):
    return round(time.monotonic() - t, 4)


class Loop:
    def __init__(self, a, work):
        self.a = a
        self.work = work
        work.mkdir(parents=True, exist_ok=True)
        self.log = work / "逐轮.jsonl"
        self.cache = work / "缓存"
        self.count = Counter()
        self.proofs = {}
        self.body_cuts = set()
        self.anonymous_cuts = {}
        self.translations = {}
        self.completed = {}
        self.quick_proofs = {}
        self.imported = {}
        self.deadline = time.monotonic() + a.budget
        self.t0 = time.monotonic()
        self.node = 0

    def event(self, kind, **row):
        row = dict(事件=kind, 墙钟秒=seconds(self.t0), **row)
        with self.log.open("a") as f:
            f.write(json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n")

    def search_hint(self, q, path, trial, node):
        seconds = min(
            getattr(self.a, "search_hint", 0), self.deadline - time.monotonic()
        )
        if seconds <= 0:
            return []
        target = trial / "搜索提示.json"
        mode = "fixed" if any("格" in r for r in q["过界带"]) else "free"
        env = dict(
            os.environ,
            LOWER_BUILD_DIR=str(self.work / "提示编译"),
            LOWER_RUN_DIR=str(self.work / "提示运行"),
        )
        with (trial / "提示.log").open("w") as log:
            result = subprocess.run(
                [
                    EXACT.parent / "下层/摆块",
                    path,
                    target,
                    "--mode",
                    mode,
                    "--seconds",
                    str(seconds),
                ],
                stdout=log,
                stderr=log,
                env=env,
            )
        accepted = False
        if result.returncode == 0 and target.exists():
            hint = read(target)
            if hint["状态"] == "摆通":
                parts = hint["施工清单"]["施工"]
                accepted = all(
                    r["种类"][0] not in ("分流器", "汇流器") for r in parts
                ) and all(
                    all(b[k] == v for k, v in a.items())
                    for a, b in zip(q["过界带"], hint["实际格位"], strict=True)
                )
        self.event("起手提示", 节点=node, 采用=accepted)
        return ["--hint", str(target)] if accepted else []

    def leaf_call(self, p, limit, phase, node):
        q = normalized(p, phase == "放格")
        digest = key(q)
        d = self.cache / digest
        t = time.monotonic()
        ans = d / "结论.json"
        if ans.exists():
            ans = read(ans)
            self.count["缓存"] += 1
            self.event(
                "精确块",
                节点=node,
                阶段=phase,
                题号=digest,
                状态=ans["状态"],
                缓存=True,
                耗秒=seconds(t),
            )
            return ans
        d.mkdir(parents=True, exist_ok=True)
        trial = d / str(time.time_ns())
        trial.mkdir()
        f = trial / "题目.json"
        output(f, q)
        hint_args = self.search_hint(q, f, trial, node)
        self.count["精确调用"] += 1
        # The whole driver and all descendants already run in the memory scope.
        guard = max(18, 2 * limit + 12)
        remaining = max(0.01, self.deadline - time.monotonic())
        with (trial / "求解.log").open("w") as log:
            try:
                ret = subprocess.run(
                    [
                        sys.executable,
                        "-B",
                        EXACT / "exact.py",
                        f,
                        trial,
                        "--seconds",
                        str(limit),
                        "--workers",
                        str(self.a.workers),
                        "--direct",
                        *hint_args,
                    ],
                    stdout=log,
                    stderr=log,
                    timeout=min(guard, remaining + 1),
                )
                status = ret.returncode
            except subprocess.TimeoutExpired:
                status = "总墙钟截止" if remaining + 1 < guard else "外部时限"
        raw = trial / "exact.json"
        detail = ""
        if (
            (trial / "candidate.json").exists()
            and (not raw.exists() or status != 0)
            and time.monotonic() < self.deadline
        ):
            previous = status
            try:
                with (trial / "补验.log").open("w") as log:
                    check = subprocess.run(
                        [
                            sys.executable,
                            "-B",
                            Path(__file__).with_name("fixture_retry.py"),
                            trial,
                        ],
                        stdout=log,
                        stderr=log,
                        timeout=min(
                            18, max(0.01, self.deadline - time.monotonic() + 1)
                        ),
                    )
                if check.returncode == 0:
                    trial = trial / "补验"
                    raw = trial / "exact.json"
                    status = 0
            except subprocess.TimeoutExpired:
                pass
            self.event("试箱补验", 节点=node, 原退出=previous, 补验通过=status == 0)
        if raw.exists() and status == 0:
            r = read(raw)
            state = {"摆出": YES, "证无解": NO, "超时": UNK}[r["状态"]]
            detail = r["CP"]
        else:
            state = (
                UNK
                if status == "总墙钟截止"
                or (status == "外部时限" and not (trial / "candidate.json").exists())
                else ERR
            )
            detail = (
                str(status)
                if state == UNK
                else (trial / "求解.log").read_text()[-1800:]
            )
            if status == "外部时限" and state == ERR:
                detail = "已有 CP 见证，外部封口验收超时"
        result = dict(状态=state, 依据=detail, 文件=str(trial.relative_to(self.work)))
        if state in (YES, NO):
            output(d / "结论.json", result)
        self.event(
            "精确块",
            节点=node,
            阶段=phase,
            题号=digest,
            状态=state,
            缓存=False,
            时限=limit,
            耗秒=seconds(t),
            **{"依据": detail, "文件": result["文件"]},
        )
        self.count[state] += 1
        return result

    def leaf(self, p, limit, node):
        limit = max(0.01, min(limit, self.deadline - time.monotonic()))
        loose = self.leaf_call(p, limit, "放格", node)
        if loose["状态"] == NO:
            if self.a.proof_seconds and time.monotonic() < self.deadline:
                w, h = p["框"][2:]
                sc = tuple(shape_counts(p))
                ec = side_counts(p)
                st = anonymous(w, h, sc, ec, self.a.proof_seconds)
                self.event("匿名放宽", 节点=node, 宽高=[w, h], 机身=sc, 边线=ec, CP=st)
                if st == "INFEASIBLE":
                    original = (sc, ec)
                    sc, ec = shrink_counts(
                        w,
                        h,
                        sc,
                        ec,
                        max(
                            0,
                            min(self.a.proof_seconds, self.deadline - time.monotonic()),
                        ),
                    )
                    evidence = dict(
                        宽高=[w, h],
                        机身=sc,
                        边线=ec,
                        原机身=original[0],
                        原边线=original[1],
                        CP=st,
                    )
                    self.anonymous_cuts[w, h, sc, ec] = evidence
                    return dict(loose, 范围="三机身八边计数", 推广=evidence)
            return dict(loose, 范围="定边")
        if all("格" not in r for r in p["过界带"]):
            r = loose
        else:
            # A free witness may already obey every fixed lane. Canonicalise to
            # compare like lanes even if the CP decoder exchanges their IDs.
            if loose["状态"] == YES:
                s = read(self.work / loose["文件"] / "exact.json")
                actual = [
                    {k: r[k] for k in ("边", "货", "速", "向", "格")}
                    for r in s["实际格位"]
                ]
                if normalized(dict(p, 过界带=actual)) == normalized(p):
                    return dict(loose, 范围="定格", 解=s)
            if time.monotonic() >= self.deadline:
                return dict(状态=UNK, 依据="总时限，定格未调用", 范围="未调用")
            r = self.leaf_call(
                p, min(limit, self.deadline - time.monotonic()), "定格", node
            )
        if (
            r["状态"] == NO
            and self.a.proof_seconds
            and time.monotonic() < self.deadline
        ):
            partial = pin_core(p, self.a.proof_seconds)
            if partial is not None:
                output(self.work / r["文件"] / "冲突格.json", partial)
                return dict(
                    r,
                    范围=(
                        "部分格"
                        if any("格" in row for row in partial["过界带"])
                        else "定边"
                    ),
                    割题=partial,
                )
        if r["状态"] == YES:
            return dict(r, 范围="定格", 解=read(self.work / r["文件"] / "exact.json"))
        return dict(r, 范围="定格")

    def constrain(self, model, rs, soft, whole):
        """将所有适用于当前矩形的回话编入整张新模型。"""
        for i, r in enumerate(rs):
            for W, H, sc, ec in self.anonymous_cuts:
                for w, h, edges in orientations(W, H, ec):
                    if r[2] > w or r[3] > h:
                        continue
                    necessary = [
                        model.bool_ge(v, n) for v, n in zip(model.shapes[i], sc) if n
                    ]
                    for j, sid in enumerate(SIDES):
                        for d, io in enumerate(("进", "出")):
                            n = edges[2 * j + d]
                            if n:
                                terms = [
                                    v
                                    for g, runs in model.pins[i].items()
                                    if g[:2] == (sid, io)
                                    for v, _, _ in runs
                                ]
                                necessary.append(model.bool_ge(sum(terms), n))
                    model.m.add(model.and_(*necessary) == 0)
            for w, h, sc in self.body_cuts:
                if (r[2] <= w and r[3] <= h) or (r[2] <= h and r[3] <= w):
                    z = model.and_(
                        *(model.bool_ge(v, n) for v, n in zip(model.shapes[i], sc) if n)
                    )
                    model.m.add(z == 0)
            for cut in [
                *self.proofs.get(tuple(r), {}).values(),
                *soft.get(tuple(r), {}).values(),
            ]:
                model.m.add(model.match(i, cut["题"], cut["范围"] == "定边") == 0)
            for cut in self.translations.get(geometry_class(r), {}).values():
                cq = cut["题"]
                if tuple(cq["框"]) != r:
                    model.m.add(
                        model.match(i, relocate(cq, r), cut["范围"] == "定边") == 0
                    )
        for rs0, qs, reason in whole:
            if rs == rs0:
                model.m.add(
                    model.and_(*(model.match(i, q, False) for i, q in enumerate(qs)))
                    == 0
                )

    def check_candidate(self, model, candidate, node, k, pack_seconds):
        """纯机身装箱与最短配对的分离过程都属于上层。"""
        for i, q in enumerate(candidate):
            lower = lower_bound(q)
            if lower["运输格下界"] > lower["可用格上界"]:
                relaxed = lower_bound(q, True)
                free = relaxed["运输格下界"] > relaxed["可用格上界"]
                cq = normalized(q, free)
                ck = key(cq)
                cut = dict(
                    题=cq,
                    范围="定边" if free else "定格",
                    类别="上层算术",
                    依据=relaxed if free else lower,
                    局部格位组合上界=variants(cq),
                )
                self.proofs.setdefault(tuple(q["框"]), {})[ck] = cut
                model.m.add(model.match(i, cq, free) == 0)
                self.event("运输下界", 节点=node, 覆盖=k, 序=i, **cut)
                return NO
            w, h = q["框"][2:]
            sc = tuple(shape_counts(q))
            result = pack(w, h, sc, pack_seconds)
            if result != YES:
                self.event("机身检查", 节点=node, 框=q["框"], 机身=sc, 状态=result)
                if result == NO:
                    self.body_cuts.add((w, h, sc))
                    z = model.and_(
                        *(model.bool_ge(v, n) for v, n in zip(model.shapes[i], sc) if n)
                    )
                    model.m.add(z == 0)
                return result
        return YES

    def quick_proof(self, p, node, count):
        seconds_left = min(
            getattr(self.a, "fast_seconds", 0), self.deadline - time.monotonic()
        )
        if seconds_left <= 0 or count > 24:
            return None
        relaxation = fastproof.padded(p)
        if relaxation is None:
            return None
        w, h = relaxation[0]["框"][2:]
        if 3 * w * h > 5 * body_area(p):
            return None
        fingerprint = key(normalized(p, True))
        if fingerprint in self.quick_proofs:
            self.event("快证缓存", 节点=node, 题号=fingerprint)
            return dict(self.quick_proofs[fingerprint])
        folder = self.work / "快证" / str(node)
        t = time.monotonic()
        try:
            proof = fastproof.prove(
                p, folder, fastproof.binary(self.work), seconds_left
            )
        except (OSError, ValueError, subprocess.CalledProcessError) as err:
            self.event("快证程序错误", 节点=node, 题号=fingerprint, 依据=repr(err))
            return None
        self.event(
            "先摆后连",
            节点=node,
            题号=fingerprint,
            耗秒=seconds(t),
            文件=str(folder.relative_to(self.work)),
            **proof,
        )
        if not proof["可作原题硬割"]:
            return None
        result = dict(
            状态=NO,
            范围="定边",
            依据="补边放宽题由先摆后连穷尽",
            来源="先摆后连",
            文件=str(folder.relative_to(self.work)),
        )
        self.quick_proofs[fingerprint] = result
        return result

    def compute(self, p, depth, limit, movable=False, factory=False):
        self.node += 1
        node = self.node
        fingerprint = key(normalized(p, True))
        if fingerprint in self.imported:
            self.event("归档硬证", 节点=node, 题号=fingerprint)
            return dict(self.imported[fingerprint])
        family, cutoff, phase_seconds = choose(p, self.a)
        count = sum(p["规格"].values())
        direct = count <= cutoff
        phase_seconds *= limit / self.a.seconds
        self.event(
            "分层选择",
            节点=node,
            层=depth,
            内容=family,
            台数=count,
            直解上限=cutoff,
            直解=direct,
            每阶段秒=phase_seconds if direct else None,
        )
        quick = self.quick_proof(p, node, count)
        if quick is not None:
            return quick
        if direct:
            return self.leaf(p, phase_seconds, node)
        dest = self.work / "节点" / str(node)
        dest.mkdir(parents=True)
        output(dest / "父题.json", p)
        layouts = Covers(
            p,
            sum(p["规格"].values()),
            cutoff,
            movable,
            self.a.covers == "all",
        )
        if depth == 0 and getattr(self.a, "first_bands", False):
            target = min(8, max(2, (count + cutoff - 1) // cutoff))
            k = next(
                (
                    i
                    for i, rs in enumerate(layouts.items)
                    if len(rs) == target and all(r[2] == p["框"][2] for r in rs)
                ),
                None,
            )
            if k is not None:
                layouts.items.insert(0, layouts.items.pop(k))
        soft = {}
        whole = []
        hard_layouts = set()
        temp_layouts = set()
        roundno = 0
        cursor = 0
        while time.monotonic() < self.deadline:
            effort = max(1, limit / self.a.seconds)
            rounds = self.a.rounds if depth == 0 else self.a.inner_rounds * effort
            if roundno >= rounds:
                break
            start = time.monotonic()
            attempts = 0
            children = None
            unknown_layout = False
            # Disjunction over covers. Each proposal satisfies all accumulated cuts.
            searched = set()
            upper_end = min(self.deadline, start + self.a.upper_budget * effort)
            while time.monotonic() < upper_end:
                if layouts.done and layouts.items:
                    cursor %= len(layouts.items)
                k = cursor
                rs = layouts.get(k, upper_end)
                if rs is None:
                    if layouts.done and layouts.items and k >= len(layouts.items):
                        cursor = 0
                        continue
                    break
                if k in searched:
                    break
                searched.add(k)
                cursor += 1
                attempts += 1
                if k in hard_layouts or k in temp_layouts:
                    continue
                model = Master(
                    p,
                    rs,
                    movable,
                    max_descendant(p, self.a),
                    self.a.cap,
                    self.a.slots,
                    self.a.one_way_tag,
                    depth == 0 and getattr(self.a, "spread_outer", False),
                )
                self.constrain(model, rs, soft, whole)
                # Local exact geometric separation happens before any leaf call.
                for _ in range(self.a.pack_attempts):
                    if time.monotonic() >= upper_end:
                        unknown_layout = True
                        break
                    s = cp.CpSolver()
                    s.parameters.num_workers = self.a.workers
                    s.parameters.max_time_in_seconds = max(
                        0.01,
                        min(
                            self.a.upper_seconds * effort, upper_end - time.monotonic()
                        ),
                    )
                    s.parameters.random_seed = self.a.seed + roundno
                    cp_start = time.monotonic()
                    st = s.solve(model.m)
                    self.event(
                        "上层CP",
                        节点=node,
                        覆盖=k,
                        框组=rs,
                        CP=s.status_name(st),
                        耗秒=seconds(cp_start),
                        暂割=sum(map(len, soft.values())) + len(whole),
                    )
                    if st == cp.INFEASIBLE:
                        if not soft and not whole:
                            hard_layouts.add(k)
                        else:
                            temp_layouts.add(k)
                        break
                    if st == cp.MODEL_INVALID:
                        raise ValueError(model.m.validate())
                    if st not in (cp.OPTIMAL, cp.FEASIBLE):
                        unknown_layout = True
                        break
                    candidate = model.decode(s)
                    result = self.check_candidate(
                        model, candidate, node, k, self.a.pack_seconds * effort
                    )
                    if result == YES:
                        children = candidate
                        break
                    if result != NO:
                        unknown_layout = True
                        break
                else:
                    unknown_layout = True
                if children is not None:
                    break
                if time.monotonic() >= upper_end:
                    unknown_layout = True
                    break
            if children is None:
                exhausted = layouts.done and len(temp_layouts | hard_layouts) == len(
                    layouts.items
                )
                self.event(
                    "上层停顿",
                    节点=node,
                    层=depth,
                    尝试覆盖=attempts,
                    已枚举覆盖=len(layouts.items),
                    覆盖枚举完成=layouts.done,
                    硬排空数=len(hard_layouts),
                    暂割=sum(map(len, soft.values())),
                    有未判覆盖=unknown_layout,
                )
                if time.monotonic() >= self.deadline:
                    return dict(状态=UNK, 依据="总墙钟时限", 范围="递归")
                if exhausted and (soft or whole):
                    self.event(
                        "撤回",
                        节点=node,
                        暂割=sum(map(len, soft.values())),
                        整分法=len(whole),
                        旧时限=limit,
                        新时限=2 * limit,
                    )
                    soft.clear()
                    whole.clear()
                    temp_layouts.clear()
                    limit *= 2
                    cursor = 0
                    continue
                if layouts.done and len(hard_layouts) == len(layouts.items):
                    return dict(
                        状态=NO,
                        依据="本节点所选覆盖域在硬约束及证明下排空",
                        范围="递归",
                        文件=str(dest.relative_to(self.work)),
                    )
                if depth == 0 and time.monotonic() < self.deadline:
                    continue
                return dict(状态=UNK, 依据="上层或纯机身限时", 范围="递归")
            if roundno % 2 == 0:
                cursor = k
            audit_plan(p, children, movable)
            roundno += 1
            rd = dest / str(roundno)
            rd.mkdir()
            output(rd / "分法.json", children)
            self.count["分法"] += 1
            self.event(
                "分法",
                节点=node,
                层=depth,
                轮=roundno,
                覆盖=k,
                上层秒=seconds(start),
                子题=[
                    {
                        "框": q["框"],
                        "规格": q["规格"],
                        "各边线数": dict(
                            Counter(r["边"] + r["向"] for r in q["过界带"])
                        ),
                    }
                    for q in children
                ],
                文件=str((rd / "分法.json").relative_to(self.work)),
            )
            rows = []
            sols = []
            cuts = []
            for i, q in enumerate(children):
                t = time.monotonic()
                child_id = self.node + 1
                if time.monotonic() >= self.deadline:
                    res = dict(状态=UNK, 依据="总时限，未调用", 范围="未调用")
                elif key(q) in self.completed:
                    res = dict(self.completed[key(q)])
                    if res["状态"] == YES:
                        res["解"] = read(self.work / res["文件"] / "拼接见证.json")
                    self.count["中间层缓存"] += 1
                    self.event("中间层缓存", 节点=node, 题号=key(q), 状态=res["状态"])
                else:
                    res = self.compute(q, depth + 1, limit)
                    if res["范围"] in ("递归", "拼接") and res["状态"] in (
                        YES,
                        NO,
                    ):
                        self.completed[key(q)] = {
                            k: v for k, v in res.items() if k != "解"
                        }
                sol = res.pop("解", None)
                sols.append(sol)
                area = area_account(q, sol["施工清单"] if sol else None)
                row = dict(
                    序=i,
                    子节点=child_id if self.node >= child_id else None,
                    框=q["框"],
                    **res,
                    耗秒=seconds(t),
                    面积=area,
                )
                rows.append(row)
                self.event("子块结果", 节点=node, 层=depth, 轮=roundno, **row)
                if res["状态"] in (NO, UNK) and res["范围"] != "未调用":
                    scope = res["范围"]
                    cq = res.get("割题") or normalized(
                        q, scope in ("定边", "三机身八边计数")
                    )
                    ck = key([scope, cq])
                    cut = dict(
                        题=cq,
                        范围=scope,
                        依据=res["依据"],
                        类别="证明" if res["状态"] == NO else "暂用",
                        证据文件=res.get("文件"),
                    )
                    cut["局部格位组合上界"] = variants(cq)
                    if scope == "三机身八边计数":
                        cut["推广"] = res["推广"]
                    # Recursive exhaustion depends on this parent's exact coordinates,
                    # the geometry catalogue, N and all operational restrictions.
                    book = self.proofs if res["状态"] == NO else soft
                    bucket = book.setdefault(tuple(q["框"]), {})
                    if ck not in bucket:
                        bucket[ck] = cut
                        cuts.append(dict(序=i, 题号=ck, **cut))
                        if res["状态"] == NO and scope in ("定边", "部分格", "定格"):
                            cl = geometry_class(q["框"])
                            self.translations.setdefault(cl, {})[ck] = cut
            if all(sols):
                try:
                    sol = join(
                        p,
                        children,
                        sols,
                        rd,
                        factory,
                        getattr(self.a, "opening", None) if depth == 0 else None,
                    )
                except Rejected as err:
                    self.event(
                        "拼接拒绝", 节点=node, 层=depth, 轮=roundno, 依据=err.args[0]
                    )
                    whole.append((rs, children, "见证被拒"))
                    cuts.append(dict(类别="暂用", 范围="整张分法", 依据=err.args[0]))
                except Exception as err:
                    self.event(
                        "拼接错误", 节点=node, 层=depth, 轮=roundno, 依据=repr(err)
                    )
                    self.record(node, depth, roundno, rd, rows, cuts, start)
                    return dict(状态=ERR, 范围="验收", 依据=repr(err))
                else:
                    output(rd / "拼接见证.json", sol)
                    self.record(node, depth, roundno, rd, rows, cuts, start)
                    return dict(
                        状态=YES,
                        解=sol,
                        范围="拼接",
                        依据="正式零步接缝核验通过",
                        文件=str(rd.relative_to(self.work)),
                    )
            self.record(node, depth, roundno, rd, rows, cuts, start)
            if any(r["状态"] == ERR for r in rows) and not cuts:
                return dict(状态=ERR, 依据="子块程序或验收错误，详见逐轮", 范围="验收")
        return dict(
            状态=UNK,
            依据="本层轮数或总时限",
            范围="递归",
            文件=str(dest.relative_to(self.work)),
        )

    def record(self, node, depth, r, rd, rows, cuts, start):
        row = dict(
            节点=node, 层=depth, 轮=r, 耗秒=seconds(start), 子块=rows, 新增回话=cuts
        )
        output(rd / "轮账.json", row)
        self.event("轮完", **row)
        print(
            f"节点 {node} 层 {depth} 轮 {r} {dict(Counter(x['状态'] for x in rows))} {seconds(start)}s",
            flush=True,
        )


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("case", help="题库名、下层 JSON 或 列题")
    ap.add_argument("work", type=Path, nargs="?")
    ap.add_argument(
        "--factory",
        action="store_true",
        help="整厂，根层重定墙口矿种、核心和空地，并验两成品",
    )
    ap.add_argument(
        "--policy",
        choices=["measured", "fixed"],
        help="默认按内容；显式给 threshold 自动选 fixed",
    )
    ap.add_argument("--threshold", type=int)
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument(
        "--seconds", type=float, help="fixed 为统一时限；measured 为每阶段可选上限"
    )
    ap.add_argument("--upper-seconds", type=float, default=4)
    ap.add_argument("--budget", type=float, default=600)
    ap.add_argument("--upper-budget", type=float, default=25)
    ap.add_argument("--rounds", type=int, default=10000)
    ap.add_argument("--inner-rounds", type=int, default=1)
    ap.add_argument("--pack-seconds", type=float, default=0.6)
    ap.add_argument("--pack-attempts", type=int, default=20)
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--covers", choices=["all", "catalog"], default="all")
    ap.add_argument("--cap", type=float, default=0, help="可选的子块台数上限系数")
    ap.add_argument("--slots", choices=["packed", "free"], default="packed")
    ap.add_argument(
        "--spread-outer",
        action="store_true",
        help="根的同边外口最小间距取边长除以条数向下取整",
    )
    ap.add_argument(
        "--first-bands", action="store_true", help="根首次先试与目标块数相同的水平条带"
    )
    ap.add_argument(
        "--one-way-tag",
        action="store_true",
        help="可选，同边同标签只许一个方向，条数封顶于源数",
    )
    ap.add_argument(
        "--sink", choices=["core", "boxes"], default="core", help="整厂内置题的成品收口"
    )
    ap.add_argument("--proof-seconds", type=float, default=1.5)
    ap.add_argument(
        "--fast-seconds",
        type=float,
        default=3,
        help="紧的普通块先用先摆后连补边快证；0 关闭",
    )
    ap.add_argument(
        "--search-hint", type=float, default=0, help="只取摆通见证提示 CP 的搜索秒数"
    )
    ap.add_argument("--opening", type=Path, help="原题按规格指定的投种 JSON")
    ap.add_argument("--certificate", type=Path, help="复用经核账的原框顶线分枝硬证目录")
    a = ap.parse_args()
    if a.spread_outer and a.slots != "free":
        ap.error("根外口间距使用 --slots free")
    if a.policy is None:
        a.policy = "fixed" if a.threshold is not None else "measured"
    if a.policy == "measured" and a.threshold is not None:
        ap.error("测量策略按内容选上限；指定固定 N 请用 --policy fixed")
    a.phase_cap = a.seconds if a.policy == "measured" else None
    if a.threshold is None:
        a.threshold = 10 if a.policy == "measured" else 8
    if a.seconds is None:
        a.seconds = 45 if a.policy == "measured" else 12
    catalog = dict(cases())
    if a.case == "列题":
        print(*catalog, sep="\n")
        return
    if (
        min(
            a.threshold,
            a.workers,
            a.seconds,
            a.upper_seconds,
            a.budget,
            a.upper_budget,
            a.rounds,
            a.inner_rounds,
            a.pack_seconds,
            a.pack_attempts,
        )
        <= 0
    ):
        ap.error("数量及时限必须为正数")
    p = catalog.get(a.case) or normalized(read(a.case))
    if a.sink == "boxes":
        if a.case != "丙70x70":
            ap.error("--sink boxes 适用于内置整厂题")
        from contracts import CATALOG

        p = dict(
            p,
            核心=dict(p["核心"], 收货=[]),
            成品箱=[
                dict(收货=[dict(货=item, 速=q, 数=n) for _, item, q, n in rows])
                for _, _, rows in CATALOG["成品收口"]["储存箱"]
            ],
        )
    if min(a.cap, a.proof_seconds, a.search_hint, a.fast_seconds) < 0:
        ap.error("上限系数和推广时限须为非负")
    from contracts import validate, initial_contradiction

    validate(p)
    work = external_work(
        a.work or ROOT / (Path(a.case).stem + "-" + str(time.time_ns()))
    )
    work.mkdir(parents=True, exist_ok=True)
    if any(work.iterdir()):
        ap.error("每批须用独立空目录")
    try:
        (work / "节点").mkdir()
    except FileExistsError:
        ap.error("已有另一批次启动于此目录")
    movable = a.factory or a.case == "丙70x70"
    full = (
        p["框"] == [0, 0, 70, 70] and p["规格"] == catalog["丙70x70"]["规格"]
    ) or movable
    engine = Loop(a, work)
    output(work / "输入.json", p)
    if a.certificate:
        checked = fastproof.verify_direct_certificate(a.certificate)
        output(
            work / "归档硬证.json",
            dict(原证书目录=str(a.certificate.resolve()), **checked),
        )
        cq = checked["原题"]
        fingerprint = key(cq)
        res = dict(
            状态=NO,
            范围="定边",
            依据="允许发送机口顶线的原框穷尽，全部机身集合均被排除",
            文件="归档硬证.json",
        )
        engine.imported[fingerprint] = res
        engine.proofs.setdefault(tuple(cq["框"]), {})[fingerprint] = dict(
            题=cq, 范围="定边", 类别="证明", 依据=res["依据"]
        )

    output(
        work / "源码校验.json",
        {
            (f.name if f.parent == Path(__file__).resolve().parent else str(f.relative_to(EXACT.parent))): hashlib.sha256(f.read_bytes()).hexdigest()
            for f in (
                *Path(__file__).resolve().parent.glob("*.py"),
                EXACT / "model.py", EXACT / "seal.py", EXACT.parent / "下层/src/certify.py",
            )
        },
    )
    output(
        work / "参数.json",
        {k: str(v) if isinstance(v, Path) else v for k, v in vars(a).items()},
    )
    a.opening = (
        read(a.opening)
        if a.opening
        else ({"砂叶整圈种植": ["砂叶种子", 40]} if a.case == "乙26x36" else None)
    )
    engine.event("开始", 题量=sum(p["规格"].values()), 整厂=full, 根设施可动=movable)
    contradiction = initial_contradiction(p, movable)
    r = (
        dict(状态=NO, 依据=contradiction, 范围="父题算术")
        if contradiction
        else engine.compute(p, 0, a.seconds, movable, full)
    )
    if r["状态"] == YES:
        if a.opening and r["范围"] != "拼接":
            r["解"] = join(p, [p], [r["解"]], work, False, a.opening)
        doc = r.pop("解")["施工清单"]
        output(work / "摆法.json", doc)
        if full and r["范围"] != "拼接":
            from accept_factory import check_factory

            checks = check_factory(work / "摆法.json", work)
            if not all(checks.values()):
                r.update(状态=UNK, 依据=checks, 范围="整厂运行")
    cpu = [
        resource.getrusage(k) for k in (resource.RUSAGE_SELF, resource.RUSAGE_CHILDREN)
    ]
    r.update(
        统计=engine.count,
        墙钟秒=seconds(engine.t0),
        进程树CPU秒=round(sum(v.ru_utime + v.ru_stime for v in cpu), 2),
    )
    output(work / "结果.json", r)
    engine.event("结束", **{k: v for k, v in r.items() if k != "墙钟秒"})
    print(json.dumps(r, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
