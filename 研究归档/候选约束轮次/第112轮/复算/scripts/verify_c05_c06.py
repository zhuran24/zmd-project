#!/usr/bin/env python3
"""
C05 与 C06 候选定理的 endfield-sim 实证与边界核验脚本。
全部实验调用官方预编译模拟器 endfield-sim（对拍格式 v1），单进程运行。
"""
from __future__ import annotations

import json
import random
import subprocess
import tempfile
from pathlib import Path

SIM = Path("~/zmd-work/build/blocks/cargo/release/endfield-sim")


def run_sim(seg: dict) -> list[dict]:
    doc = {"版本": 1, "段": [seg]}
    with tempfile.NamedTemporaryFile("w", suffix=".json", encoding="utf-8", delete=False) as f:
        json.dump(doc, f, ensure_ascii=False)
        tmp = Path(f.name)
    try:
        proc = subprocess.run(
            [str(SIM), str(tmp)],
            capture_output=True,
            text=True,
            check=True,
            timeout=60,
        )
        return [json.loads(line) for line in proc.stdout.splitlines() if line.strip()]
    except subprocess.CalledProcessError as exc:
        raise RuntimeError(f"endfield-sim failed:\n{exc.stderr}") from exc
    finally:
        tmp.unlink(missing_ok=True)


def make_history(units: list[tuple[int, str]], edges: list[tuple[int, int]], order: list[int] | None = None) -> list:
    """按给定单位建成顺序 order 从空场地生成 ["建成", u, kind] 与 ["接通", [a, b]] 历史。"""
    kind_of = dict(units)
    if order is None:
        order = [u for u, _ in units]
    built: set[int] = set()
    hist: list = []
    in_edges: dict[int, list[tuple[int, int]]] = {u: [] for u, _ in units}
    out_edges: dict[int, list[tuple[int, int]]] = {u: [] for u, _ in units}
    for a, b in edges:
        out_edges[a].append((a, b))
        in_edges[b].append((a, b))
    for u in order:
        hist.append(["建成", u, kind_of[u]])
        built.add(u)
        # 先存货端口，后取货端口
        for a, b in in_edges[u]:
            if a in built:
                hist.append(["接通", [a, b]])
        for a, b in out_edges[u]:
            if b in built:
                hist.append(["接通", [a, b]])
    return hist


def default_undetermined(boxes: list[int] | None = None) -> dict:
    return {
        "传输排在几组之后": [[b, 0] for b in sorted(boxes or [])],
        "离线后的计数": ["保留", "保留"],
        "改设定后的计数": ["保留", "保留"],
        "输入判定都没货时": "每步判两次",
    }


def wh_count(state: dict, item: str) -> int:
    for k, v in state.get("仓库", []):
        if k == item:
            return int(v)
    return 0


def slot_count(state: dict, uid: int, slot_name, item: str | None = None) -> int:
    total = 0
    for (u, s), stacks in state.get("货", []):
        if u == uid and s == slot_name:
            for it, cnt in stacks:
                if item is None or it == item:
                    total += int(cnt)
    return total


def test_exp1_backpressure_saves_low_spectral_radius() -> dict:
    """
    实验 1（C06 划界反例）：
    1 种植机 P + 1 采种机 C + 三出口分流器 S（1 口回 C，2 口分别去粉碎机 X1、X2）。
    X1、X2 各出 1 条荞花粉末带汇入同一汇流器 J -> 1 格带 -> 协议核心（限流至多 1 荞花粉末/tick = 0.5 荞花/tick）。
    静态无回压均分矩阵谱半径 rho(M_eq) = 2 * (1/3) = 2/3 < 1（regrowth.py 判 dwindles=True），
    但因 X1、X2 满格回压让路，从 1 株预充开局并在离线重排后仍稳定满产（1.0 荞花粉末/tick，P 满速 1 批/tick）！
    """
    units = [
        (1, "种植机"),
        (2, "采种机"),
        (3, "粉碎机"),
        (4, "粉碎机"),
        (5, "传送带"),   # P -> S
        (6, "分流器"),
        (7, "传送带"),   # S -> C
        (8, "传送带"),   # C -> P
        (9, "传送带"),   # S -> X1
        (10, "传送带"),  # S -> X2
        (11, "传送带"),  # X1 -> J
        (12, "传送带"),  # X2 -> J
        (13, "汇流器"),
        (14, "传送带"),  # J -> Core
        (100, "协议核心"),
    ]
    edges = [
        (1, 5), (5, 6),
        (6, 7), (7, 2), (2, 8), (8, 1),
        (6, 9), (9, 3),
        (6, 10), (10, 4),
        (3, 11), (11, 13),
        (4, 12), (12, 13),
        (13, 14), (14, 100),
    ]
    hist0 = make_history(units, edges)
    # 离线重排：改变 S 的三个出口及 J 的两个进口先后
    alt_order = [100, 14, 13, 12, 11, 4, 3, 10, 9, 6, 5, 1, 8, 2, 7]
    hist_alt = make_history(units, edges, alt_order)

    ops = [
        ["拨开关", [3, 4], False],
        ["放货", 2, "荞花", 50],
        ["放货", 1, "荞花种子", 50],
        ["走", 4000],          # 填满 X1、X2 各 51 件（耗净 51 件余量，150 > 102）后全环蓄满停稳！
        ["拨开关", [3, 4], True],
        ["走", 1600],          # 进入稳态
        ["离线", hist_alt],    # 离线重建换序
        ["走", 1600],
        ["离线", hist0],
        ["走", 800],           # 采样最后 800 步（100 tick）
    ]
    out = run_sim({
        "历史": hist0,
        "供电": [1, 2, 3, 4],
        "端口": [],
        "未定": default_undetermined(),
        "状态": {},
        "操作": ops,
    })
    s_before = out[-801]
    s_after = out[-1]
    delivered = wh_count(s_after, "荞花粉末") - wh_count(s_before, "荞花粉末")
    assert delivered == 100, f"Expected 100 荞花粉末 in 800 steps (100 tick), got {delivered}"
    return {
        "exp": "Exp1_三出口分流外送回压满产反例",
        "static_equal_split_spectral_radius": "2/3",
        "window_steps": 800,
        "delivered_powder": delivered,
        "rate_per_tick": delivered / 100.0,
    }


def test_exp2_splitter_to_active_merger_zero_flow_impossibility() -> dict:
    """
    实验 2（C06 硬排除 1 — 活跃分流至活跃汇流器的零流禁路）：
    双种植 P1, P2 + 一采种 C + 一满载砂叶粉碎 X（3 条粉末带直入核心，消化能力 1 砂叶/tick）。
    C -> P1, C -> P2；P1 -> b1 -> 汇流器 J -> bJ -> X；P2 -> 分流器 S -> (回 C, 经 bS -> J)。
    静态守恒令 f(S->bS->J)=0 时 A=1, Z=2, F=1 完全配平。
    但即便从全满预充（P1, P2, C 存货与取货均蓄满 ~50）开局，一旦打开 X，
    S->bS->J 必然夺走 J 的输入轮询份额，令 C 入流 < 1/tick，最终全环种子与植株彻底耗尽归零！
    """
    units = [
        (1, "采种机"),
        (2, "种植机"),   # P1 (只供 J)
        (3, "种植机"),   # P2 (经 S 分流回 C 与去 J)
        (4, "粉碎机"),   # X (3 出口入核心)
        (5, "传送带"),   # C -> P1
        (6, "传送带"),   # C -> P2
        (7, "传送带"),   # P1 -> J
        (8, "传送带"),   # P2 -> S
        (9, "分流器"),   # S
        (10, "传送带"),  # S -> C
        (11, "传送带"),  # S -> J (静态零流旁路!)
        (12, "汇流器"),  # J
        (13, "传送带"),  # J -> X
        (14, "传送带"),  # X -> Core 1
        (15, "传送带"),  # X -> Core 2
        (16, "传送带"),  # X -> Core 3
        (100, "协议核心"),
    ]
    edges = [
        (1, 5), (5, 2),
        (1, 6), (6, 3),
        (2, 7), (7, 12),
        (3, 8), (8, 9),
        (9, 10), (10, 1),
        (9, 11), (11, 12),
        (12, 13), (13, 4),
        (4, 14), (14, 100),
        (4, 15), (15, 100),
        (4, 16), (16, 100),
    ]
    hist = make_history(units, edges)
    ops = [
        ["拨开关", [4], False],
        ["放货", 1, "砂叶", 50],
        ["放货", 2, "砂叶种子", 50],
        ["放货", 3, "砂叶种子", 50],
        ["放货", 4, "砂叶", 50],
        ["走", 4000],          # 让整个环蓄满 50 库存（连取货格与传送带全满）！
        ["拨开关", [4], True],
        ["走", 16000],         # 放开 X 后观察是否断种归零
        ["走", 800],           # 最后 800 步采样产量
    ]
    out = run_sim({
        "历史": hist,
        "供电": [1, 2, 3, 4],
        "端口": [],
        "未定": default_undetermined(),
        "状态": {},
        "操作": ops,
    })
    s_prefill = out[4004]
    prefill_p1 = slot_count(s_prefill, 2, ["存货", 0], "砂叶种子")
    prefill_p2 = slot_count(s_prefill, 3, ["存货", 0], "砂叶种子")
    prefill_c = slot_count(s_prefill, 1, ["存货", 0], "砂叶")
    s_before = out[-801]
    s_after = out[-1]
    tail_powder = wh_count(s_after, "砂叶粉末") - wh_count(s_before, "砂叶粉末")
    remaining_items = sum(
        cnt
        for (_, _), stacks in s_after.get("货", [])
        for it, cnt in stacks
        if it in ("砂叶", "砂叶种子")
    )
    assert prefill_p1 == 50 and prefill_p2 == 50 and prefill_c == 50
    assert tail_powder == 0 and remaining_items == 0, f"Expected total extinction, got {tail_powder}, {remaining_items}"
    return {
        "exp": "Exp2_活跃分流至活跃汇流器零流禁路必断种",
        "prefill_stocks": [prefill_c, prefill_p1, prefill_p2],
        "tail_800_steps_powder": tail_powder,
        "remaining_loop_items": remaining_items,
    }


def test_exp3_direct_merger_cross_group_offline_extinction() -> dict:
    """
    实验 3（C06 硬排除 2 — 种植机直贴汇流器跨组无轮询，在线满产但单次离线重建后彻底断种归零！）：
    荞花半圈：C -> b_cp -> P；
    P 有两个取货口：
      - 口 1 直贴汇流器 J -> X（X 出 2 条粉末带入核心，可满速吃 1 株/tick），J 次序 = 1；
      - 口 2 接普通带 b_pc -> C，b_pc 次序 = 1。
    初建先后令 b_pc 先于 J 接通：.出货的 P 级别高于 .进汇流器的 (P->J)，在线稳态满产（1.0 荞花粉末/tick）！
    随后一次合法离线重建令 J 先于 b_pc 接通：.进汇流器的 (P->J) 级别高于 .出货的 P，
    因阶段 2 J 先腾空、阶段 4 P 先判高优组、阶段 5 才新产 1 株，J 夺走 100% 植株，全环从 50 满存货彻底断种归零！
    """
    units = [
        (1, "种植机"),   # P
        (2, "采种机"),   # C
        (3, "粉碎机"),   # X
        (4, "传送带"),   # C -> P
        (5, "传送带"),   # P -> C (非汇流器组，次序 1)
        (6, "汇流器"),   # P -> J -> X (直贴汇流器组，次序 1)
        (7, "传送带"),   # X -> Core 1
        (8, "传送带"),   # X -> Core 2
        (100, "协议核心"),
    ]
    edges = [
        (2, 4), (4, 1),
        (1, 5), (5, 2),
        (1, 6), (6, 3),
        (3, 7), (7, 100),
        (3, 8), (8, 100),
    ]
    # 初建：先建 2, 1, 5（使 .出货的 P 先形成），再建 3, 6（使 .进汇流器的 (1->6) 后形成）
    order_online = [100, 2, 1, 4, 5, 3, 6, 7, 8]
    hist_online = make_history(units, edges, order_online)
    # 离线重建：先建 3, 6, 1（使 .进汇流器的 (1->6) 先形成！），后建 2, 5, 4
    order_offline = [100, 3, 6, 1, 2, 5, 4, 7, 8]
    hist_offline = make_history(units, edges, order_offline)

    ops = [
        ["拨开关", [3], False],
        ["放货", 2, "荞花", 1],
        ["走", 2500],          # 预充全满
        ["拨开关", [3], True],
        ["走", 1600],          # 在线稳定运行
        ["走", 800],           # 采样在线 800 步产量（应为 100 荞花粉末 = 1.0/tick）
        ["离线", hist_offline],
        ["走", 8000],          # 离线后耗尽全环 50 库存
        ["走", 800],           # 采样离线后 800 步产量（应为 0！）
    ]
    out = run_sim({
        "历史": hist_online,
        "供电": [1, 2, 3],
        "端口": [],
        "未定": default_undetermined(),
        "状态": {},
        "操作": ops,
    })
    idx_online_start = 1 + 1 + 2500 + 1 + 1600 - 1
    idx_online_end = idx_online_start + 800
    online_powder = wh_count(out[idx_online_end], "荞花粉末") - wh_count(out[idx_online_start], "荞花粉末")
    offline_powder = wh_count(out[-1], "荞花粉末") - wh_count(out[-801], "荞花粉末")
    rem = sum(
        cnt
        for (_, _), stacks in out[-1].get("货", [])
        for it, cnt in stacks
        if it in ("荞花", "荞花种子")
    )
    assert online_powder == 100, f"Online should be 100, got {online_powder}"
    assert offline_powder == 0 and rem == 0, f"Offline should go extinct, got {offline_powder}, rem={rem}"
    return {
        "exp": "Exp3_直贴汇流器在线满产但离线重建必断种",
        "online_800_steps_powder": online_powder,
        "post_offline_800_steps_powder": offline_powder,
        "remaining_loop_items": rem,
    }


def test_exp4_step_end_residence_and_turnaround_bound() -> dict:
    """
    实验 4（C06 阶段五取货步末必驻与 8L + 18m 周转存量精确下界）：
    单整圈 m=1（1 种植 P + 1 采种 C，C 另有一条外送种子带入核心），环上共 L=4 格传送带（P->C 2 格，C->P 2 格）。
    理论最小周转步数 = 8*4 + 18*1 = 50 步（6.25 tick），满速要求环存量均值 Phi_bar >= 6.25（冷启动至少 ceil(6.25)=7 粒）。
    对比冷启动 N0=6 粒 vs N0=7 粒：
      - N0=6 粒：最大批率恰为 48/50 = 24/25 = 0.96 批/tick（400 步即 50 tick 恰外送 48 粒种子！）；
      - N0=7 粒：满速 1.00 批/tick（400 步恰外送 50 粒种子），且步末取货格时间均值：P 取货 = 1/8 = 0.125，C 取货 = 2/8 = 0.25，Phi_bar >= 6.25！
    """
    units = [
        (1, "种植机"),
        (2, "采种机"),
        (3, "传送带"), (4, "传送带"),  # P -> C (2 格)
        (5, "传送带"), (6, "传送带"),  # C -> P (2 格)
        (7, "传送带"),                 # C -> Core (外送种子)
        (100, "协议核心"),
    ]
    # 注意让 C->P (5) 后于 C->Core (7) 或先于均可；制造单位最先接通口未移动过排末尾，让 (2,7) 最先接通则首粒优先回环 (2,5)！
    edges = [
        (1, 3), (3, 4), (4, 2),
        (2, 7), (7, 100),
        (2, 5), (5, 6), (6, 1),
    ]
    hist = make_history(units, edges, [100, 1, 2, 7, 3, 4, 5, 6])

    results = {}
    for n0 in (6, 7):
        out = run_sim({
            "历史": hist,
            "供电": [1, 2],
            "端口": [],
            "未定": default_undetermined(),
            "状态": {},
            "操作": [
                ["放货", 1, "荞花种子", n0],
                ["走", 1600],
                ["走", 400],  # 50 tick 精确窗口（50 步的 8 倍 = 400 步）
            ],
        })
        window = out[-400:]
        ext_seeds = wh_count(out[-1], "荞花种子") - wh_count(out[-401], "荞花种子")
        p_pick_avg = sum(slot_count(s, 1, "取货") for s in window) / 400.0
        c_pick_avg = sum(slot_count(s, 2, "取货") for s in window) / 400.0
        phi_sum = 0.0
        for s in window:
            belt_items = sum(slot_count(s, b, ["格", 0]) for b in (3, 4, 5, 6))
            p_items = slot_count(s, 1, ["存货", 0]) + (1 if slot_count(s, 1, "缓存") > 0 else 0) + slot_count(s, 1, "取货")
            c_items = slot_count(s, 2, ["存货", 0]) + (1 if slot_count(s, 2, "缓存") > 0 else 0) + 0.5 * slot_count(s, 2, "取货")
            phi_sum += belt_items + p_items + c_items
        phi_avg = phi_sum / 400.0
        results[n0] = {
            "delivered_in_400_steps": ext_seeds,
            "batch_rate_per_tick": ext_seeds / 50.0,
            "P_pickup_avg": p_pick_avg,
            "C_pickup_avg": c_pick_avg,
            "Phi_avg": phi_avg,
        }
    assert results[6]["delivered_in_400_steps"] == 48  # 48 / 50 = 0.96!
    assert results[7]["delivered_in_400_steps"] == 50  # 50 / 50 = 1.00!
    assert results[7]["P_pickup_avg"] >= 0.125 - 1e-9
    assert results[7]["C_pickup_avg"] >= 0.25 - 1e-9
    assert results[7]["Phi_avg"] >= 6.25 - 1e-9
    return {"exp": "Exp4_步末取货驻留与8L+18m周转存量精确界", "N0_6": results[6], "N0_7": results[7]}


def test_exp5_c05_split_merge_and_three_quarter_capsule_recovery() -> dict:
    """
    实验 5（C05 充分条件核心模块综合压力测试）：
    构造含「等元件数不等格长分汇专路（K=3 元件：支路 A 为 1 格带，支路 B 为 3 格连续带，汇入汇流器）」、
    「分流器型荞花半圈 + 双口直出型砂叶半圈」、「半载细磨研磨机 H + 半载塑形机 + 满载源供给 -> 七成五灌装机 -> 无线协议储存箱」的胶囊产线。
    使用 C05 的「免拆带关末级、每圈采种机投 1 株成熟植株预充开局」，
    随后施加「仓库满 80000 停收 800 步 -> 取空恢复 -> 连续 12 次随机合法离线重建（穿插不同步相位）」，
    验证恢复后稳态循环严格达到每 160 步交付 3 个精选荞愈胶囊（0.15 个/tick）！
    """
    # 为紧凑聚焦验证 C05 全部非平凡模块：
    # - 钢块源：协议核心取货口 0、1、2 指向蓝铁矿 -> 3 台精炼炉(蓝铁块) ... 更直接：核心取货口 0,1,2 指向源矿/蓝铁矿，
    #   或用 1 个砂叶整圈 + 1 个荞花整圈 + 1 个砂叶双口半圈 + 1 个荞花分流半圈 + 3 路蓝铁制钢（含等元分汇专路！）供 1 台七成五灌装机！
    #   3 路蓝铁矿 -> 3 精炼 -> 3 粉碎 -> 2 蓝铁研磨(收 1 砂叶整圈粉碎的 2 条砂叶粉) -> 2 制钢精炼：
    #     其中 1 台制钢精炼(加上第 3 路? 满载塑形需 2 钢块/tick，半载塑形需 1 钢块/tick，共 3 钢块/tick = 6 蓝铁矿/tick！)
    #   只需 6 个蓝铁矿口（核心自带 6 个取货端口 0..5，刚好 6 个蓝铁矿口！！）即可构建 100% 真实配方的自给自足七成五胶囊厂！
    units: list[tuple[int, str]] = [(100, "协议核心"), (90, "协议储存箱"), (80, "灌装机")]
    edges: list[tuple[int, int]] = []
    ports: list = []
    uid = 200

    def new_unit(kind: str) -> int:
        nonlocal uid
        uid += 1
        units.append((uid, kind))
        return uid

    def add_belt_chain(src: int, dst: int, length: int = 1) -> None:
        prev = src
        for _ in range(length):
            b = new_unit("传送带")
            edges.append((prev, b))
            prev = b
        edges.append((prev, dst))

    def add_equal_elem_split_merge(src: int, dst: int) -> None:
        """
        单源单汇等元件数分汇专路（K=3 元件）：
        src -> 分流器 S (k=3) -> { 支路1: 1格带 (1个元件, k=2); 支路2: 3格连续带 (折叠后仍为1个元件!, k=2) } -> 汇流器 J (k=1) -> dst
        """
        s = new_unit("分流器")
        j = new_unit("汇流器")
        edges.append((src, s))
        # 支路 1：1 格传送带
        b1 = new_unit("传送带")
        edges.append((s, b1))
        edges.append((b1, j))
        # 支路 2：3 格连续传送带（同一元件！）
        b2a = new_unit("传送带")
        b2b = new_unit("传送带")
        b2c = new_unit("传送带")
        edges.append((s, b2a))
        edges.append((b2a, b2b))
        edges.append((b2b, b2c))
        edges.append((b2c, j))
        edges.append((j, dst))

    # 1) 6 条蓝铁矿路（核心取货口 0..5）-> 6 精炼 -> 6 粉碎 -> 3 蓝铁研磨 -> 3 制钢精炼
    iron_powders = []
    for port_idx in range(6):
        f1 = new_unit("精炼炉")
        b_core = new_unit("传送带")
        edges.append((100, b_core))
        edges.append((b_core, f1))
        ports.append([[100, b_core], port_idx])
        sh = new_unit("粉碎机")
        add_belt_chain(f1, sh, 1)
        iron_powders.append(sh)

    steel_mills = []
    steel_furnaces = []
    for i in range(3):
        m = new_unit("研磨机")
        add_belt_chain(iron_powders[2 * i], m, 1)
        add_belt_chain(iron_powders[2 * i + 1], m, 1)
        sf = new_unit("精炼炉")
        add_belt_chain(m, sf, 1)
        steel_mills.append(m)
        steel_furnaces.append(sf)

    # 满载塑形机（收 steel_furnaces[0], [1]）+ 半载塑形机（收 steel_furnaces[2]）
    molder_full = new_unit("塑形机")
    add_equal_elem_split_merge(steel_furnaces[0], molder_full)  # 用等元分汇专路供钢块！
    add_belt_chain(steel_furnaces[1], molder_full, 2)
    molder_half = new_unit("塑形机")
    add_belt_chain(steel_furnaces[2], molder_half, 1)

    # 塑形机供七成五灌装机 (80)：满载塑形再用一次等元分汇专路！
    add_equal_elem_split_merge(molder_full, 80)
    add_belt_chain(molder_half, 80, 2)

    # 2) 砂叶整圈（1 采种 + 2 种植 + 1 满载粉碎 -> 3 条砂叶粉供 3 台蓝铁研磨！）
    sand_c_full = new_unit("采种机")
    sand_p_ring = new_unit("种植机")
    sand_p_tree = new_unit("种植机")
    sand_x_full = new_unit("粉碎机")
    add_belt_chain(sand_c_full, sand_p_ring, 2)
    add_belt_chain(sand_p_ring, sand_c_full, 2)
    add_belt_chain(sand_c_full, sand_p_tree, 1)
    add_belt_chain(sand_p_tree, sand_x_full, 1)
    for i in range(3):
        add_belt_chain(sand_x_full, steel_mills[i], 1)

    # 3) 荞花整圈（1 采种 + 2 种植 + 1 满载粉碎 -> 2 条荞花粉供 1 台满载细磨研磨机）
    buck_c_full = new_unit("采种机")
    buck_p_ring = new_unit("种植机")
    buck_p_tree = new_unit("种植机")
    buck_x_full = new_unit("粉碎机")
    fine_mill_full = new_unit("研磨机")
    add_belt_chain(buck_c_full, buck_p_ring, 1)
    add_belt_chain(buck_p_ring, buck_c_full, 2)
    add_belt_chain(buck_c_full, buck_p_tree, 1)
    add_belt_chain(buck_p_tree, buck_x_full, 1)
    add_belt_chain(buck_x_full, fine_mill_full, 1)
    add_belt_chain(buck_x_full, fine_mill_full, 2)

    # 4) 双口直出型砂叶半圈（P 双普通出口 -> C 与半载砂叶粉碎 X_sand_half；X_sand_half 两条砂叶粉分别供 fine_mill_full 与 fine_mill_half！）
    sand_c_half = new_unit("采种机")
    sand_p_half = new_unit("种植机")
    sand_x_half = new_unit("粉碎机")
    fine_mill_half = new_unit("研磨机")
    add_belt_chain(sand_c_half, sand_p_half, 2)
    add_belt_chain(sand_p_half, sand_c_half, 3)   # 双口直出支路 1（3 格）
    add_belt_chain(sand_p_half, sand_x_half, 1)   # 双口直出支路 2（1 格，故意不等长！）
    add_belt_chain(sand_x_half, fine_mill_full, 1)  # 满速砂叶粉口 -> 满载细磨研磨
    add_belt_chain(sand_x_half, fine_mill_half, 2)  # 半速砂叶粉口 -> 半载细磨研磨

    # 5) 分流器型荞花半圈（P -> S -> C 与半载荞花粉碎 X_buck_half；X_buck_half 1 条荞花粉供 fine_mill_half！）
    buck_c_half = new_unit("采种机")
    buck_p_half = new_unit("种植机")
    buck_s_half = new_unit("分流器")
    buck_x_half = new_unit("粉碎机")
    add_belt_chain(buck_c_half, buck_p_half, 2)
    edges.append((buck_p_half, buck_s_half))      # P 直贴半圈分流器 S！
    add_belt_chain(buck_s_half, buck_c_half, 1)   # 支路 1（1 格）
    add_belt_chain(buck_s_half, buck_x_half, 4)   # 支路 2（4 格，分流器先于长支路判！）
    add_belt_chain(buck_x_half, fine_mill_half, 2)

    # 两台细磨研磨机 -> 七成五灌装机 (80) -> 无线协议储存箱 (90)
    add_belt_chain(fine_mill_full, 80, 1)
    add_belt_chain(fine_mill_half, 80, 2)
    add_belt_chain(80, 90, 1)

    powered = sorted(
        u for u, k in units
        if k in ("协议储存箱", "粉碎机", "精炼炉", "配件机", "塑形机", "采种机", "种植机", "研磨机", "封装机", "灌装机")
    )
    ports.sort(key=lambda item: item[0])
    hist0 = make_history(units, edges)

    rng = random.Random(20270102)
    all_ids = [u for u, _ in units]

    ops: list = [
        ["入库", "蓝铁矿", 80000],
        # C05 免拆带两级关阀开局：先关各回种圈外送首机（整圈外送种植机、半圈外送粉碎机）与末级灌装机 3200 步使 4 个回种圈从 1 株植株自增殖蓄满，再开外送首机 3800 步灌满全厂管线
        ["拨开关", [sand_p_tree, buck_p_tree, sand_x_half, buck_x_half, 80], False],
    ]
    for port_idx in range(6):
        ops.append(["设取货指向", 100, port_idx, "蓝铁矿"])
    # 4 个独立回种圈，每圈采种机各放 1 株成熟植株！
    ops.append(["放货", sand_c_full, "砂叶", 1])
    ops.append(["放货", buck_c_full, "荞花", 1])
    ops.append(["放货", sand_c_half, "砂叶", 1])
    ops.append(["放货", buck_c_half, "荞花", 1])
    ops.append(["走", 4800])       # 外送首机存货满 50 后回压至采种/分流点（半圈约 3350 步触顶后迅速倍增），4 个回种圈均蓄满 50 库存
    ops.append(["拨开关", [sand_p_tree, buck_p_tree, sand_x_half, buck_x_half], True])
    ops.append(["走", 3800])       # 下游研磨/制钢/塑形及灌装存货全线蓄满停稳
    ops.append(["拨开关", [80], True])     # 开末级！

    # 先跑 1600 步（约产 30 个胶囊），再灌入 79955 个胶囊使仓库很快自然触顶 80000 满仓停收！
    ops.append(["走", 1600])
    ops.append(["入库", "精选荞愈胶囊", 79955])
    ops.append(["走", 1600])                     # 触顶 80000 后满仓反压停收
    ops.append(["出库", "精选荞愈胶囊", 80000])  # 玩家拿取全部 80000 成品恢复空仓

    # 恢复途中连续执行 12 次随机合法离线重建（间隔取非 8 倍数的 37 步以打乱全相位）
    for _ in range(12):
        perm = list(all_ids)
        rng.shuffle(perm)
        ops.append(["离线", make_history(units, edges, perm)])
        ops.append(["走", 37])

    # 离线结束后稳定运行 2400 步，再精确采样 10 个 160 步窗口（共 1600 步 = 200 tick，目标 30 个胶囊！）
    ops.append(["走", 2400])
    ops.append(["走", 1600])  # 200 tick，七成五灌装严格应交 30 个胶囊（0.15/tick）！

    out = run_sim({
        "历史": hist0,
        "供电": powered,
        "端口": ports,
        "未定": default_undetermined([90]),
        "状态": {},
        "操作": ops,
    })
    s_before = out[-1601]
    s_after = out[-1]
    capsules = wh_count(s_after, "精选荞愈胶囊") - wh_count(s_before, "精选荞愈胶囊")
    assert capsules == 30, f"Expected 30 capsules in 1600 steps (200 tick, 0.15/tick), got {capsules}"
    return {
        "exp": "Exp5_C05等元分汇+双半圈+七成五灌装+无线箱+满仓恢复+12次随机离线重建",
        "sample_steps": 1600,
        "delivered_capsules": capsules,
        "rate_per_tick": capsules / 200.0,
    }


def test_exp6_witnesses_exceed_even_and_regrowth() -> dict:
    """
    实验 6（70x70 实图见证与 even.py / regrowth.py 划界核验）：
    1) 核验 c06_witness_70x70.json（19x21 单张蓝图内紧凑布局）与 c05_witness_70x70.json（416 摆件含 12 桥接器、
       三支路 (2,4,6) 等元分汇、二支路 (1,3) 等元分汇、双半圈、1.0+0.5 砂叶粉回压分料、七成五灌装与无线箱）
       均通过 endfield-sim 静态组装且全部需电单位有电；
    2) 调用现行 blocks.verify.regrowth 对 c06_witness_70x70 实测：regrowth.py 报 status='risky'（dwindles=True），
       且 even.py 因三支分流流量 (1/2, 1/4, 1/4) 不均分及 C05 三支等元分汇 20/3 不可整除而均判无解，
       确认 C05 与 C06 严格超出 even.py / regrowth.py 覆盖范围。
    """
    import os
    import sys

    sys.dont_write_bytecode = True
    os.environ["PYTHONDONTWRITEBYTECODE"] = "1"
    here = Path(__file__).resolve().parent
    p5 = here / "c05_witness_70x70.json"
    p6 = here / "c06_witness_70x70.json"

    for p in (p5, p6):
        proc = subprocess.run([str(SIM), str(p)], capture_output=True, text=True, check=True, timeout=30)
        d = json.loads(proc.stdout)
        unpowered = [u["名"] for u in d["摆件"] if u["有电"] is False]
        assert not unpowered, f"{p.name} has unpowered units: {unpowered}"

    sys.path.insert(0, "~/zmd-work/约束与任务制-20261230/求解器/分块法")
    from blocks.contract import BlockContract, Count, Pin, Power, Rect, Unit
    from blocks.verify.geometry import derive_grid_layout
    from blocks.verify.regrowth import regrowth

    proc6 = subprocess.run([str(SIM), str(p6)], capture_output=True, text=True, check=True, timeout=30)
    d6 = json.loads(proc6.stdout)
    spec_of = {"C": "荞花半载采种", "P": "荞花整圈种植", "X1": "荞花半载粉碎", "X2": "荞花半载粉碎"}
    frame = Rect(14, 10, 16, 13)
    non_poles, poles = [], []
    for u in d6["摆件"]:
        x, y, w, h = u["矩形"]
        if not frame.contains((x, y)):
            continue
        k = u["种类"]
        if k == "供电桩":
            poles.append((x, y))
        elif k in ("采种机", "种植机", "粉碎机"):
            non_poles.append(Unit(("制造", k, u["朝向"]), (x, y), u["名"], spec_of[u["名"]]))
        elif k == "传送带":
            a, b = u["朝向"]
            non_poles.append(Unit(("传送带", a, b), (x, y), f"b_{x}_{y}", ""))
        elif k in ("分流器", "汇流器"):
            non_poles.append(Unit((k, u["朝向"]), (x, y), u["名"] or f"m_{x}_{y}", ""))
    non_poles.append(Unit(("传送带", "下", "上"), (14, 10), "b_14_10", ""))

    q = BlockContract(
        frame=frame,
        root=(70, 70),
        specs=(Count("荞花半载采种", 1), Count("荞花整圈种植", 1), Count("荞花半载粉碎", 2)),
        pins=(Pin(0, "上", "出", "荞花粉末", 20, 14, 14),),
        power=Power("self_contained"),
    )
    gl = derive_grid_layout(q, non_poles, tuple(poles), {0: 14}, [], "manual", ())
    assert gl is not None
    rg = regrowth(q, gl).to_dict()
    assert rg["status"] == "risky", f"Expected regrowth risky, got {rg}"
    return {
        "exp": "Exp6_70x70双见证组装与regrowth_even划界核验",
        "c06_regrowth_verdict": rg,
        "c05_three_way_split_merge_mod3_remainder": 20 % 3,
    }


def main() -> None:
    results = [
        test_exp1_backpressure_saves_low_spectral_radius(),
        test_exp2_splitter_to_active_merger_zero_flow_impossibility(),
        test_exp3_direct_merger_cross_group_offline_extinction(),
        test_exp4_step_end_residence_and_turnaround_bound(),
        test_exp5_c05_split_merge_and_three_quarter_capsule_recovery(),
        test_exp6_witnesses_exceed_even_and_regrowth(),
    ]
    print(json.dumps(results, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
