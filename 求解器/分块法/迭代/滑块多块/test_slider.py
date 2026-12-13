"""第十四代滑块多块（FreeRectSplit + 天花板滑块 C + 零均分惩罚 + 顶层分法限时）专项单测。"""
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic
import unittest
from unittest.mock import patch

import adaptive
from adaptive import Context, Result, adaptive_node, pinned_outer
import common_u
from common_u import OK, RUN, SPECS, body_area, count, read, rect_cells, sections, solve
from library_soft import CutPool, Library
from macro_cache import MacroCache
import regions_u
from split_u import (
    FreeRectSplit,
    cap_schedule,
    classify_tiling,
    frontier_clauses,
    m_candidates,
    separate,
    through_cuts,
)
from witnesses import Witnesses


def grinders(n, w, h, x=12, y=12):
    return dict(
        版本=1,
        框=[x, y, w, h],
        规格={"碎源矿": n},
        过界带=[
            dict(边=s, 向=io, 货=t, 速=20)
            for s, io, t in (("上", "进", "源矿"), ("下", "出", "源石粉末"))
            for _ in range(n)
        ],
    )


def steel_sandleaf_22(w=30, h=18, x=0, y=18):
    """3 条炼钢线（18 台，吃左墙 6 个蓝铁矿口、向上出 3 条钢块）+ 1 圈砂叶循环（4 台）= 22 台天然不对称模块。"""
    return dict(
        版本=1,
        框=[x, y, w, h],
        规格={
            "炼蓝铁块": 6,
            "碎蓝铁块": 6,
            "研致密蓝铁": 3,
            "炼钢块": 3,
            "砂叶整圈种植": 2,
            "砂叶满载采种": 1,
            "砂叶满载粉碎": 1,
        },
        墙口=[dict(边="左", 起=0, 数=6, 矿="蓝铁矿")],
        过界带=[dict(边="上", 向="出", 货="钢块", 速=20) for _ in range(3)],
    )


class SliderMultiBlockTests(unittest.TestCase):
    def setUp(self):
        (RUN / "临时").mkdir(parents=True, exist_ok=True)
        self.temp = TemporaryDirectory(dir=RUN / "临时")
        self.addCleanup(self.temp.cleanup)
        self.d = Path(self.temp.name)
        (RUN / "门槛正例.json").exists() and (self.d.parent / "门槛正例.json")
        # Library expects folder.parent / "门槛正例.json"
        if not (self.d.parent / "门槛正例.json").exists():
            from shutil import copyfile

            copyfile(RUN / "门槛正例.json", self.d.parent / "门槛正例.json")
        self.lib = Library(self.d)
        self.ctx = Context(MacroCache(), Witnesses(self.d), self.d)
        regions_u.CACHE = self.ctx.witnesses
        self.addCleanup(self.lib.db.close)
        self.addCleanup(self.ctx.witnesses.db.close)

    def node(self, q, path=None, seconds=45):
        return adaptive_node(
            q,
            sections(q),
            [],
            self.lib,
            ctx=self.ctx,
            end=monotonic() + seconds,
            seed=317,
            dest=path or self.d / "根",
        )

    def test_pinwheel_5block_contract_and_zero_step_seal(self):
        """验证 FreeRectSplit(m=5) 构造严格无贯通直刀的 5 块风车形，且 5 块拼合并通过 endfield-sim --走 0。"""
        from audit_slider import check_map

        q = grinders(5, 21, 21, x=10, y=10)
        seg = sections(q)
        # 在 FreeRectSplit(m=5, cap=1) 中禁止任何子块宽度等于 21 或高度等于 21，且禁止任何两块拼成贯通刀：
        # 直接要求不存在贯通横线与贯通竖线（风车形充要几何：中心块四不贴边！）
        model = FreeRectSplit(q, seg, 5, 1)
        interior = []
        for i in range(5):
            t_top, t_right, t_bot, t_left = model.layout.touch_outer[i]
            inside = model.flag()
            model.m.add(t_top + t_right + t_bot + t_left == 0).only_enforce_if(inside)
            model.m.add(t_top + t_right + t_bot + t_left >= 1).only_enforce_if(~inside)
            interior.append(inside)
            model.m.add(model.width[i] >= 7)
            model.m.add(model.height[i] >= 7)
        model.m.add(sum(interior) == 1)

        solver, st = solve(model.m, monotonic() + 8.0, 317, 3)
        self.assertIn(st, OK)
        plan = model.plan(solver)

        boxes = [b["框"] for b in plan["blocks"]]
        self.assertEqual(len(boxes), 5)
        v_cuts, h_cuts = through_cuts(q["框"], boxes)
        self.assertEqual(v_cuts, [], "风车形不应存在任何贯通竖刀")
        self.assertEqual(h_cuts, [], "风车形不应存在任何贯通横刀")
        self.assertEqual(classify_tiling(q["框"], boxes), "风车")

        # 逐格验证 100% 无缝铺满且互不重叠
        parent_cells = rect_cells(q["框"])
        covered = set()
        area_sum = 0
        for box in boxes:
            cells = rect_cells(box)
            self.assertFalse(covered & cells, "子块之间存在重叠格")
            covered |= cells
            area_sum += box[2] * box[3]
        self.assertEqual(area_sum, q["框"][2] * q["框"][3])
        self.assertEqual(covered, parent_cells)

        # 将该 5 块风车形分法交给 adaptive_node 实解全部 5 个子块并完成对口零步封口验收！
        dest = RUN / "单测实物" / "五块风车合拢"
        if dest.exists():
            from shutil import rmtree

            rmtree(dest)
        orig_sep = adaptive.separate
        orig_direct = adaptive.direct

        def force_pinwheel(p, s, pool, local, active, choice, *args, **kw):
            if p == q and not local:
                p_copy = dict(plan, objective=solver.objective_value)
                return p_copy, dict(
                    m=5,
                    cap=1,
                    method="自由5块(C=1)",
                    local=0,
                    clean=True,
                    workers=3,
                    build=0.01,
                    preloaded=0,
                    pool=0,
                    rounds=[dict(status=st, budget=5.0, solve=0.1)],
                    installed=[],
                    status=st,
                    tiling="风车",
                    cross=plan["cross"],
                    seconds=0.1,
                )
            return orig_sep(p, s, pool, local, active, choice, *args, **kw)

        with patch("adaptive.direct", side_effect=lambda p, *a: Result("UNKNOWN") if p == q else orig_direct(p, *a)), \
             patch("adaptive.separate", side_effect=force_pinwheel):
            res = self.node(q, dest, seconds=60)
        self.assertEqual(res.status, "FEASIBLE")
        self.assertEqual(len(res.blocks), 5)
        self.assertEqual(classify_tiling(q["框"], [b["框"] for b in res.blocks]), "风车")
        sealed_files = sorted(dest.glob("刀*/对口/大区/封口.json"))
        self.assertEqual(len(sealed_files), 1)
        check_map(sealed_files[0])

    def test_slider_no_fake_cut_and_asymmetric_18_plus_4(self):
        """验证滑块 C 严格杜绝 N+0 / (N-1)+1 假切，且零均分惩罚可无损切出 18 + 4 低跨带不对称分法。"""
        for n in range(4, 45):
            caps = cap_schedule(n)
            self.assertTrue(caps)
            self.assertEqual(caps, sorted(caps, reverse=True))
            self.assertTrue(all(1 <= c <= n - 2 for c in caps), f"N={n} 出现越界滑块 {caps}")
        self.assertEqual(cap_schedule(2), [1])
        self.assertEqual(cap_schedule(3), [2, 1])

        q = steel_sandleaf_22(30, 18)
        self.assertEqual(count(q), 22)
        c0 = cap_schedule(22)[0]
        self.assertEqual(c0, 18)

        plan, rec = separate(
            q, sections(q), CutPool(), [], set(), (2, c0), 317, monotonic() + 3.0, 3
        )
        self.assertIsNotNone(plan)
        self.assertIn(rec["status"], OK)
        counts = sorted(count(b) for b in plan["blocks"])
        self.assertEqual(counts, [4, 18], f"未切出 18+4 天然分界，实得 {counts}")
        self.assertEqual(plan["cross"], 3)

        # 对照：若像第 13 代那样对机身差加权重 18 的均分惩罚，18+4 会被人为拆坏成接近均分且跨带暴涨
        penalized = FreeRectSplit(q, sections(q), 2, c0)
        diff = penalized.var(0, body_area(q))
        penalized.m.add_abs_equality(diff, penalized.body[0] - penalized.body[1])
        penalized.m.minimize(
            500 * penalized.cross
            + 120 * sum(penalized.overloads)
            + 350 * penalized.peak
            + 100 * sum(penalized.deficits)
            + 18 * diff
        )
        ps, pst = solve(penalized.m, monotonic() + 3.0, 317, 3)
        self.assertIn(pst, OK)
        p_plan = penalized.plan(ps)
        p_counts = sorted(count(b) for b in p_plan["blocks"])
        self.assertNotEqual(p_counts, [4, 18])
        self.assertGreater(p_plan["cross"], plan["cross"])

    def test_large_direct_leaf_stop(self):
        """验证 > 6 台（8 台）直解成功时当场停机，绝不误入切块。"""
        from audit_slider import check_map

        q = grinders(8, 31, 7)
        dest = RUN / "单测实物" / "八台直解"
        if dest.exists():
            from shutil import rmtree

            rmtree(dest)
        with patch("adaptive.separate", side_effect=AssertionError("直解成功不应下切")):
            r = self.node(q, dest)
        self.assertEqual(r.status, "FEASIBLE")
        self.assertEqual(len(r.blocks), 1)
        check_map(dest / "叶/sealed.json")

    def test_no_pole_room(self):
        q = grinders(2, 6, 4)
        with patch("adaptive.separate", side_effect=AssertionError("不应二切一")):
            r = self.node(q)
        self.assertEqual(r.status, "NO_POLE_ROOM")
        asks = read(self.d / "根/结点.json")["asked"]
        self.assertIn(("self", "INFEASIBLE"), [(e["mode"], e.get("status")) for e in asks])
        self.assertTrue(any(e["mode"] == "outside" and e["status"] in OK for e in asks))
        self.assertEqual(self.lib.entries(), [])

    def test_child_guard_zero_repeat_and_facilities(self):
        """验证 kind='child' 在 FreeRectSplit 的所有子块槽位、横竖与对角转置上零重复撞框，且区分设施。"""
        failed = grinders(2, 7, 14)
        for w, h, box0 in ((16, 14, (0, 0, 7, 14)), (16, 14, (0, 0, 9, 14)), (14, 16, (0, 0, 14, 7))):
            for facility in (None, "核心", "空地"):
                q = grinders(4, w, h)
                if w < h:
                    for p in q["过界带"]:
                        p["边"] = "左" if p["向"] == "进" else "右"
                record = dict(failed)
                if facility:
                    record[facility] = (
                        [12, 12] if facility == "空地" else {"位置": [12, 12]}
                    )
                m = FreeRectSplit(q, sections(q), 2, 2, local=[dict(kind="child", q=record)])
                for expr, val in zip(m.g.bounds[0], box0):
                    m.m.add(expr == val)
                m.m.add(m.counts[0]["碎源矿"] == 2)
                m.m.add(m.cross == 0)
                st = solve(m.m, monotonic() + 2.0, 317, 1)[1]
                self.assertIn(st, OK if facility else {"INFEASIBLE"})

    def test_top_level_time_slice_and_slider_dial_down(self):
        """验证 depth==0 单次候选分法有独立子时限，不会独吞整区预算，且连续超时后自动下调滑块 C。"""
        q = grinders(16, 28, 22)
        orig_direct = adaptive.direct

        def slow_child_direct(p, seg, donors, end, seed, dest, ctx, rec):
            if p == q:
                return Result("UNKNOWN")
            # 模拟重子块耗尽分配给它的子时限并返回 UNKNOWN
            spent = max(0.0, end - monotonic())
            self.assertLessEqual(
                spent, 17.5, f"单次尝试子时限过大 ({spent:.2f}s)，存在独吞整区风险"
            )
            return Result("UNKNOWN")

        # 给定 42 秒总预算，由于每次尝试在模拟中立即返回 UNKNOWN，验证至少探索 >= 4 次且滑块从高档一路下调
        budget = 42.0
        now_box = [1000.0]

        def fake_monotonic():
            return now_box[0]

        def fake_direct(p, seg, donors, end, seed, dest, ctx, rec):
            if p == q:
                return Result("UNKNOWN")
            # 确认父层传给子块的截止时刻远小于整区终点 start + 42.0
            self.assertLess(end, 1000.0 + budget - 10.0)
            now_box[0] = min(end, now_box[0] + 6.0)
            return Result("UNKNOWN")

        with patch("adaptive.monotonic", side_effect=fake_monotonic), \
             patch("adaptive.direct", side_effect=fake_direct):
            res = adaptive_node(
                q,
                sections(q),
                [],
                self.lib,
                ctx=self.ctx,
                end=1000.0 + budget,
                seed=317,
                dest=self.d / "防独吞",
            )
        self.assertEqual(res.status, "UNKNOWN")
        journal = read(self.d / "防独吞/结点.json")
        trials = journal["trials"]
        self.assertGreaterEqual(len(trials), 4)
        caps_seen = [t["cap"] for t in trials]
        self.assertGreater(caps_seen[0], caps_seen[-1], f"滑块未随超时自动下调: {caps_seen}")
        self.assertTrue(any("slider_shift" in t for t in trials))

    def test_recut_and_translate(self):
        """验证子块严格无解出永久宽割后，留在当前滑块档重切拼通，且已合拢多块子树支持平移缓存命中。"""
        q = grinders(4, 28, 8)
        for r in q["过界带"]:
            r["边"] = "上"
        orig_sep = adaptive.separate
        orig_direct = adaptive.direct

        def choose(p, seg, pool, local, active, choice, *args, **kw):
            if p == q and not pool.rules and not local:
                def narrow(*a, **k):
                    model = FreeRectSplit(p, seg, 2, 3)
                    for expr, val in zip(model.g.bounds[0], (0, 0, 3, 8)):
                        model.m.add(expr == val)
                    model.m.add(model.counts[0]["碎源矿"] == 1)
                    model.m.add(model.cross == 0)
                    return model

                with patch("split_u.FreeRectSplit", side_effect=narrow):
                    return orig_sep(p, seg, pool, local, active, (2, 3), *args, **kw)
            return orig_sep(p, seg, pool, local, active, choice, *args, **kw)

        with patch("adaptive.separate", side_effect=choose), \
             patch("adaptive.direct", side_effect=lambda p, *a: Result("UNKNOWN") if p == q else orig_direct(p, *a)):
            res = self.node(q)
        events = read(self.d / "根/结点.json")["trials"]
        self.assertEqual(events[0]["children"][0]["status"], "INFEASIBLE")
        self.assertTrue(events[0]["children"][0]["rule"])
        self.assertEqual(res.status, "FEASIBLE")
        # 严格无解后应留在原滑块档位重排，不应误下调滑块
        self.assertEqual(events[0]["cap"], events[-1]["cap"])

        shifted = dict(q, 框=[14, 14, 28, 8])
        with patch("adaptive.direct", side_effect=AssertionError("平移缓存未命中")):
            moved = self.node(shifted, self.d / "平移根")
        self.assertEqual(moved.status, "FEASIBLE")
        self.assertEqual(read(self.d / "平移根/结点.json")["reason"], "子树缓存平移")

    def test_pinned_outer_free_rect(self):
        """验证已定邻区的真实格位经 pinned_outer 传入 FreeRectSplit 后精确分摊到各自由子块。"""
        q = grinders(4, 19, 7)
        q["规格"] = {"炼蓝铁块": 4}
        for r in q["过界带"]:
            r["货"] = "蓝铁矿" if r["向"] == "进" else "蓝铁块"
        a = self.node(q)
        self.assertEqual(a.status, "FEASIBLE")

        b = grinders(4, 19, 7, 12, 19)
        b["规格"] = {"碎蓝铁块": 4}
        spec = SPECS["碎蓝铁块"]
        for r in b["过界带"]:
            r["货"] = spec["进货" if r["向"] == "进" else "出货"][0][0]
        seg = sections(b)
        for r in seg:
            if r["side"] == "上":
                r["peer"] = 0
        pinned = pinned_outer(b, seg, {0: a.seen})
        actual = sorted(p["格"] for p in a.seen["实际格位"] if p["边"] == "下")
        self.assertEqual(next(r["slots"] for r in pinned if r["side"] == "上"), actual)

        m = FreeRectSplit(b, pinned, 2, 3)
        for expr, val in zip(m.g.bounds[0], (0, 0, 9, 7)):
            m.m.add(expr == val)
        s, st = solve(m.m, monotonic() + 3.0)
        self.assertIn(st, OK)
        plan = m.plan(s)
        observed = [
            sum(r["n"] for r in rows if r["side"] == "上") for rows in plan["segments"]
        ]
        self.assertEqual(observed, [sum(t < 9 for t in actual), sum(t >= 9 for t in actual)])

    def test_seam_avoidance_net_flow(self):
        """验证 kind='seam' 在 FreeRectSplit 中排除相同几何及净流量的分法。"""
        q = grinders(4, 19, 7)
        seg = sections(q)
        base = FreeRectSplit(q, seg, 2, 2)
        solver, st = solve(base.m, monotonic() + 3.0, 317, 1)
        self.assertIn(st, OK)
        first = base.plan(solver)
        avoid = dict(
            kind="seam",
            m=2,
            boxes=first["local_boxes"],
            raw=first["raw"],
        )
        for local in ([], [avoid]):
            m = FreeRectSplit(q, seg, 2, 2, local=local)
            for i in range(2):
                for expr, val in zip(m.g.bounds[i], first["local_boxes"][i]):
                    m.m.add(expr == val)
                for expr, val in zip(m.leaf_decisions(i), first["raw"][i]):
                    m.m.add(expr == val)
            s, st = solve(m.m, monotonic() + 3.0, 317, 1)
            if local:
                self.assertEqual(st, "INFEASIBLE")
            else:
                self.assertIn(st, OK)

    def test_limit_district_proof_and_atomic_preservation(self):
        """验证满刀新增叶割触发 FreeRectSplit 单核无解复证，且单块直解不受 region_wide 误拦。"""
        from district import fast_district_disproof, orientations, proof_contract
        from upper_u import Upper, install_macro_guards

        # 1) 单块有解的 1 台叶即使存在 region_wide 守卫也优先由 direct() 解出
        q1 = grinders(1, 7, 7)
        # 2) 2 台 6x4 左口题：满刀出 L2 叶割并触发单核 FreeRectSplit 域复证
        q2 = grinders(2, 6, 4)
        for p in q2["过界带"]:
            p["边"] = "左"
        orig_direct, orig_quick = adaptive.direct, adaptive.quick
        with patch("adaptive.direct", side_effect=lambda p, *a: Result("UNKNOWN") if p == q2 else orig_direct(p, *a)), \
             patch("adaptive.quick", side_effect=lambda p, *a, **kw: ("UNKNOWN", None) if p == q2 else orig_quick(p, *a, **kw)):
            res = adaptive_node(
                q2,
                sections(q2),
                [],
                self.lib,
                ctx=self.ctx,
                end=monotonic() + 10.0,
                seed=317,
                dest=self.d / "限刀",
                max_splits=1,
            )
            self.assertEqual(res.status, "INFEASIBLE")
            self.assertEqual(read(self.d / "限刀/结点.json")["reason"], "满刀新增叶割复证")
            self.assertEqual(read(self.d / "限刀/结点.json")["leaf_growth"], [0, 1])
            with patch("adaptive.separate", side_effect=AssertionError("命中守卫后仍试刀")):
                self.assertEqual(self.node(q2).status, "INFEASIBLE")

        cut, = self.ctx.region_rules
        self.assertEqual(cut["kind"], "region_wide")
        self.assertEqual(len(cut["evidence"]), 2)
        for variant in cut["evidence"]:
            self.assertEqual(set(variant), {"自由2块"})
            self.assertTrue(
                all(
                    t["status"] == "INFEASIBLE"
                    and t["workers"] == 1
                    and t["clean"]
                    and t["local"] == 0
                    for t in variant.values()
                )
            )

        # 父层 FreeRectSplit 惰性安装该 region_wide 守卫后应严格排空该子块
        parent = grinders(4, 6, 8)
        for p in parent["过界带"]:
            p["边"] = "左"

        def pin_parent(*a, **kw):
            m = FreeRectSplit(*a, **kw)
            for expr, val in zip(m.g.bounds[0], (0, 0, 6, 4)):
                m.m.add(expr == val)
            m.m.add(m.counts[0]["碎源矿"] == 2)
            m.m.add(m.cross == 0)
            return m

        for cuts in ([], [cut]):
            with patch("split_u.FreeRectSplit", side_effect=pin_parent):
                plan, t = separate(
                    parent,
                    sections(parent),
                    CutPool(),
                    [],
                    set(),
                    (2, 2),
                    317,
                    monotonic() + 3.0,
                    1,
                    region_rules=cuts,
                )
            expected = {"INFEASIBLE"} if cuts else OK
            self.assertIn(t["status"], expected)
            self.assertEqual(bool(plan), not cuts)
            if cuts:
                self.assertTrue(t["rounds"][0]["region_hits"])

        # 单块直解优先，不受多块域守卫影响
        self.assertEqual(self.node(q1, self.d / "单块保真").status, "FEASIBLE")

        proof = read(self.d / "限刀/刀00/子0/证明.json")
        src = dict(cut["source"], path="限刀")
        common_u.output(
            RUN / "单测实物/满刀回放.json",
            dict(
                cut=dict(cut, source=src),
                leaf=proof,
                root=read(self.d / "限刀/结点.json"),
                parent=parent,
            ),
        )

    def test_monotone_preconditions(self):
        for amount in (1, 2):
            small = set(frontier_clauses((4, 1, 1), amount))
            self.assertTrue(small)
            self.assertTrue(small <= set(frontier_clauses((20, 8, 8), amount)))

    def test_fast_district_disproof_feasible_counterexample(self):
        """验证满刀复证遇到仍存在可行多块切法的节点时安全返回 None（proof_mode 有解回归测试）。"""
        from district import fast_district_disproof

        q = grinders(4, 18, 10)
        cut = fast_district_disproof(q, sections(q), self.lib.pool, monotonic() + 3.0)
        self.assertIsNone(cut)


if __name__ == "__main__":
    unittest.main()
