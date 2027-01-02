"""C16 第 6 节顺带说：不要求口前留空时，单桩最多 24 台、最多 56 权。脚本里没有这一问，这里补核。机器碰到桩的 12×12 范围，互不重叠，不压桩。"""
from collections import defaultdict; from ortools.sat.python import cp_model as cp
def ask(sh, obj, least=None):
    m = cp.CpModel(); at = defaultdict(list); u = []
    for w, h, t in sh:
        for x in range(-4 - w, 7):
            for y in range(-4 - h, 7):
                if x < 2 and 0 < x + w and y < 2 and 0 < y + h: continue
                v = m.new_bool_var(""); u.append((v, t, w * h)); [at[x + i, y + j].append(v) for i in range(w) for j in range(h)]
    for vs in at.values(): m.add_at_most_one(vs)
    m.maximize(sum(v * (1 if obj == "台" else t if obj == "权" else a) for v, t, a in u)); s = cp.CpSolver(); s.parameters.num_workers, s.parameters.max_time_in_seconds = 8, 300; st = s.solve(m); return s.status_name(st), round(s.objective_value), round(s.best_objective_bound)
A = [(3, 3, 2), (5, 5, 3), (6, 4, 3), (4, 6, 3)]
print("全部机型 台", ask(A, "台")); print("全部机型 权", ask(A, "权")); print("只有 5×5 台", ask([(5, 5, 3)], "台")); print("只有 6×4 台", ask([(6, 4, 3), (4, 6, 3)], "台"))
