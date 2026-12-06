"""从实际机身、路由回话和有限切树目录更新几何提案。"""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
from functools import cache
from heapq import nsmallest
from itertools import combinations
from math import ceil, isqrt
from pathlib import Path
from random import Random

from shared import grouping, key, lines, model_key, read, record
from model import cp

KEEP = 8
TOPOLOGIES = 24
PAGE = 72
BARE_SECONDS = 0.05
BARE_LOG = "裸装表.jsonl"
FEEDBACK_LOG = "形状回话.jsonl"


def body_shapes(specs):
    bodies = Counter()
    for name, count in specs.items():
        a, b = sorted(grouping.SIZES[grouping.SPECS[name]["机型"]])
        bodies[a, b] += count
    return tuple((a, b, n) for (a, b), n in sorted(bodies.items()) if n)


def bare_result(bodies, w, h, wall, *, seconds=BARE_SECONDS):
    """独立几何放宽，只放可转机身、一根桩和左边满列墙口。"""
    if min(w, h) < 1 or (wall and h % 3):
        raise ValueError("裸装矩形须有效，左墙按每三格占满")
    model = cp.CpModel()
    xs, ys = [], []
    if wall:
        for y in range(0, h, 3):
            xs.append(model.new_fixed_size_interval_var(0, 1, "墙口X"))
            ys.append(model.new_fixed_size_interval_var(y, 3, "墙口Y"))
    for a, b, count in (*bodies, (2, 2, 1)):
        allow_a = a + int(wall) <= w and b <= h
        allow_b = b + int(wall) <= w and a <= h
        if not (allow_a or allow_b):
            model.add_bool_or([])
            continue
        prev = None
        for _ in range(count):
            x = model.new_int_var(int(wall), w - a, "X")
            y = model.new_int_var(0, h - a, "Y")
            if a != b and allow_a and allow_b:
                rotate = model.new_bool_var("转")
                dx = a + (b - a) * rotate
                dy = b - (b - a) * rotate
                xe = model.new_int_var(int(wall) + a, w, "X尾")
                ye = model.new_int_var(a, h, "Y尾")
                xs.append(model.new_interval_var(x, dx, xe, "物件X"))
                ys.append(model.new_interval_var(y, dy, ye, "物件Y"))
            else:
                dx, dy = (a, b) if allow_a else (b, a)
                model.add(x + dx <= w)
                model.add(y + dy <= h)
                xs.append(model.new_fixed_size_interval_var(x, dx, "物件X"))
                ys.append(model.new_fixed_size_interval_var(y, dy, "物件Y"))
            numbered = y * w + x
            if prev is not None:
                model.add(prev < numbered)
            prev = numbered
    model.add_no_overlap_2d(xs, ys)
    solver = cp.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.max_time_in_seconds = seconds
    status = solver.status_name(solver.solve(model))
    if status not in ("OPTIMAL", "FEASIBLE", "INFEASIBLE", "UNKNOWN"):
        raise ValueError(f"裸装模型异常 {status}")
    return status


class BarePacking:
    """同机身集合共享精确结果。裸装正例可随两边扩展。"""

    def __init__(self, path):
        self.path = path
        self.results = {}
        self.feasible = defaultdict(list)
        for row in lines(path):
            bodies = tuple(map(tuple, row["机身"]))
            self._register(bodies, *row["宽高"], row["左墙"], row["CP"])

    def _register(self, bodies, w, h, wall, status):
        self.results[bodies, w, h, wall] = status
        if status in ("OPTIMAL", "FEASIBLE"):
            frontier = self.feasible[bodies, wall]
            frontier[:] = [(a, b) for a, b in frontier if a < w or b < h]
            frontier.append((w, h))

    def packable(self, bodies, w, h, wall):
        if not wall and w > h:
            w, h = h, w
        token = bodies, w, h, wall
        existing = self.results.get(token)
        if existing is not None:
            return existing != "INFEASIBLE"
        if any(a <= w and b <= h for a, b in self.feasible[bodies, wall]):
            return True
        status = bare_result(bodies, w, h, wall)
        self._register(bodies, w, h, wall, status)
        record(self.path, dict(机身=bodies, 宽高=[w, h], 左墙=wall, CP=status,
                               秒=BARE_SECONDS, 工作线程=1))
        return status != "INFEASIBLE"


def bare_packable(specs, w, h, touches_left_wall):
    """用在无持久缓存的调用点；候选生成使用 BarePacking。"""
    return bare_result(body_shapes(specs), w, h, touches_left_wall) != "INFEASIBLE"


@dataclass(frozen=True, slots=True)
class Entry:
    score: float
    cut: int = 0
    low: Entry | None = None
    high: Entry | None = None


@dataclass(slots=True)
class Feedback:
    missed: int = 0
    witnessed: bool = False
    closed_negative: bool = False

    @property
    def penalty(self):
        return 18.0 * self.missed - 8.0 * self.witnessed


class ShapeTable:
    def __init__(self, bodies, lanes, packing, shape_stats):
        self.bodies = bodies
        self.areas = {k: sum(a * b * n for a, b, n in sizes) for k, sizes in bodies.items()}
        self.targets = {k: 1.38 * area + 4 + 1.2 * lanes[k] for k, area in self.areas.items()}
        self.packing = packing
        self.stats = shape_stats
        self._bounds = cache(self._measure)
        self._entries = cache(self._combine)

    def clear(self):
        self._entries.cache_clear()

    def best(self, tree, w, h, wall=False):
        return self._entries(frozen(tree), w, h, wall)

    def _measure(self, tree, wall):
        if isinstance(tree, str):
            side = max(a for a, _, _ in self.bodies[tree])
            return side + int(wall), side, self.areas[tree] + 4
        axis, low, high = tree
        a = self._bounds(low, wall)
        b = self._bounds(high, wall and axis == 1)
        if axis == 0:
            return a[0] + b[0], max(a[1], b[1]), a[2] + b[2]
        return max(a[0], b[0]), a[1] + b[1], a[2] + b[2]

    def _combine(self, tree, w, h, wall):
        minw, minh, area = self._bounds(tree, wall)
        if w < minw or h < minh or (w - int(wall)) * h < area or (wall and h % 3):
            return ()
        if isinstance(tree, str):
            return self._leaf(tree, w, h, wall)

        axis, low, high = tree
        wall_high = wall and axis == 1
        first = self._bounds(low, wall)[axis]
        last = (w, h)[axis] - self._bounds(high, wall_high)[axis]
        step = 3 if wall_high else 1
        first += -first % step
        splits = []
        for cut in range(first, last + 1, step):
            low_wh = (cut, h) if axis == 0 else (w, cut)
            high_wh = (w - cut, h) if axis == 0 else (w, h - cut)
            a = self._entries(low, *low_wh, wall)
            if a:
                b = self._entries(high, *high_wh, wall_high)
                if b:
                    splits.append((cut, a, b))

        def ranking(entry):
            return entry.score, entry.cut

        distinct = (Entry(a[0].score + b[0].score, cut, a[0], b[0]) for cut, a, b in splits)
        result = nsmallest(KEEP, distinct, key=ranking)
        if 0 < len(result) < KEEP:
            extra = (
                Entry(u.score + v.score, cut, u, v)
                for cut, a, b in splits for i, u in enumerate(a) for j, v in enumerate(b)
                if i or j
            )
            result.extend(nsmallest(KEEP - len(result), extra, key=ranking))
            result.sort(key=ranking)
        return tuple(result)

    def _leaf(self, leaf, w, h, wall):
        stats = self.stats.get((leaf, w, h, wall))
        if stats is not None and stats.closed_negative:
            return ()
        if not self.packing.packable(self.bodies[leaf], w, h, wall):
            return ()
        difference = (w - int(wall)) * h - self.targets[leaf]
        score = 0.04 * min(0, difference) ** 2 + 0.003 * max(0, difference) ** 2
        return (Entry(score + (stats.penalty if stats is not None else 0.0)),)


def frozen(tree):
    if isinstance(tree, str):
        return tree
    axis, low, high = tree
    return axis, frozen(low), frozen(high)


def render(tree, entry, w, h):
    frames = {}

    def walk(node, value, x, y, width, height):
        if isinstance(node, str):
            frames[node] = [x, y, width, height]
            return node
        axis, low, high = node
        cut = value.cut
        if axis == 0:
            a = walk(low, value.low, x, y, cut, height)
            b = walk(high, value.high, x + cut, y, width - cut, height)
        else:
            a = walk(low, value.low, x, y, width, cut)
            b = walk(high, value.high, x, y + cut, width, height - cut)
        return [axis, a, b]

    return walk(tree, entry, 0, 0, w, h), frames


def _stack(parts, axis):
    if len(parts) == 1:
        return parts[0]
    cut = len(parts) // 2
    return axis, _stack(parts[:cut], axis), _stack(parts[cut:], axis)


def _bands(counts, axis):
    return _stack([_stack([None] * n, 1 - axis) for n in counts], axis)


def _pattern(tree):
    if tree is None:
        return tree
    axis, low, high = tree
    pieces = []
    for branch in map(_pattern, (low, high)):
        pieces.extend(branch[1] if branch is not None and branch[0] == axis else (branch,))
    return axis, tuple(pieces)


def _parts(n, count):
    even = tuple((i + 1) * n // count - i * n // count for i in range(count))
    choices = [even[i:] + even[:i] for i in range(count)]
    for tilt in range(1, min(3, max(0, min(even) - 1)) + 1):
        skew = [even[0] - tilt, *even[1:-1], even[-1] + tilt]
        choices.extend((tuple(skew), tuple(reversed(skew))))
    return dict.fromkeys(choices)


def _general_shapes(n, seed):
    patterns = {"纵叠": [_stack([None] * n, 1)], "横排": [_stack([None] * n, 0)]}
    for count in range(2, min(4, n) + 1):
        patterns[f"{count}列"] = [_bands(sizes, 0) for sizes in _parts(n, count)]
        patterns[f"{count}行"] = [_bands(sizes, 1) for sizes in _parts(n, count)]
    if n >= 6:
        mixed = []
        for a, b in _parts(n, 2):
            if a < 2 or b < 2:
                continue
            columns = [_bands(next(iter(_parts(v, 2))), 0) for v in (a, b)]
            rows = [_bands(next(iter(_parts(v, 2))), 1) for v in (a, b)]
            mixed.extend(((0, columns[0], rows[1]), (0, rows[0], columns[1]),
                          (0, rows[0], rows[1]), (1, columns[0], columns[1]),
                          (1, rows[0], columns[1]), (1, columns[0], rows[1])))
        patterns["多层"] = mixed

    rng = Random(seed)

    def draw(count, depth):
        if count == 1:
            return None
        limit = 1 << (depth - 1)
        cut = rng.randint(max(1, count - limit), min(count - 1, limit))
        return rng.randrange(2), draw(cut, depth - 1), draw(count - cut, depth - 1)

    depth = max(5, (n - 1).bit_length())
    patterns["抽样"] = [draw(n, depth) for _ in range(36)]
    seen = set()
    for kind, trees in patterns.items():
        for tree in trees:
            token = _pattern(tree)
            if token not in seen:
                seen.add(token)
                yield kind, tree


def _label(tree, order):
    if tree is None:
        return next(order)
    axis, low, high = tree
    return axis, _label(low, order), _label(high, order)


def _rough_slots(tree, areas, w, h):
    """按当前标签的实际机身面积递归分配估计槽位。"""
    def weigh(node):
        if isinstance(node, str):
            return areas[node], node
        axis, low, high = node
        a, b = weigh(low), weigh(high)
        return a[0] + b[0], (axis, a, b)

    slots = {}

    def walk(node, x, y, width, height):
        total, subtree = node
        if isinstance(subtree, str):
            slots[subtree] = (x, y, width, height)
            return
        axis, a, b = subtree
        ratio = a[0] / total
        if axis == 0:
            cut = width * ratio
            walk(a, x, y, cut, height)
            walk(b, x + cut, y, width - cut, height)
        else:
            cut = height * ratio
            walk(a, x, y, width, cut)
            walk(b, x, y + cut, width, height - cut)

    walk(weigh(tree), 0.0, 0.0, w, h)
    return slots


def _layout_family(pattern):
    """同轴切口展开后，按结构归类，抽样树与模板树共享配额。"""
    if pattern is None:
        return "纵叠", ()
    axis, bands = pattern
    if all(branch is None for branch in bands):
        return ("横排" if axis == 0 else "纵叠"), ()
    if any(branch and any(part is not None for part in branch[1]) for branch in bands):
        return "多层", ()
    counts = tuple(len(branch[1]) if branch else 1 for branch in bands)
    if axis == 1:
        return "分行", counts
    return (f"{len(counts)}列" if len(counts) <= 3 else "多列"), counts


def _layouts(group, body_areas, bodies):
    leaves = sorted(body_areas)
    seed = group.get("种子", 17)
    rng = Random(seed)
    total = sum(body_areas.values())
    wall = bool(group["父"].get("墙口"))
    h = group["父"]["框"][3] if wall else (1.8 * total) ** 0.5
    w = 1.8 * total / h
    edges = Counter((a, b) for a, b, _ in group["组间及外线"])
    inside, outside = [], defaultdict(Counter)
    for (a, b), n in edges.items():
        if a in bodies and b in bodies:
            inside.append((a, b, n))
        elif a in bodies:
            outside[a][b] += n
        else:
            outside[b][a] += n

    degree = Counter()
    for (a, b), n in edges.items():
        degree[a] += n
        degree[b] += n
    total_wall_demand = sum(outside[k]["墙"] for k in leaves)
    targets = {k: 1.42 * body_areas[k] + 4 + 1.2 * degree[k] for k in leaves}
    single_spans = {k: sum(u * n for u, _, n in sizes) + 3 for k, sizes in bodies.items()}
    min_sizes = {k: (max(a for a, _, _ in v), max(b for _, b, _ in v)) for k, v in bodies.items()}

    def score(tree):
        slots = _rough_slots(tree, body_areas, w, h)
        centres = {}
        loss = 0.0
        wall_ports = 0.0
        for k, (x, y, a, b) in slots.items():
            centres[k] = (x + a / 2, y + b / 2)
            gaps = (x, y, max(0, w - x - a), max(0, h - y - b))
            demands = outside[k]
            loss += sum(demands[s] * d for s, d in zip("左上右下", gaps))
            left_wall = wall and x <= 1e-7
            if wall:
                own = demands["墙"]
                loss += 1.2 * own * x
                if left_wall:
                    wall_ports += b / 3
                    if not own:
                        loss += 2.5 * b
                    loss += 12 * max(0, 6 - b)
                    if x + a >= w - 1e-6:
                        loss += 35
            minor, major = min_sizes[k]
            net = max(1.0, a - int(left_wall))
            short, long = sorted((net, b))
            loss += 2.0 * max(0, targets[k] - net * b)
            if short < 2 * minor:
                loss += 8.0 * max(0, single_spans[k] - long) + 4.0 * (2 * minor - short)
            loss += 5 * max(0, minor - short) + 3 * max(0, major - long)
        if wall:
            loss += 18.0 * max(0, total_wall_demand - wall_ports)
        for a, b, n in inside:
            x, y = centres[a]
            u, v = centres[b]
            loss += 0.7 * n * (abs(x - u) + abs(y - v))
        return loss

    swaps = list(combinations(range(len(leaves)), 2))
    rows = []
    for index, (_, shape) in enumerate(_general_shapes(len(leaves), seed)):
        kind, counts = _layout_family(_pattern(shape))
        best = None
        for order in (leaves[:], rng.sample(leaves, len(leaves))):
            value = score(_label(shape, iter(order)))
            for _ in range(2):
                changed = False
                for i, j in rng.sample(swaps, min(24, len(swaps))):
                    order[i], order[j] = order[j], order[i]
                    trial = score(_label(shape, iter(order)))
                    if trial < value - 1e-7:
                        value = trial
                        changed = True
                    else:
                        order[i], order[j] = order[j], order[i]
                if not changed:
                    break
            result = (value, _label(shape, iter(order)))
            if best is None or value < best[0]:
                best = result
        rows.append((best[0], index, kind, best[1], counts))

    ranked = sorted(rows)
    quotas = Counter()
    balanced = set()
    selected = set()
    for _, i, kind, _, counts in ranked:
        if quotas[kind] < (1 if kind in ("纵叠", "横排") else 3):
            selected.add(i)
            quotas[kind] += 1
        if kind in ("2列", "3列") and kind not in balanced and max(counts) - min(counts) <= 1:
            selected.add(i)
            balanced.add(kind)
    for _, i, _, _, _ in ranked:
        if len(selected) >= TOPOLOGIES:
            break
        selected.add(i)
    return [(kind, tree) for _, i, kind, tree, _ in ranked if i in selected]


def middle_area(group, total):
    loads = 4 * len(group["规格"])
    if group["父"].get("墙口"):
        h = group["父"]["框"][3]
        return h * round((1.85 * total + h + loads) / h)
    return ceil(1.77 * total) + loads


def _parent_shapes(group, bodies, total):
    parent = group["父"]
    count = len(bodies)
    wall = bool(parent.get("墙口"))
    loads = 4 * count
    mid = middle_area(group, total)
    if wall:
        h = parent["框"][3]
        fixed = h + loads
        lo = ceil((1.38 * total + fixed) / h)
        hi = min(64, ceil((2.62 * total + fixed) / h))
        order = sorted(range(lo, hi + 1), key=lambda w: (abs(w * h - mid), w))
        return [(w, h) for w in order], []

    lo = ceil(1.36 * total) + loads
    hi = ceil(2.38 * total) + loads
    side = isqrt(mid)
    shapes = []
    for w in range(max(3, side - 6), min(64, side + 7) + 1):
        for h in range(max(3, side - 6), min(64, side + 7) + 1):
            if lo <= w * h <= hi:
                shapes.append((w, h))

    pitch = 2 * min(a for sizes in bodies.values() for a, _, _ in sizes)
    stack_shapes = []
    for rise in (pitch, pitch + 1, pitch - 1):
        h = rise * count
        if h > 64:
            continue
        widths = range(max(3, ceil(lo / h) - 1), min(64, ceil(hi / h)) + 1)
        stack_shapes.extend((w, h) for w in sorted(widths, key=lambda w: (abs(w * h - mid), w)))
    roots = sorted(set(shapes + stack_shapes),
                   key=lambda wh: (abs(wh[0] * wh[1] - mid), abs(wh[0] - wh[1]), wh))
    return roots, set(stack_shapes)


class Engine:
    def __init__(self, group, case_dir):
        bodies = {k: body_shapes(specs) for k, specs in group["规格"].items()}
        loads = Counter(k for a, b, _ in group["组间及外线"] for k in (a, b) if k != "墙")
        self.wall = bool(group["父"].get("墙口"))
        self.case_dir = Path(case_dir).resolve()
        self.feedback_path = self.case_dir / FEEDBACK_LOG
        self.shape_stats = {}
        self.closed_proofs = set()
        for row in lines(self.feedback_path):
            self._observe(row)
        self.table = ShapeTable(bodies, loads, BarePacking(self.case_dir / BARE_LOG), self.shape_stats)
        layouts = _layouts(group, self.table.areas, bodies)
        self.layouts = layouts
        trees = [tree for _, tree in layouts]
        roots, stack_shapes = _parent_shapes(group, bodies, sum(self.table.areas.values()))
        preferred = [tree for kind, tree in layouts if kind == "纵叠"]
        self.configs = []
        for i, (w, h) in enumerate(roots):
            order = trees[i % len(trees):] + trees[:i % len(trees)]
            if (w, h) in stack_shapes:
                order = dict.fromkeys(preferred + order)
            self.configs.extend((tree, w, h) for tree in order)
        self.scan = 0
        self.sweep = 0
        self.bound = None
        self.active = []
        self.revisit = None
        self.revisit_counts = Counter()
        self.page_info = {}

    def _observe(self, row):
        k, (w, h), wall, status = row["叶"], row["宽高"], row["左墙"], row["状态"]
        stat = self.shape_stats.setdefault((k, w, h, wall), Feedback())
        if status == "摆出":
            stat.witnessed = True
        elif status in ("证无解", "没结论"):
            stat.missed += 1
        else:
            raise ValueError(f"未知的叶反馈 {status}")
        if "无带否证" in row:
            proof = row["无带否证"]
            token = self._closed_proof(proof["合同"], proof)
            box = proof["合同"]["框"]
            if (status != "证无解" or token is None or token != proof["键"]
                or box[2:] != [w, h] or (self.wall and box[0] == 0) != wall):
                raise ValueError("无带否证与反馈形状或精确来源不合")
            stat.closed_negative = True
            self.closed_proofs.add((k, token))

    def _closed_proof(self, q, reply):
        if q["过界带"] or reply.get("CP") != "INFEASIBLE" or not reply.get("记录"):
            return None
        if set(q) - {"版本", "框", "规格", "过界带", "墙口"}:
            return None
        reference = Path(reply["记录"])
        folder = (self.case_dir / reference).resolve()
        if reference.is_absolute() or not folder.is_relative_to(self.case_dir):
            return None
        try:
            result, conditions, source = (read(folder / name) for name in ("结果.json", "条件.json", "题目.json"))
        except FileNotFoundError:
            return None
        token = key(model_key(q))
        if (result.get("状态") == "证无解" and result.get("CP") == "INFEASIBLE"
            and result.get("工作线程") == 1 and "验图异常" not in result
            and key(conditions) == key(model_key(source)) == token):
            return token
        return None

    def blocks(self, leaf, q):
        """实际配路后，永久否决同键的无过界带合同。"""
        return not q["过界带"] and (leaf, key(model_key(q))) in self.closed_proofs

    def update(self, feedback, *, tree=None, parent_size=None):
        changed = False
        for k, q, status, *source in feedback:
            x, _, w, h = q["框"]
            row = dict(叶=k, 宽高=[w, h], 左墙=self.wall and x == 0, 状态=status)
            if status == "证无解" and source:
                reply = source[0]
                token = self._closed_proof(q, reply)
                if token is not None:
                    row["无带否证"] = dict(合同=q, 记录=reply["记录"], CP="INFEASIBLE", 键=token)
            self._observe(row)
            record(self.feedback_path, row)
            changed = True
        if changed:
            self.table.clear()
            if tree is not None and parent_size is not None:
                self.revisit = frozen(tree), *parent_size

    def proposals(self, best_area=None):
        if best_area != self.bound or not self.active and not self.page_info:
            self.bound = best_area
            self.active = [v for v in self.configs if best_area is None or v[1] * v[2] < best_area]
            if best_area is not None:
                self.active.sort(key=lambda v: best_area - v[1] * v[2])
            self.scan = self.sweep = 0
        if self.scan == len(self.active) and self.active:
            self.scan = 0
            self.sweep += 1
        revisit = self.revisit
        self.revisit = None
        start = self.scan
        stop = min(len(self.active), start + PAGE)
        chosen = self.active[start:stop]
        if (revisit is not None and self.revisit_counts[revisit] < 2
                and any(v[1:] == revisit[1:] for v in chosen)):
            if revisit not in chosen and len(chosen) == PAGE:
                stop -= 1
                chosen.pop()
            chosen.insert(0, revisit)
            self.revisit_counts[revisit] += 1
        self.scan = stop
        self.page_info = dict(pages=max(1, ceil(len(self.active) / (PAGE - 1))),
                              父尺寸树配置数=len(self.active), 本页常规配置数=stop - start,
                              本遍已扫=stop, 遍号=self.sweep, 本遍结束=stop == len(self.active))
        seen = set()
        for tree, w, h in dict.fromkeys(chosen):
            for entry in self.table.best(tree, w, h, self.wall):
                rendered, frames = render(tree, entry, w, h)
                identity = tuple(sorted((k, *box) for k, box in frames.items()))
                if identity not in seen:
                    seen.add(identity)
                    yield rendered, frames, entry.score
