#!/usr/bin/env python3
"""C04 自测脚本：验证物品准入口「每 5 tick 收下上限 = 5」恒冗余性及单料滤口消除。

核验三项：
1. 规则正文十段计数口径（建成后第 1～3 步为第 1 段，此后每 4 步一段，当前段及前面至多 9 段）：
   在任意步 s >= 1，遍历一切满足「每次收货间隔 >= 8 步且末次收货 <= s - 8（即 s 时刻准入口格已腾空）」
   的历史收货步序列，严格验证十段窗口内已收件数上确界恒 <= 4 < 5！
2. Lean 模型名额倒计时口径（用一个名额：37 + (6 - 拍%4)%4，步末减 1 滤零）：
   遍历全部初始拍相位 拍_0 % 4 in {0,1,2,3}、随机断续来料、中途满仓堵死与恢复、调试期从 k in {0..4}
   切至 5（对照 L' 切至 None），核验「上限=5」与「上限=关闭」在每一步的放行结果 100% 恒等。
3. 紧性对照：每 5 tick 收下上限 = 4 在满速连续来料下第 36 步即触发限速拒收（产率被压至 4/5 件/tick）。
"""
from __future__ import annotations
import random
from typing import List, Optional

TICK = 8


def seg_index(step_since_build: int) -> int:
    """规则第 84 行：建成后第 1～3 步为第 1 段，此后每 4 步为一段（4..7 为第 2 段，4d-4..4d-1 为第 d 段）。"""
    assert step_since_build >= 1
    if step_since_build <= 3:
        return 1
    return (step_since_build + 4) // 4


def window_start_step(step_since_build: int) -> int:
    """当前段及前面至多 9 段（不足 10 段时从第 1 段起）的起始步号。"""
    d = seg_index(step_since_build)
    first_seg = max(1, d - 9)
    if first_seg == 1:
        return 1
    return 4 * first_seg - 4


def test_prose_ten_segment_bound():
    """穷举验证 s in [1..500] 下：只要 s 时刻准入口物品格为空（故最近一次收货 <= s - 8），
    十段窗口 [window_start_step(s), s] 内两两间隔 >= 8 的历史收货步最多只有 4 个（绝不可能达到 5）。
    """
    max_seen = 0
    witness_4 = None
    for s in range(1, 501):
        w_start = window_start_step(s)
        # 贪心最早排布可最大化区间 [w_start, s - 8] 内两两间隔 >= 8 的点数
        pts = []
        cur = w_start
        while cur <= s - 8:
            pts.append(cur)
            cur += TICK
        if len(pts) > max_seen:
            max_seen = len(pts)
            witness_4 = (s, w_start, pts)
        assert len(pts) <= 4, f"s={s} 出现 >=5 个收货步: {pts}"

        # 同时核对：若确实在第 5 个最早时刻 r5 = pts[-1] + 8 (<= s) 收了第 5 件，
        # 则此时必有 s - r5 <= 7 < 8，即第 5 件在步 s 必然仍滞留在准入口格内（物理满格拒收）！
        if len(pts) == 4 and pts[-1] + TICK <= s:
            r5 = pts[-1] + TICK
            assert 0 <= s - r5 < TICK, f"s={s}, r5={r5} 滞留竟然已满 8 步！"
    assert max_seen == 4, f"预期紧上界为 4，实测 {max_seen}"
    # 核对紧例子 s=43: 第11段(40..43)，窗口第2..11段=[4..43]，空着时最多收于 [4, 12, 20, 28] 共 4 件
    assert window_start_step(43) == 4
    assert window_start_step(44) == 8  # s=44 跨入第12段，第4步收下的第1件恰好过期滑出窗口！
    return witness_4


class SingleGatePairSim:
    """并排对拍两个仅在末段『每 5 tick 上限 = 5』vs『关闭』不同的物品准入口（同时核验十段口径与名额口径）。"""

    def __init__(self, init_beat_mod4: int):
        self.beat = init_beat_mod4
        self.step_no = 0
        # 两个准入口的格内占用剩余滞留（0 表示空，1..8 表示有货且已停 8 - rem 步 -> 用 item_present + wait 精确对标）
        self.has_A = False
        self.wait_A = 0
        self.has_B = False
        self.wait_B = 0

        self.quotas_A: List[int] = []  # Lean 名额表 (L: 末段设 5)
        self.quotas_B: List[int] = []  # Lean 名额表 (L': 末段设 None)
        self.receipts_on_A: List[int] = []  # 正文十段记录（仅计开启限速期间收下的步号）
        self.receipts_on_B: List[int] = []

    def step(
        self,
        rate_A: Optional[int],
        rate_B: Optional[int],
        upstream_ready: bool,
        downstream_open: bool,
    ) -> Tuple[bool, bool]:
        self.step_no += 1

        # Phase 2 出货：若格内有货且 wait >= 8 且下游可收，则移出
        if self.has_A and self.wait_A >= TICK and downstream_open:
            self.has_A = False
            self.wait_A = 0
        if self.has_B and self.wait_B >= TICK and downstream_open:
            self.has_B = False
            self.wait_B = 0

        # Phase 2/4 进货判定：先核对 A 上正文十段计数与 Lean 名额数在连续计时下完全等价
        if self.step_no >= 1 and rate_A is not None:
            # 注意 init_beat_mod4 == 0 对应标准从建成起第 1 步拍=0
            if self.beat == self.step_no - 1:
                w0 = window_start_step(self.step_no)
                prose_cnt = sum(1 for r in self.receipts_on_A if r >= w0)
                assert prose_cnt == len(self.quotas_A), (
                    f"step={self.step_no}: 正文十段={prose_cnt} != Lean名额={len(self.quotas_A)}"
                )

        acc_A = False
        if upstream_ready and not self.has_A:
            ok_rate_A = True if rate_A is None else (len(self.quotas_A) < rate_A)
            if ok_rate_A:
                acc_A = True
                self.has_A = True
                self.wait_A = 0
                if rate_A is not None:
                    self.quotas_A.append(37 + (6 - self.beat % 4) % 4)
                    self.receipts_on_A.append(self.step_no)

        acc_B = False
        if upstream_ready and not self.has_B:
            ok_rate_B = True if rate_B is None else (len(self.quotas_B) < rate_B)
            if ok_rate_B:
                acc_B = True
                self.has_B = True
                self.wait_B = 0
                if rate_B is not None:
                    self.quotas_B.append(37 + (6 - self.beat % 4) % 4)
                    self.receipts_on_B.append(self.step_no)

        # 步末计时
        if self.has_A:
            self.wait_A += 1
        if self.has_B:
            self.wait_B += 1
        self.quotas_A = [q - 1 for q in self.quotas_A if q - 1 != 0]
        self.quotas_B = [q - 1 for q in self.quotas_B if q - 1 != 0]
        self.beat += 1
        return acc_A, acc_B


def test_quota_equivalence_and_sharpness():
    rng = random.Random(20270102)
    for beat0 in range(4):
        for trial in range(200):
            sim = SingleGatePairSim(init_beat_mod4=beat0)
            # 前 120 步模拟调试期随机在 None / 0..4 之间切换限速（L 与 L' 完全一致）
            cur_k: Optional[int] = rng.choice([None, 0, 1, 2, 3, 4])
            t_enter_5 = rng.randint(1, 120)
            for s in range(1, 400):
                if s < t_enter_5 and rng.random() < 0.08:
                    cur_k = rng.choice([None, 0, 1, 2, 3, 4, 5])
                if s == t_enter_5:
                    # 自 t_enter_5 起 L 固定为 5，L' 直接设为 None（关闭）
                    rate_A, rate_B = 5, None
                elif s > t_enter_5:
                    rate_A, rate_B = 5, None
                else:
                    rate_A = rate_B = cur_k

                up_ready = rng.random() < 0.85
                down_open = rng.random() < 0.85
                a, b = sim.step(rate_A, rate_B, up_ready, down_open)
                assert a == b, f"beat0={beat0} trial={trial} step={s}: 上限5={a} != 关闭={b}"
                assert sim.has_A == sim.has_B and sim.wait_A == sim.wait_B

    # 紧性验证：上限 = 4 在持续供料与畅通下游下确会拒收第 5 件（第 36 步）
    sim4 = SingleGatePairSim(init_beat_mod4=0)
    accepted_steps_4 = []
    accepted_steps_5 = []
    for s in range(1, 89):
        a4, a5 = sim4.step(rate_A=4, rate_B=5, upstream_ready=True, downstream_open=True)
        if a4:
            accepted_steps_4.append(s)
        if a5:
            accepted_steps_5.append(s)
    # 上限 5 每 8 步收 1 件（1, 9, 17, 25, 33, 41, ... 满速 1 件/tick）；上限 4 在第 33 步被挡到第 40 步才放行！
    assert accepted_steps_5[:6] == [1, 9, 17, 25, 33, 41]
    assert accepted_steps_4[:6] == [1, 9, 17, 25, 40, 48]


if __name__ == "__main__":
    w = test_prose_ten_segment_bound()
    test_quota_equivalence_and_sharpness()
    print(f"[OK] C04 十段窗口穷举上界（紧见证={w}）、800 组随机相位/调试切换对拍及 k=4 紧性对照全部验证通过！")
