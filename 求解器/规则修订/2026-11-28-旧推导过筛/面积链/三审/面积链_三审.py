#!/usr/bin/env python3
"""面积链（面积预算、空矩形上界、增机面积界修正版）三审的独立复算。

坐标：左下角格为 (0,0)，x 向右、y 向上（《求解约束》的坐标）。
周边模型只用条文里写明的东西（见 build、pylon_cap 的注释），不读别席的程序和输出。

用法（在本文件所在目录）：
  python3 -B 面积链_三审.py 标量              # 常数、增量、桩数、各档标量上界和尺寸、无桥、内带最多能被桩占几格
  python3 -B 面积链_三审.py 任务 > 任务.jsonl   # 列出要逐位置判定的全部（配置、面积、尺寸、桩数、起点），32,240 个
  python3 -B 面积链_三审.py 外线               # 算「外边两条线」这一部分与矩形位置无关时的最小缺口，存成 外线.json
  python3 -B 面积链_三审.py 判定 任务.jsonl 结果.jsonl [进程数] [难]
  python3 -B 面积链_三审.py 汇总 结果.jsonl
  python3 -B 面积链_三审.py 见证               # 各档上界面积上已知放得下的位置应当有解（核模型没有多加约束）
  python3 -B 面积链_三审.py 单点 配置 A W H P a b [预算]

每个位置判的是：在这个矩形位置、这个桩数下，「X0+Y0 不超过预算」有没有解。判法有四种，都只会把无解判成无解：
  整个模型；只数矩形一圈（这一部分的缺口就超预算）；外边两条线的最小缺口已超预算（矩形离上、右边界远时
  这一部分的模型与矩形位置无关，模型的文本逐项相同才用事先算好的最小值）；两部分各自的最小缺口下界相加超预算。
2026-11-28 实际跑的先后：先全部用「整个模型」（单线程、限 600 秒）判出 30,387 个；剩下的加了后三种判法重跑。
"""
import sys, math, json, itertools, time
from fractions import Fraction as Fr

# ---------------- 标量 ----------------
LOW = {'粉碎': 68, '精炼': 51, '研磨': 32, '塑形': 6, '配件': 6, '种植': 32, '采种': 16, '封装': 3, '灌装': 3}
CELLS = {'粉碎': 9, '精炼': 9, '配件': 9, '塑形': 9, '种植': 25, '采种': 25, '研磨': 24, '封装': 24, '灌装': 24}
OCC = sum(LOW[k] * CELLS[k] for k in LOW)          # 3291
FIXED = OCC + 46 * 3 + 81                          # 机器、46 个取货口、核心
CONST = 70 * 70 - FIXED                            # T+F = CONST − A − 4P − E


def omega(n):
    f1 = max(Fr(0), Fr(379 - 8 * n['研磨'], 2))
    f2 = max(0, 22 - 2 * n['塑形'])
    f3 = {3: 24, 4: 18, 5: 10, 6: 6, 7: 2}.get(n['封装'], 0)
    f4 = {3: 14, 4: 6, 5: 2}.get(n['灌装'], 0)
    return f1 + f2 + f3 + f4


def delta(extra, boxes=0):
    n = dict(LOW)
    E = 9 * boxes
    for k, v in extra.items():
        n[k] += v
        E += CELLS[k] * v
    return 4 * E + math.ceil(omega(n)) - 110


def jmax(P):
    return min(P, (23 * P - 217) // 10, (54 * P - 520) // 25)


RHS = 4 * CONST - 619 - 273 - 110                  # 4558


def budget(A, P, D):
    """X0+Y0+h+σ ≤ budget（K 取到 2·jmax(P)）。"""
    return RHS - 4 * A - 16 * P - D + 2 * jmax(P)


def dims(A):
    return [(w, A // w) for w in range(6, int(math.isqrt(A)) + 1) if A % w == 0 and A // w <= 66]


def scalar_max(D):
    best = 0
    for P in range(10, 40):
        if jmax(P) < 0:
            continue
        best = max(best, (RHS - 16 * P - D + 2 * jmax(P)) // 4)
    return best


# 各配置：名字 → (Δ, 自由 3×3 块数, 自由 5×5 块数, 要排除的面积下限(不含), 另外要查的 (面积, 桩数列表, 预算上限))
CONFIGS = {
    '下限无箱': dict(D=0, f3=0, f5=0, claim=1092, extra=[(1092, 11, None), (1092, 12, None), (1092, 10, 21)]),
    '塑形七台在产': dict(D=34, f3=0, f5=0, claim=1083, extra=[]),
    '一块自由小块': dict(D=36, f3=1, f5=0, claim=1083, extra=[]),
    '箱加小机': dict(D=70, f3=2, f5=0, claim=1075, extra=[]),
    '粉碎采种各加一': dict(D=136, f3=1, f5=1, claim=1060, extra=[(1060, 11, None), (1060, 12, None)]),
}


def tasks():
    out = []
    for name, c in CONFIGS.items():
        D = c['D']
        for A in range(c['claim'] + 1, scalar_max(D) + 1):
            for (W, H) in dims(A):
                for P in range(10, 40):
                    if jmax(P) < 0 or budget(A, P, D) < 0:
                        continue
                    for a in range(4, 70 - W + 1):
                        for b in range(4, 70 - H + 1):
                            out.append(dict(cfg=name, A=A, W=W, H=H, P=P, a=a, b=b, cap=None))
        for (A, P, cap) in c['extra']:
            if budget(A, P, D) < 0:
                continue
            for (W, H) in dims(A):
                for a in range(4, 70 - W + 1):
                    for b in range(4, 70 - H + 1):
                        out.append(dict(cfg=name, A=A, W=W, H=H, P=P, a=a, b=b, cap=cap))
    return out


def kmax_all():
    """47 种边带排布下，供电桩最多能占多少个内带格（第 1 列 ∪ 第 1 行），桩不压 46 个矿石格。"""
    from ortools.sat.python import cp_model
    res = []
    arr = [(0, d) for d in range(3, 70, 3)] + [(d, 0) for d in range(3, 70, 3)] + [(0, 0)]
    for (dl, db) in arr:
        # dl：左带空格离角的距离；db：下带空格离角的距离。(0,0) 表示角格本身空着。
        ore = set()
        ys = list(range(1, dl - 1, 3)) + list(range(dl + 2, 69, 3)) if dl > 0 else list(range(2, 69, 3))
        xs = list(range(1, db - 1, 3)) + list(range(db + 2, 69, 3)) if db > 0 else list(range(2, 69, 3))
        if dl == 0 and db > 0:      # 角格归下带的取货口，左带的口从第 1 格排起
            ys = list(range(2, 69, 3))
        if db == 0 and dl > 0:
            xs = list(range(2, 69, 3))
        assert len(xs) == 23 and len(ys) == 23, (dl, db, len(xs), len(ys))
        ore = {(1, y) for y in ys} | {(x, 1) for x in xs}
        d = max(dl, db)
        h = 9 if d in (0, 69) else 2 if d in (3, 66) else 0
        m = cp_model.CpModel()
        cover = {}
        vs = []
        for x in range(1, 69):
            for y in range(1, 69):
                if x != 1 and y != 1:
                    continue
                body = [(x, y), (x + 1, y), (x, y + 1), (x + 1, y + 1)]
                if any(c in ore for c in body):
                    continue
                v = m.NewBoolVar('')
                vs.append(v)
                for c in body:
                    cover.setdefault(c, []).append(v)
        obj = []
        for c, lst in cover.items():
            m.AddAtMostOne(lst)
            if c[0] == 1 or c[1] == 1:
                obj.append(sum(lst))
        m.Maximize(sum(obj))
        s = cp_model.CpSolver()
        s.parameters.num_workers = 4
        assert s.Solve(m) == cp_model.OPTIMAL
        res.append((dl, db, h, int(s.ObjectiveValue())))
    return res


# ---------------- 周边联合模型 ----------------
SIDE = (13, 14, 14, 17, 18, 19, 22)                # 侧旁供电：与矩形相隔 g=0…6 时的上限


def pylon_cap(px, py, Q):
    """供电桩（左下角 (px,py)）最多为几台在产机器供电：供电下限、侧旁供电、剩余供电格组界三条取最小。"""
    a, b, W, H = Q
    t = (px == 1) + (px == 68) + (py == 1) + (py == 68)
    cap = 23 if t == 0 else 13 if t == 1 else 8
    cx0, cx1, cy0, cy1 = px - 5, px + 6, py - 5, py + 6        # 供电范围
    if px + 1 < a and cy0 >= b and cy1 <= b + H - 1:
        g = a - px - 2
        if 0 <= g <= 6: cap = min(cap, SIDE[g])
    if px > a + W - 1 and cy0 >= b and cy1 <= b + H - 1:
        g = px - (a + W)
        if 0 <= g <= 6: cap = min(cap, SIDE[g])
    if py + 1 < b and cx0 >= a and cx1 <= a + W - 1:
        g = b - py - 2
        if 0 <= g <= 6: cap = min(cap, SIDE[g])
    if py > b + H - 1 and cx0 >= a and cx1 <= a + W - 1:
        g = py - (b + H)
        if 0 <= g <= 6: cap = min(cap, SIDE[g])
    # 剩余供电格组界：与供电范围相交、在 [1,69]² 内、避开矩形和桩身的 3×3 小块，按左下角每三格分组
    blocks = []
    for i in range(max(1, px - 7), min(67, px + 6) + 1):
        for jj in range(max(1, py - 7), min(67, py + 6) + 1):
            if i <= a + W - 1 and i + 2 >= a and jj <= b + H - 1 and jj + 2 >= b:
                continue
            if i <= px + 1 and i + 2 >= px and jj <= py + 1 and jj + 2 >= py:
                continue
            blocks.append((i, jj))
    for s in range(3):
        for tt in range(3):
            cap = min(cap, len({((i + s) // 3, (jj + tt) // 3) for (i, jj) in blocks}))
    return cap


def build(Q, P, D, f3, f5, cap_budget=None, part=None, only_decide=False):
    """part=None：整个模型，带预算约束。part='X'：只数第 69 列、第 69 行上的格；part='Y'：只数矩形外一圈的格。
    分开数时不加预算约束，由调用的人各自求最小值再相加（总缺口 = 两部分之和，各部分都可以用全部桩、核心和自由块，所以相加只会偏小）。"""
    from ortools.sat.python import cp_model
    a, b, W, H = Q
    A = W * H

    def inQ(x, y): return a <= x < a + W and b <= y < b + H
    def ok(x, y): return 1 <= x <= 69 and 1 <= y <= 69 and not inQ(x, y)      # 能放运输单位、能放机身的格

    mult = {}
    if part in (None, 'X'):
        for y in range(1, 70):
            if not inQ(69, y): mult[(69, y)] = mult.get((69, y), 0) + 1
        for x in range(1, 70):
            if not inQ(x, 69): mult[(x, 69)] = mult.get((x, 69), 0) + 1
    if part in (None, 'Y'):
        for y in range(b, b + H):
            for x in (a - 1, a + W):
                if 0 <= x <= 69: mult[(x, y)] = mult.get((x, y), 0) + 1
        for x in range(a, a + W):
            for y in (b - 1, b + H):
                if 0 <= y <= 69: mult[(x, y)] = mult.get((x, y), 0) + 1
    assert all(ok(*c) for c in mult), [c for c in mult if not ok(*c)]

    m = cp_model.CpModel()
    cover = {}                      # 格 → 盖住它的候选
    need = []                       # (候选, 邻格表, 至少要空几格)
    kinds = {'桩': [], '核心': [], 'F3': [], 'F5': []}
    jfar, jall, deficit = [], [], []

    def add(x0, y0, w, h):
        cells = [(x, y) for x in range(x0, x0 + w) for y in range(y0, y0 + h)]
        if not all(ok(*c) for c in cells): return None
        if not any(c in mult for c in cells): return None
        return cells

    def place(cells):
        v = m.NewBoolVar('')
        for c in cells: cover.setdefault(c, []).append(v)
        return v

    xs = range(1, 70)
    for (w, h, axes) in ((3, 3, 'HV'), (5, 5, 'HV'), (4, 6, 'H'), (6, 4, 'V')):
        for x0 in xs:
            for y0 in xs:
                cells = add(x0, y0, w, h)
                if cells is None: continue
                for ax in axes:
                    if ax == 'H':
                        e1 = [(x0 - 1, y) for y in range(y0, y0 + h)]
                        e2 = [(x0 + w, y) for y in range(y0, y0 + h)]
                    else:
                        e1 = [(x, y0 - 1) for x in range(x0, x0 + w)]
                        e2 = [(x, y0 + h) for x in range(x0, x0 + w)]
                    e1 = [c for c in e1 if ok(*c)]
                    e2 = [c for c in e2 if ok(*c)]
                    if not e1 or not e2: continue
                    v = place(cells)
                    need.append((v, e1, 1)); need.append((v, e2, 1))
    for x0 in xs:
        for y0 in xs:
            cells = add(x0, y0, 9, 9)
            if cells is None: continue
            for ax in 'HV':
                if ax == 'H':
                    nb = [(x0 - 1, y0 + o) for o in (1, 4, 7)] + [(x0 + 9, y0 + o) for o in (1, 4, 7)]
                else:
                    nb = [(x0 + o, y0 - 1) for o in (1, 4, 7)] + [(x0 + o, y0 + 9) for o in (1, 4, 7)]
                if not all(ok(*c) for c in nb): continue
                v = place(cells)
                kinds['核心'].append(v)
                for c in nb: need.append((v, [c], 1))
    for x0 in xs:
        for y0 in xs:
            cells = add(x0, y0, 2, 2)
            if cells is None: continue
            v = place(cells)
            kinds['桩'].append(v)
            c = pylon_cap(x0, y0, Q)
            if c < 23: deficit.append((23 - c, v))
            edge = (x0 == 1 or x0 == 68 or y0 == 1 or y0 == 68)
            if edge:
                jall.append(v)
                if not (x0 == 1 or y0 == 1): jfar.append(v)
    for (w, key, n) in ((3, 'F3', f3), (5, 'F5', f5)):
        if n == 0: continue
        for x0 in xs:
            for y0 in xs:
                cells = add(x0, y0, w, w)
                if cells is None: continue
                kinds[key].append(place(cells))

    occ = {}
    for c, lst in cover.items():
        if len(lst) > 1: m.AddAtMostOne(lst)
        occ[c] = lst
    for (v, nb, k) in need:
        # 选了 v，邻格里至少 k 格没被选中的机身盖住
        terms = [u for c in nb for u in occ.get(c, [])]
        m.Add(v + sum(terms) <= len(nb) - k + 1) if terms else None
    m.Add(sum(kinds['桩']) <= P)
    m.Add(sum(kinds['核心']) <= 1)
    if kinds['F3']: m.Add(sum(kinds['F3']) <= f3)
    if kinds['F5']: m.Add(sum(kinds['F5']) <= f5)
    jm = jmax(P)
    m.Add(sum(jall) <= jm)
    m.Add(sum(k * v for (k, v) in deficit) <= 23 * P - 217)
    gaps = sum(mult[c] for c in mult) - sum(mult[c] * u for c in mult for u in occ.get(c, []))
    B = RHS - 4 * A - 16 * P - D + 2 * jm
    if cap_budget is not None: B = min(B, cap_budget)
    if part is None:
        m.Add(gaps + 2 * sum(jfar) <= B)
        return m, B, gaps
    cost = gaps + 2 * sum(jfar) if part == 'X' else gaps
    if only_decide:
        m.Add(cost <= B)             # 只这一部分的缺口就超预算，整个也就超
    else:
        m.Minimize(cost)
    return m, B, cost


FAR = (4, 4, 6, 6)      # 一块离上、右边界很远的矩形，用来算「外边两条线」这一部分与矩形位置无关时的最小缺口
XREF = None             # {配置|桩数: {'hash': 模型的指纹, 'lb': 最小缺口的下界}}，由「外线」命令算好存成文件


def model_hash(m):
    import hashlib
    return hashlib.sha256(str(m.Proto()).encode()).hexdigest()      # 模型的文本写法：变量、约束、目标逐项相同才相同


def x_reference(cfg, P, workers=20, limit=600.0):
    from ortools.sat.python import cp_model
    c = CONFIGS[cfg]
    m, _, _ = build(FAR, P, c['D'], c['f3'], c['f5'], None, 'X', False)
    s = cp_model.CpSolver()
    s.parameters.num_workers = workers
    s.parameters.max_time_in_seconds = limit
    st = s.Solve(m)
    return dict(hash=model_hash(m), lb=math.ceil(s.BestObjectiveBound() - 1e-6), status=s.StatusName(st),
                best=int(s.ObjectiveValue()) if st in (cp_model.OPTIMAL, cp_model.FEASIBLE) else None)


def decide(t, limit=600.0, want_solution=False, quick=10.0):
    from ortools.sat.python import cp_model
    global XREF
    c = CONFIGS[t['cfg']]
    Q = (t['a'], t['b'], t['W'], t['H'])
    t0 = time.time()
    if quick:
        # 一、矩形离上、右边界远的时候，「外边两条线」这一部分的模型和矩形在哪无关（指纹逐字节相同才算），
        #     它的最小缺口事先算好；单这一部分就超预算的，整个也就超。
        if XREF is None:
            try:
                XREF = json.load(open(__file__.rsplit('/', 1)[0] + '/外线.json', encoding='utf-8'))
            except FileNotFoundError:
                XREF = {}
        ref = XREF.get('%s|%d' % (t['cfg'], t['P']))
        if ref is not None:
            m, B, _ = build(Q, t['P'], c['D'], c['f3'], c['f5'], t.get('cap'), 'X', False)
            if model_hash(m) == ref['hash'] and ref['lb'] > B:
                return dict(t, B=B, res='无解', how='外边两条线的最小缺口至少 %d，已超预算' % ref['lb'],
                            sec=round(time.time() - t0, 2))
        # 二、只数矩形一圈，缺口就已经超预算的，整个模型不用解
        m, B, _ = build(Q, t['P'], c['D'], c['f3'], c['f5'], t.get('cap'), 'Y', True)
        s = cp_model.CpSolver()
        s.parameters.num_workers = 1
        s.parameters.max_time_in_seconds = quick
        if s.Solve(m) == cp_model.INFEASIBLE:
            return dict(t, B=B, res='无解', how='只数矩形一圈就超预算', sec=round(time.time() - t0, 2))
    m, B, gaps = build((t['a'], t['b'], t['W'], t['H']), t['P'], c['D'], c['f3'], c['f5'], t.get('cap'))
    if not limit:
        return dict(t, B=B, res='未决', how='便宜的两步没判出来', sec=round(time.time() - t0, 2))
    s = cp_model.CpSolver()
    s.parameters.num_workers = 1
    s.parameters.max_time_in_seconds = limit
    st = s.Solve(m)
    name = {cp_model.INFEASIBLE: '无解', cp_model.OPTIMAL: '有解', cp_model.FEASIBLE: '有解'}.get(st, '未决')
    return dict(t, B=B, res=name, how='整个模型', sec=round(time.time() - t0, 2))


def decide_split(t, limit=1200.0, workers=8):
    """整个模型限时内没判出来时用：外边两条线、矩形一圈各自求最小缺口的下界，相加超过预算即无解。"""
    from ortools.sat.python import cp_model
    c = CONFIGS[t['cfg']]
    lbs = []
    B = None
    for part in 'XY':
        m, B, cost = build((t['a'], t['b'], t['W'], t['H']), t['P'], c['D'], c['f3'], c['f5'], t.get('cap'), part)
        s = cp_model.CpSolver()
        s.parameters.num_workers = workers
        s.parameters.max_time_in_seconds = limit
        st = s.Solve(m)
        if st == cp_model.INFEASIBLE:
            return dict(t, B=B, res='无解', how='分两部分：%s 部分本身无解' % part)
        lbs.append(math.ceil(s.BestObjectiveBound() - 1e-6))
    return dict(t, B=B, res='无解' if sum(lbs) > B else '未决', how='分两部分下界 %d+%d' % tuple(lbs))


def decide_hard(t, workers=8, limit=900.0):
    """难判的位置用：每一步都多线程。先看外边两条线的最小缺口，再加上矩形一圈的最小缺口，最后才解整个模型。"""
    from ortools.sat.python import cp_model
    c = CONFIGS[t['cfg']]
    Q = (t['a'], t['b'], t['W'], t['H'])
    t0 = time.time()

    def solve(m, lim):
        s = cp_model.CpSolver()
        s.parameters.num_workers = workers
        s.parameters.max_time_in_seconds = lim
        return s, s.Solve(m)

    lbs = []
    for part in 'XY':
        m, B, _ = build(Q, t['P'], c['D'], c['f3'], c['f5'], t.get('cap'), part, False)
        s, st = solve(m, 120.0)
        lbs.append(max(0, math.ceil(s.BestObjectiveBound() - 1e-6)))
        if sum(lbs) > B:
            return dict(t, B=B, res='无解', how='分两部分的最小缺口下界 %s 相加超预算' % '+'.join(map(str, lbs)),
                        sec=round(time.time() - t0, 2))
    m, B, _ = build(Q, t['P'], c['D'], c['f3'], c['f5'], t.get('cap'))
    s, st = solve(m, limit)
    name = {cp_model.INFEASIBLE: '无解', cp_model.OPTIMAL: '有解', cp_model.FEASIBLE: '有解'}.get(st, '未决')
    return dict(t, B=B, res=name, how='整个模型（多线程），两部分下界 %s' % '+'.join(map(str, lbs)), sec=round(time.time() - t0, 2))


def _work_hard(t):
    try:
        r = decide(t, limit=30.0)         # 先走便宜的几步（外线指纹、只数矩形一圈、整个模型限 30 秒）
        if r['res'] == '无解':
            return r
        return decide_hard(t)
    except Exception as e:
        return dict(t, res='出错', err=repr(e))


def _work(t):
    try:
        return decide(t)
    except Exception as e:           # 出错照实记下，不当成无解
        return dict(t, res='出错', err=repr(e))


def main():
    cmd = sys.argv[1]
    if cmd == '标量':
        print('占地', OCC, FIXED, CONST, 'RHS', RHS, 'Ω', omega(LOW))
        print('j(P)', {P: jmax(P) for P in range(10, 15)})
        one = {k: delta({k: 1}) for k in LOW}
        print('单加一台的 Δ', one, '单箱', delta({}, 1))
        # 各类组合的最小 Δ：每种机型加 0…3 台、箱 0…3 个，穷举
        names = list(LOW)
        mins = {}
        for combo in itertools.product(range(4), repeat=len(names) + 1):
            ex = {names[i]: combo[i] for i in range(len(names))}
            bx = combo[-1]
            tot = sum(combo)
            if tot == 0: continue
            d = delta(ex, bx)
            big = any(ex[k] for k in ('种植', '采种', '研磨', '封装', '灌装'))
            keys = ['任意'] + (['两件以上'] if tot >= 2 else []) + (['三件以上'] if tot >= 3 else []) \
                + (['含中大机'] if big else []) + (['箱加机'] if bx and tot > bx else []) \
                + (['箱加中大机'] if bx and big else [])
            for k in keys: mins[k] = min(mins.get(k, 10 ** 9), d)
        print('最小 Δ', mins)
        print('粉碎+采种', delta({'粉碎': 1, '采种': 1}), '箱+塑形', delta({'塑形': 1}, 1), '箱+粉碎', delta({'粉碎': 1}, 1))
        for name, c in CONFIGS.items():
            D = c['D']; top = scalar_max(D)
            print(name, 'Δ', D, '标量上界', top)
            for A in range(top, c['claim'] - 1, -1):
                ps = [(P, budget(A, P, D)) for P in range(10, 40) if jmax(P) >= 0 and budget(A, P, D) >= 0]
                print('   ', A, dims(A), '桩数:预算', ps)
        for k, v in sorted(mins.items()):
            print('  类别', k, '最小 Δ', v, '→ 面积至多', scalar_max(v))
        # 无桥
        visits = Fr(6113, 20)
        nb1 = 1 + math.ceil(visits + 8); nb2 = 1 + math.ceil(visits)
        print('无桥：无箱 T+F ≥', nb1, 'A ≤', CONST - 40 - nb1, dims(CONST - 40 - nb1), '上一个', dims(CONST - 40 - nb1 + 1))
        print('无桥：有箱 T+F ≥', nb2, 'A ≤', CONST - 40 - 9 - nb2, dims(CONST - 40 - 9 - nb2), '上一个', dims(CONST - 40 - 9 - nb2 + 1))
        ks = kmax_all()
        from collections import Counter
        print('Kmax (h, Kmax) 计数', sorted(Counter((h, k) for (_, _, h, k) in ks).items()))
        mn = min(h - k for (_, _, h, k) in ks)
        need = math.ceil(Fr(1002 + mn, 4))
        print('min(h−K)', mn, 'T+F+E ≥', need, 'A+4P ≤', CONST - need)
        print('任务数', len(tasks()))
    elif cmd == '任务':
        for t in tasks(): print(json.dumps(t, ensure_ascii=False))
    elif cmd == '判定':
        from multiprocessing import Pool
        ts = [json.loads(l) for l in open(sys.argv[2], encoding='utf-8')]
        done = set()
        try:
            for l in open(sys.argv[3], encoding='utf-8'):
                r = json.loads(l); done.add((r['cfg'], r['A'], r['W'], r['H'], r['P'], r['a'], r['b'], r.get('cap')))
        except FileNotFoundError:
            pass
        ts = [t for t in ts if (t['cfg'], t['A'], t['W'], t['H'], t['P'], t['a'], t['b'], t.get('cap')) not in done]
        n = int(sys.argv[4]) if len(sys.argv) > 4 else 8
        hard = len(sys.argv) > 5 and sys.argv[5] == '难'
        with Pool(n) as pool, open(sys.argv[3], 'a', encoding='utf-8') as f:
            for r in pool.imap_unordered(_work_hard if hard else _work, ts, chunksize=1 if hard else 4):
                f.write(json.dumps(r, ensure_ascii=False) + '\n'); f.flush()
    elif cmd == '外线':
        out = {}
        for name in CONFIGS:
            for P in (10, 11, 12):
                out['%s|%d' % (name, P)] = x_reference(name, P)
                print(name, P, out['%s|%d' % (name, P)], flush=True)
        json.dump(out, open(__file__.rsplit('/', 1)[0] + '/外线.json', 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
    elif cmd == '补判':
        rs = [json.loads(l) for l in open(sys.argv[2], encoding='utf-8')]
        with open(sys.argv[3], 'a', encoding='utf-8') as f:
            for r in rs:
                if r['res'] == '无解': continue
                t = {k: r[k] for k in ('cfg', 'A', 'W', 'H', 'P', 'a', 'b', 'cap')}
                q = decide_split(t)
                print(q, flush=True)
                f.write(json.dumps(q, ensure_ascii=False) + '\n'); f.flush()
    elif cmd == '汇总':
        from collections import Counter
        rs = [json.loads(l) for l in open(sys.argv[2], encoding='utf-8')]
        cnt = Counter((r['cfg'], r['A'], '%dx%d' % (r['W'], r['H']), r['P'], r.get('cap'), r['res']) for r in rs)
        for k, v in sorted(cnt.items(), key=lambda kv: (kv[0][0], -kv[0][1], kv[0][2], kv[0][3], str(kv[0][4]))): print(k, v)
        for r in rs:
            if r['res'] != '无解': print('非无解', r)
        print('总数', len(rs), '最长用时', max(r.get('sec', 0) for r in rs))
    elif cmd == '见证':
        from ortools.sat.python import cp_model
        cases = [('下限无箱', 1092, 21, 52, 10, 49, 18), ('下限无箱', 1092, 26, 42, 10, 44, 28), ('下限无箱', 1092, 28, 39, 10, 42, 31),
                 ('一块自由小块', 1083, 19, 57, 10, 51, 13), ('箱加小机', 1075, 25, 43, 10, 45, 27), ('粉碎采种各加一', 1060, 20, 53, 10, 50, 17)]
        for (cfg, A, W, H, P, a, b) in cases:
            for (w, h, x, y) in ((W, H, a, b), (H, W, b, a)):
                r = decide(dict(cfg=cfg, A=A, W=w, H=h, P=P, a=x, b=y, cap=None), quick=0)
                print(cfg, A, '%dx%d' % (w, h), (x, y), '预算', r['B'], r['res'])
        # 1085 的角位：多一台塑形机按安装台数记权（Δ=34）、机身当自由块时预算 24，放宽后有解；另两种情形在任务表里，都无解
        for Q in ((39, 35, 31, 35), (35, 39, 35, 31)):
            m, B, _ = build(Q, 10, 34, 1, 0)
            s = cp_model.CpSolver(); s.parameters.num_workers = 8; s.parameters.max_time_in_seconds = 600
            print('1085 角位', Q, 'Δ=34、一块自由小块，预算', B, s.StatusName(s.Solve(m)))
    elif cmd == '单点':
        cfg, A, W, H, P, a, b = sys.argv[2], *map(int, sys.argv[3:9])
        cap = int(sys.argv[9]) if len(sys.argv) > 9 else None
        assert W * H == A
        print(decide(dict(cfg=cfg, A=A, W=W, H=H, P=P, a=a, b=b, cap=cap)))


if __name__ == '__main__':
    main()
