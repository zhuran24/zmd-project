"""固定父题和块数的分法枚举。EXHAUSTED 只覆盖本次模型可交付的分法。"""

from collections import Counter, defaultdict, deque
from dataclasses import dataclass
from time import monotonic
from typing import Literal
from ortools.sat.python import cp_model as cp

from ..contract import BlockContract, Rect, Box, Point, Lane
from ..catalog import RATE, BOX_SIDE, size
from ..partition import Exchange, Plan
from ..validate import validate
from ..relax import projection
from .choices import Choices
from .decode import variants
from .rates import Route, Total
from .facilities import place
from .geometry import Model, tile
from .materials import assign_machines, connect


@dataclass(frozen=True)
class Proposal:
    status: Literal["PROPOSED", "EXHAUSTED", "UNKNOWN"]
    plan: Plan | None
    elapsed: float
    work: float = 0.0


class Planner:
    """每个实例只服务一道题。连续 next 保留试过的分配，不往别的题传播。"""

    def __init__(self, question: BlockContract, count: int, choices: Choices = Choices()):
        validate(question)
        choices.validate(question)
        if not 2 <= count <= question.frame.area:
            raise ValueError("分块数须在 2 和框面积之间")
        self.question = question
        self._projections = defaultdict(set)
        self.skipped_families = 0
        self._alternatives = deque()
        self._try_detail = False
        self._exhausted = False
        self.choices = choices
        self.model = model = Model()
        self.frames = tile(model, question.frame, count)
        self.machines, areas, amounts = assign_machines(model, question, self.frames, choices.cap)
        self.facilities = place(model, question, self.frames, areas, amounts, choices)
        for frame, area in zip(self.frames, areas):
            model.cp.add(area <= frame.area)
        self.outer, self.transfers, self.crossings = connect(
            model, question, self.frames, amounts, choices
        )

    def fix_frames(self, rectangles: tuple[Rect, ...]):
        """明确指定一组框。按左上角 (x,y) 顺序编号。"""
        for rect, frame in zip(rectangles, self.frames, strict=True):
            for x, v in zip(rect, (frame.x, frame.y, frame.w, frame.h)):
                self.model.cp.add(v == x)

    def fix_facilities(
        self, *, gap: int, core: Point, axis: str, reserve: Rect, boxes: tuple[tuple[Box, ...], ...]
    ):
        """指定全厂的设施决定，方便按给定分法复核。所有值都交给约束求解。"""
        f = self.facilities
        if f.gap is None or not f.core_xy or len(f.reserves) != 1:
            raise ValueError("只能给包含缺口选择、核心与一块空地的整厂题指定设施")
        if axis not in ("上下", "左右") or len(boxes) != len(self.frames):
            raise ValueError("核心朝向或逐区箱数无效")
        cp_model = self.model.cp
        cp_model.add(f.gap == gap)
        cp_model.add(f.vertical == int(axis == "上下"))
        for var, value in zip((*f.core_xy, *f.reserves[0]), (*core, *reserve), strict=True):
            cp_model.add(var == value)
        possible = {box for box, _ in f.boxes}
        if any(b not in possible for group in boxes for b in group):
            raise ValueError("给出的专箱不在本次允许的收货方式中")
        groups = defaultdict(list)
        for box, owners in f.boxes:
            groups[box].append(owners)
        for b, slots in groups.items():
            for i, requested in enumerate(boxes):
                cp_model.add(sum(v[i] for v in slots) == requested.count(b))

    def fix_core_inputs(self, inputs: tuple[Lane, ...]):
        """给定核心收货清单，仍由模型统一决定箱和过界流。"""
        wanted = Counter(inputs)
        available = dict(self.facilities.sinks)
        if wanted.keys() - available.keys():
            raise ValueError("核心收货速率超出所选范围")
        for lane, n in available.items():
            self.model.cp.add(n == wanted[lane])

    def fix_totals(self, totals: dict[Route, Total]):
        """固定每种货的过界条数和总量，仍允许不同的带速分组。"""
        if totals.keys() - self.transfers.keys():
            raise ValueError("指定了不存在的流")
        for key, flow in self.transfers.items():
            n, a = totals.get(key, Total(0, 0))
            self.model.cp.add(flow.count == n)
            self.model.cp.add(flow.amount == a)

    def fix_flows(self, flows: tuple[Exchange, ...]):
        """完整指定内部交接。每条流必须在声明的带速目录中。"""

        by_route = defaultdict(Counter)
        for f in flows:
            key = Route(f.src, f.dst, f.item)
            if key not in self.transfers or not 1 <= f.rate <= RATE or f.count <= 0:
                raise ValueError(f"未知或无效的流 {f}")
            by_route[key][f.rate] += f.count
        self.fix_totals(
            {
                k: Total(row.total(), sum(n * r for r, n in row.items()))
                for k, row in by_route.items()
            }
        )
        for key, transfer in self.transfers.items():
            row = by_route[key]
            if transfer.rates and row.keys() - transfer.rates.keys():
                raise ValueError("指定的带速在所选目录以外")
            for r, var in transfer.rates.items():
                self.model.cp.add(var == row[r])
            transfer.fixed = tuple(sorted(row.elements()))

    def _excluded_family(self, plan):
        """同一组变化只重分同方向、同公边、同货的带速。

        各条的区间一致且总流量固定，故按截面取前缀和时每一项完全相同。
        形状和禁占格也相同。这里绝不使用含具体接法的逐格否决。
        """
        for child in plan.children:
            rules = self._projections.get((child.frame.w, child.frame.h))
            if not rules:
                continue
            d = projection(child)
            for rule in rules:
                depends_on_pose = bool(rule.blocked or any(rule.rows) or any(rule.columns))
                if depends_on_pose and (child.core or child.reserves):
                    # 上级仍可能把选址权交给下层，保守地留给下层逐个检查。
                    continue
                if rule.covered_by(d):
                    return True
        return False

    def _resume(self):
        """排队后新学的割仍然有效。其他总量方案按原顺序轮换。"""
        while self._alternatives:
            batch = self._alternatives.popleft()
            plan = next(batch, None)
            if plan is None:
                continue
            if self._excluded_family(plan):
                self.skipped_families += 1
                continue
            self._alternatives.append(batch)
            return plan
        return None

    def next(
        self, *, budget_s: float, workers: int = 1, seed: int = 317, work_limit: float | None = None
    ) -> Proposal:
        start = monotonic()
        if budget_s <= 0 or (work_limit is not None and work_limit <= 0):
            return Proposal("UNKNOWN", None, 0)
        if self._try_detail or self._exhausted:
            self._try_detail = False
            plan = self._resume()
            if plan:
                return Proposal("PROPOSED", plan, monotonic() - start)
            if self._exhausted:
                return Proposal("EXHAUSTED", None, monotonic() - start)
        solver = cp.CpSolver()
        solver.parameters.max_time_in_seconds = budget_s
        solver.parameters.num_search_workers = workers
        solver.parameters.random_seed = seed
        if work_limit is not None:
            solver.parameters.max_deterministic_time = work_limit
        status = solver.solve(self.model.cp)
        if status == cp.MODEL_INVALID:
            raise ValueError(solver.solution_info())
        work = solver.response_proto.deterministic_time
        if status not in (cp.OPTIMAL, cp.FEASIBLE):
            self._exhausted = status == cp.INFEASIBLE
            plan = self._resume()
            if plan:
                return Proposal("PROPOSED", plan, monotonic() - start, work)
            state = "EXHAUSTED" if self._exhausted else "UNKNOWN"
            return Proposal(state, None, monotonic() - start, work)
        batch = variants(self, solver.value)
        plan = next(batch)
        # CP 只负责总量或逐速率选择。该组尚未交出的带速分法由队列拥有。
        variables = self.model.decisions
        self.model.cp.add_forbidden_assignments(variables, [[solver.value(x) for x in variables]])
        self._alternatives.append(batch)
        self._try_detail = True
        return Proposal("PROPOSED", plan, monotonic() - start, work)

    def fix_machines(self, specs: tuple[dict[str, int], ...]):
        for actual, fixed in zip(self.machines, specs, strict=True):
            if fixed.keys() - actual.keys():
                raise ValueError("分配了父题没有的规格")
            for name, n in actual.items():
                self.model.cp.add(n == fixed.get(name, 0))

    def exclude_packing(self, rule) -> bool:
        """只提前编译不含实物位置和截面要求的投影，不能把这些前提丢掉。"""
        if rule.width > self.question.frame.w or rule.height > self.question.frame.h:
            return False
        group = self._projections[rule.width, rule.height]
        if rule in group:
            return False
        group.add(rule)
        if rule.blocked or any(rule.columns) or any(rule.rows):
            return False
        demand = Counter(rule.bodies)
        for i, f in enumerate(self.frames):
            clauses = [
                self.model.le(f.w, rule.width - 1),
                self.model.le(rule.width + 1, f.w),
                self.model.le(f.h, rule.height - 1),
                self.model.le(rule.height + 1, f.h),
            ]
            for shape, n in demand.items():
                available = sum(v for name, v in self.machines[i].items() if size(name) == shape)
                if shape == (BOX_SIDE, BOX_SIDE):
                    available += sum(owners[i] for box, owners in self.facilities.boxes)
                clauses.append(self.model.le(available, n - 1))
            self.model.cp.add_bool_or(clauses)
        return True
