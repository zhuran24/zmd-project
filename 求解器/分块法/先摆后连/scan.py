"""逐个读完整装箱搜索发来的矩形集。计算超时中止子进程，不作否定。"""

import os
import select
import subprocess
from collections import defaultdict
from time import monotonic
from geometry import SIDES, SIZES, edge, shape


class Scanner:
    def __init__(self, inst, binary):
        x, y, w, h = inst.p["框"]
        self.origin = x, y
        sizes = defaultdict(int)
        needs = defaultdict(lambda: [set(), set()])
        for n, ins, outs, fields in inst.roles.values():
            kind = fields["kind"]
            size = tuple(sorted(SIZES[kind]))
            sizes[size] += n
            for d in range(4):
                dims = shape(kind, d)
                a, b = (len(outs), len(ins)) if d in (0, 3) else (len(ins), len(outs))
                needs[size][int(dims[0] != size[0])].add(
                    (a + 1 if d % 2 == 0 else -a - 1, b)
                )
        pins = [0] * 4
        fixed = []
        for (s, io, t, slot), group in inst.pins.items():
            pins[SIDES.index(s)] += len(group)
            if slot is not None:
                a, b = edge(inst.p["框"], s, slot)
                if (a, b) in inst.cells:
                    fixed.append((a - x, b - y))
        rows = [(w, h, inst.tier, len(sizes)), pins, [len(fixed)], *fixed]
        for dims, n in sizes.items():
            rows.append((*dims, n))
            for limits in needs[dims]:
                rows.extend([[len(limits)], *sorted(limits)])
        self.proc = subprocess.Popen(
            [binary, str(os.getpid())],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
        )
        self.proc.stdin.write("".join(" ".join(map(str, r)) + "\n" for r in rows))
        self.proc.stdin.flush()
        self.held = False
        self.nodes = 0

    def next(self, end):
        if self.held:
            self.proc.stdin.write("N\n")
            self.proc.stdin.flush()
            self.held = False
        if not select.select([self.proc.stdout], [], [], max(0, end - monotonic()))[0]:
            self.close()
            return "UNKNOWN", None
        row = self.proc.stdout.readline().split()
        if not row:
            raise RuntimeError(f"装箱枚举器异常退出 {self.proc.wait()}")
        self.nodes = int(row[1])
        if row[0] == "END":
            if self.proc.wait() != 0:
                raise RuntimeError("枚举器结算异常")
            return "INFEASIBLE", None
        if row[0] != "G" or 4 * int(row[2]) != len(row) - 3:
            raise RuntimeError("装箱枚举器响应格式错误")
        x, y = self.origin
        self.held = True
        return "FEASIBLE", tuple(
            (x + int(a), y + int(b), int(w), int(h))
            for a, b, w, h in zip(*[iter(row[3:])] * 4)
        )

    def close(self):
        if self.proc.poll() is None:
            self.proc.terminate()
            self.proc.wait()
