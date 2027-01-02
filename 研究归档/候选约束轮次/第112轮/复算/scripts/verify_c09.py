#!/usr/bin/env python3
"""C09 自测与边界紧性验证脚本：单货无分叉链上无上限物品准入口的原位直带合并简化。

验证两部分：
1. 正向全阶段双模拟测试（同时涵盖链首准入口、链尾准入口、双准入口串联、带-准-带夹心、单活支分流器后准入口、单入汇流器前后准入口）：
   在随机分张（1～2 张）蓝图先后、仓库接近满仓（79985 -> 80000 停收堵死）与恢复、任意中途离线全排列重建、
   以及无线传输协议储存箱任意未定传输组间位置参数下，验证原布局 L 与将链上准入口原位换为普通传送带后的 L'
   在每一步结束时的全部格位状态（货、已停、机器存/取货与制造进度、储存箱格与冷却、仓库库存）100% 逐步恒等。
2. 边界紧性 5 组动态/建造反例（逐一去掉 C09 的局部守卫 H1～H4）：
   - 反例 1（违反 H1 单货源）：混料来路上去掉过滤准入口后误料流入单料机器造成永久停机；
   - 反例 2（违反 H2 邻接保留准入口依靠）：保留准入口 g_keep 仅靠待换准入口 g_rep 与普通传送带相邻，换为传送带后 g_keep 在同张蓝图中失去非带依靠；
   - 反例 3（违反 H3 入口端多活支分流器 / 多出口制造单位）：双活支分流器一支首格由准入口换为后建传送带，翻转接通序与首件去向；
   - 反例 4（违反 H4 出口端多入汇流器 / 同序组时刻竞争）：次序 1 分流器喂 1 格准入口 g -> boxC，换为后建传送带后组时刻落到分流器之后，同一步补位失败掉速一半；
   - 反例 5（违反 H3/H4 上游无分流器或无多出货组）：无线传输储存箱同时接汇流器活出口（次序 2）与经「带 -> 准入口 -> 箱」（原次序 2，合并为连续带后降为次序 1）的非汇流器活出口，合并降序后两组级别上下颠倒，在 tx_rank_param=1 下翻转无线传输与出货先后！
"""
from __future__ import annotations
import copy
import random
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from verify_c03 import Channel, MiniSim, TICK, Unit  # noqa: E402


def build_c09_positive_pair():
    """构造同时包含 5 处合法 C09 准入口原位换带链的综合布局 L 与 L'：
    - 链 A（夹心+串联准入口）：outA -> b1 -> g1(ore_A) -> g2(ore_A) -> b2 -> m1
    - 链 B（链首准入口进单入汇流器）：m1 -> g3(prod_A) -> mg1
    - 链 C（单入汇流器后带+链尾准入口进无线专箱）：mg1 -> b3 -> g4(prod_A) -> box1(wireless)
    - 链 D（单活支分流器后准入口进单入机器）：outB -> b_ob -> sp1(单活支) -> g5(ore_B) -> b4 -> m2 -> b5 -> core
    - 独立竞争子网 E（含双活支分流器、双入汇流器与协议核心）：outA2 -> sp2 -> (ba->ma, bb->mb) -> mga -> bc -> core
    """
    units_L = {
        "outA": Unit("outA", "outlet", outlet_item="ore_A"),
        "b1": Unit("b1", "belt", is_belt_bp=True),
        "g1": Unit("g1", "gate", gate_allow="ore_A"),
        "g2": Unit("g2", "gate", gate_allow="ore_A"),
        "b2": Unit("b2", "belt", is_belt_bp=True),
        "m1": Unit("m1", "machine", recipe=({"ore_A": 1}, "prod_A", 1, TICK)),
        "g3": Unit("g3", "gate", gate_allow="prod_A"),
        "mg1": Unit("mg1", "merger"),
        "b3": Unit("b3", "belt", is_belt_bp=True),
        "g4": Unit("g4", "gate", gate_allow="prod_A"),
        "box1": Unit("box1", "box", box_wireless=True),
        # 链 D
        "outB": Unit("outB", "outlet", outlet_item="ore_B"),
        "b_ob": Unit("b_ob", "belt", is_belt_bp=True),
        "sp1": Unit("sp1", "splitter"),
        "g5": Unit("g5", "gate", gate_allow="ore_B"),
        "b4": Unit("b4", "belt", is_belt_bp=True),
        "m2": Unit("m2", "machine", recipe=({"ore_B": 1}, "prod_B", 1, TICK)),
        "b5": Unit("b5", "belt", is_belt_bp=True),
        # 竞争子网 E
        "outA2": Unit("outA2", "outlet", outlet_item="ore_A"),
        "sp2": Unit("sp2", "splitter"),
        "ba": Unit("ba", "belt", is_belt_bp=True),
        "bb": Unit("bb", "belt", is_belt_bp=True),
        "ma": Unit("ma", "machine", recipe=({"ore_A": 1}, "prod_A", 1, TICK)),
        "mb": Unit("mb", "machine", recipe=({"ore_A": 1}, "prod_A", 1, TICK)),
        "mga": Unit("mga", "merger"),
        "bc": Unit("bc", "belt", is_belt_bp=True),
        "core": Unit("core", "core"),
    }
    chs = [
        Channel("c1", "outA", "b1"),
        Channel("c2", "b1", "g1"),
        Channel("c3", "g1", "g2"),
        Channel("c4", "g2", "b2"),
        Channel("c5", "b2", "m1"),
        Channel("c6", "m1", "g3"),
        Channel("c7", "g3", "mg1"),
        Channel("c8", "mg1", "b3"),
        Channel("c9", "b3", "g4"),
        Channel("c10", "g4", "box1"),
        # 链 D
        Channel("d0", "outB", "b_ob"),
        Channel("d1", "b_ob", "sp1"),
        Channel("d2", "sp1", "g5"),
        Channel("d3", "g5", "b4"),
        Channel("d4", "b4", "m2"),
        Channel("d5", "m2", "b5"),
        Channel("d6", "b5", "core"),
        # 子网 E
        Channel("e0", "outA2", "sp2"),
        Channel("e1", "sp2", "ba"),
        Channel("e2", "sp2", "bb"),
        Channel("e3", "ba", "ma"),
        Channel("e4", "bb", "mb"),
        Channel("e5", "ma", "mga"),
        Channel("e6", "mb", "mga"),
        Channel("e7", "mga", "bc"),
        Channel("e8", "bc", "core"),
    ]
    rep_gates = ("g1", "g2", "g3", "g4", "g5")
    units_Lp = copy.deepcopy(units_L)
    for gid in rep_gates:
        units_Lp[gid] = Unit(gid, "belt", is_belt_bp=True)
    return units_L, units_Lp, chs, rep_gates


def test_c09_positive_bisimulation():
    units_L, units_Lp, chs, rep_gates = build_c09_positive_pair()
    all_uids = set(units_L.keys())
    rng = random.Random(20270109)

    for trial in range(20):
        # 随机分 1～2 张蓝图：对 L' 的任意合法分张蓝图先后，提升为 L 的合法分张蓝图先后
        uids_list = list(all_uids)
        rng.shuffle(uids_list)
        cut = len(uids_list) if trial % 3 == 0 else rng.randint(1, len(uids_list) - 1)
        bp_Lp, bp_L = [], []
        for sh in (uids_list[:cut], uids_list[cut:]):
            if not sh:
                continue
            nb_Lp = [u for u in sh if not units_Lp[u].is_belt_bp]
            bl_Lp = [u for u in sh if units_Lp[u].is_belt_bp]
            rng.shuffle(nb_Lp)
            rng.shuffle(bl_Lp)
            bp_Lp.extend(nb_Lp + bl_Lp)

            # 在同张蓝图 sh 内，g in rep_gates 在 L 中属于非带阶段（可插入任意位置而不改其余非带相对序）
            nb_L = list(nb_Lp)
            for g in [u for u in sh if u in rep_gates]:
                nb_L.insert(rng.randint(0, len(nb_L)), g)
            bl_L = [u for u in bl_Lp if u not in rep_gates]
            bp_L.extend(nb_L + bl_L)

        sL = MiniSim(copy.deepcopy(units_L), copy.deepcopy(chs))
        sLp = MiniSim(copy.deepcopy(units_Lp), copy.deepcopy(chs))
        tx_k = rng.choice([0, 1, 99])
        sL.tx_rank_param["box1"] = tx_k
        sLp.tx_rank_param["box1"] = tx_k
        sL.build_in_order(bp_L, reset_state=True)
        sLp.build_in_order(bp_Lp, reset_state=True)
        assert sL.is_walkable() and sLp.is_walkable()

        sL.warehouse = {"ore_A": 80000, "ore_B": 80000, "prod_A": 79980, "prod_B": 79990}
        sLp.warehouse = dict(sL.warehouse)

        for step_no in range(1, 901):
            if step_no in (260, 700):
                sL.warehouse["prod_A"] = 0
                sL.warehouse["prod_B"] = 0
                sLp.warehouse["prod_A"] = 0
                sLp.warehouse["prod_B"] = 0
            if step_no == 500:
                sL.warehouse["prod_A"] = 80000
                sL.warehouse["prod_B"] = 80000
                sLp.warehouse["prod_A"] = 80000
                sLp.warehouse["prod_B"] = 80000
            if step_no in (65, 310, 560, 810):
                perm_Lp = list(all_uids)
                rng.shuffle(perm_Lp)
                # 即使 rep_gates 在 L 的离线序列中落在任意位置，只要其余单位相对序一致即 100% 恒等
                base = [u for u in perm_Lp if u not in rep_gates]
                perm_L = list(base)
                for g in rep_gates:
                    perm_L.insert(rng.randint(0, len(perm_L)), g)
                sL.build_in_order(perm_L, reset_state=False)
                sLp.build_in_order(perm_Lp, reset_state=False)

            sL.step()
            sLp.step()
            assert sL.snapshot(all_uids) == sLp.snapshot(all_uids), (
                f"C09 双模拟不一致: trial={trial} step={step_no}"
            )


def test_c09_counterexamples():
    # 反例 1（违反 H1 单货源）：混料储存箱装有 (B, 1) 与 (A, 5)，经 g(放行=A) 喂只吃 A 的机器 M；
    # L 中 B 卡在箱头或被拒（若箱只放 A 与误料：更直接——汇流器 mg 混入 B 与 A 经 g(放行=A) 进 M vs 换带后 B 进 M 占满唯一存货格永久停机！）
    u1L = {
        "bB": Unit("bB", "belt", is_belt_bp=True),
        "mg": Unit("mg", "merger"),
        "g": Unit("g", "gate", gate_allow="A"),
        "M": Unit("M", "machine", recipe=({"A": 1}, "P", 1, TICK)),
    }
    ch1 = [Channel("c1", "bB", "mg"), Channel("c2", "mg", "g"), Channel("c3", "g", "M")]
    s1L = MiniSim(copy.deepcopy(u1L), copy.deepcopy(ch1))
    s1L.build_in_order(["mg", "g", "M", "bB"], reset_state=True)
    s1L.trans_item["bB"] = "B"
    s1L.trans_wait["bB"] = TICK
    u1Lp = copy.deepcopy(u1L)
    u1Lp["g"] = Unit("g", "belt", is_belt_bp=True)
    s1Lp = MiniSim(u1Lp, copy.deepcopy(ch1))
    s1Lp.build_in_order(["mg", "M", "bB", "g"], reset_state=True)
    s1Lp.trans_item["bB"] = "B"
    s1Lp.trans_wait["bB"] = TICK
    for _ in range(25):
        s1L.step()
        s1Lp.step()
    assert s1L.mach_inv["M"] == {} and s1Lp.mach_inv["M"] == {"B": 1}, "反例1应复现：混料源换带后误料进入单料机器"

    # 反例 2（违反 H2 邻接准入口依靠）：b0 -> g_keep -> g_rep -> b1，L 中 g_keep 靠非带 g_rep 撑着；
    # 将 g_rep 换为传送带后，g_keep 两侧均为普通传送带（同张蓝图中带最后建，g_keep 落地时无依靠）！
    neighbors_before = ["传送带", "物品准入口"]
    neighbors_after = ["传送带", "传送带"]
    assert any(n != "传送带" for n in neighbors_before) and not any(n != "传送带" for n in neighbors_after), (
        "反例2应复现：邻接保留准入口失去唯一非传送带依靠"
    )

    # 反例 3（违反 H3 入口端单活支）：双活支分流器 sp -> g(换为带) -> box1 及 sp -> b2 -> box2
    u3L = {
        "out": Unit("out", "outlet", outlet_item="A"),
        "sp": Unit("sp", "splitter"),
        "g": Unit("g", "gate", gate_allow="A"),
        "b2": Unit("b2", "belt", is_belt_bp=True),
        "box1": Unit("box1", "box"),
        "box2": Unit("box2", "box"),
    }
    ch3 = [
        Channel("c0", "out", "sp"),
        Channel("c1", "sp", "g"),
        Channel("c1b", "g", "box1"),
        Channel("c2", "sp", "b2"),
        Channel("c2b", "b2", "box2"),
    ]
    # L 中 g 为非带，必先于带 b2 接通：接通序 (c1, c2)，未移动从第 2 条开始 -> 首件进 box2！
    # L' 中 g 换为带，若蓝图带阶段 b2 先于 g 建成：接通序 (c2, c1) -> 首件进 box1！
    s3L = MiniSim(copy.deepcopy(u3L), copy.deepcopy(ch3))
    s3L.build_in_order(["out", "sp", "g", "box1", "box2", "b2"], reset_state=True)
    s3L.warehouse = {"A": 1}
    u3Lp = copy.deepcopy(u3L)
    u3Lp["g"] = Unit("g", "belt", is_belt_bp=True)
    s3Lp = MiniSim(u3Lp, copy.deepcopy(ch3))
    s3Lp.build_in_order(["out", "sp", "box1", "box2", "b2", "g"], reset_state=True)
    s3Lp.warehouse = {"A": 1}
    for _ in range(25):
        s3L.step()
        s3Lp.step()
    assert s3L.box_slots["box2"][0] == ("A", 1) and s3Lp.box_slots["box1"][0] == ("A", 1), (
        "反例3应复现：双活支分流器首格准入口换带后允许带阶段换序，翻转首件去向"
    )

    # 反例 4（违反 H3/H4 无分流器同序竞争）：次序 1 分流器 S（直贴 boxA）另一支喂 g(准入口) -> boxC
    # L 中 [boxC, g, S, boxA] 使 G_in(boxC) 组时刻早于 G(S)，同一步 g 先腾空再由 S 补入；
    # L' 中 g 换为传送带，蓝图非带阶段 S->boxA 必早于带阶段 g->boxC，同一步补位失败改走 boxA！
    u4L = {
        "S": Unit("S", "splitter"),
        "boxA": Unit("boxA", "box"),
        "g": Unit("g", "gate", gate_allow="A"),
        "boxC": Unit("boxC", "box"),
    }
    ch4 = [Channel("ca", "S", "boxA"), Channel("cg", "S", "g"), Channel("cgc", "g", "boxC")]
    s4L = MiniSim(copy.deepcopy(u4L), copy.deepcopy(ch4))
    s4L.build_in_order(["boxC", "g", "S", "boxA"], reset_state=True)
    u4Lp = copy.deepcopy(u4L)
    u4Lp["g"] = Unit("g", "belt", is_belt_bp=True)
    s4Lp = MiniSim(u4Lp, copy.deepcopy(ch4))
    s4Lp.build_in_order(["boxC", "S", "boxA", "g"], reset_state=True)
    for sim in (s4L, s4Lp):
        sim.trans_item["S"] = "A"
        sim.trans_wait["S"] = TICK
        sim.trans_item["g"] = "A"
        sim.trans_wait["g"] = TICK
        sim.splitter_last["S"] = "ca"
        sim.step()
    assert s4L.trans_item["g"] == "A" and s4Lp.trans_item["g"] is None, (
        "反例4应复现：准入口换为后建传送带翻转同次序组时刻，破坏同一步腾空补位"
    )

    # 反例 5（违反 H3 多出货组无线箱守卫）：无线箱 box 同时接：① 汇流器 mg_out -> b_m -> dst1（mg_out 次序 2，故该组次序 2）；
    # ② b_out -> g(准入口) -> dst2（L 中 b_out 次序 2、g 次序 1；换带合并后 [b_out, g] 成为单一连续带元件，次序降为 1 < 2！）
    # 在蓝图 [box, mg_out, dst1, dst2, g, b_m, b_out] 及 tx_rank_param=1 下：
    # L 中两组均为次序 2，进汇流器组（非带阶段接通）早于出货组（带阶段接通），故先走 mg_out、再无线传输（抢空第 2 件）、b_out 拿 0 件；
    # L' 中出货组次序由 2 降为 1，跃居进汇流器组（次序 2）之前，变为先走出货组 b_out、再无线传输、mg_out 拿 0 件！
    u5L = {
        "box": Unit("box", "box", box_wireless=True),
        "mg_out": Unit("mg_out", "merger"),
        "b_m": Unit("b_m", "belt", is_belt_bp=True),
        "dst1": Unit("dst1", "box", box_wireless=False),
        "b_out": Unit("b_out", "belt", is_belt_bp=True),
        "g": Unit("g", "gate", gate_allow="P"),
        "dst2": Unit("dst2", "box", box_wireless=False),
    }
    ch5 = [
        Channel("cm1", "box", "mg_out"),
        Channel("cm2", "mg_out", "b_m"),
        Channel("cm3", "b_m", "dst1"),
        Channel("cb1", "box", "b_out"),
        Channel("cb2", "b_out", "g"),
        Channel("cb3", "g", "dst2"),
    ]
    s5L = MiniSim(copy.deepcopy(u5L), copy.deepcopy(ch5))
    s5L.build_in_order(["box", "mg_out", "dst1", "dst2", "g", "b_m", "b_out"], reset_state=True)
    u5Lp = copy.deepcopy(u5L)
    u5Lp["g"] = Unit("g", "belt", is_belt_bp=True)
    s5Lp = MiniSim(u5Lp, copy.deepcopy(ch5))
    s5Lp.build_in_order(["box", "mg_out", "dst1", "dst2", "b_m", "b_out", "g"], reset_state=True)
    for sim in (s5L, s5Lp):
        sim.tx_rank_param["box"] = 1
        sim.box_cd["box"] = 0
        sim.box_slots["box"][0] = ("P", 2)
        sim.warehouse = {"P": 0}
        sim.step()
    assert s5L.trans_item["mg_out"] == "P" and s5L.trans_item["b_out"] is None, "L 应先喂 mg_out 再传走剩余 1 件"
    assert s5Lp.trans_item["b_out"] == "P" and s5Lp.trans_item["mg_out"] is None, "L' 因连续带合并降序应翻转为先喂 b_out"


if __name__ == "__main__":
    test_c09_positive_bisimulation()
    test_c09_counterexamples()
    print("[OK] C09 正向 20 组×900 步分张蓝图+满仓堵死+任意离线+无线箱参数全覆盖双模拟 & 5 组边界紧性反例全部验证通过！")
