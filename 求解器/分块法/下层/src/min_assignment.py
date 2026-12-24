def min_cost_bipartite_assign(cost_matrix: list[list[float]]) -> list[int] | None:
    """精确求解 K 条边到 N 个候选槽位 (K <= N) 的最小总代价单射指派（最短增广路 Hungarian 算法）。"""
    n_rows = len(cost_matrix)
    if n_rows == 0:
        return []
    n_cols = len(cost_matrix[0])
    if n_rows > n_cols:
        return None

    max_finite = max(
        (abs(float(v)) for row in cost_matrix for v in row),
        default=1.0,
    )
    inf = (max_finite + 1.0) * float(n_rows + n_cols + 4)
    infeasible_cut = max_finite * float(n_rows + 1) + 1.0

    u = [0.0] * (n_rows + 1)
    v = [0.0] * (n_cols + 1)
    p = [0] * (n_cols + 1)
    way = [0] * (n_cols + 1)

    for i in range(1, n_rows + 1):
        p[0] = i
        j0 = 0
        minv = [inf] * (n_cols + 1)
        used = [False] * (n_cols + 1)
        while True:
            used[j0] = True
            i0 = p[j0]
            delta = inf
            j1 = 0
            row_costs = cost_matrix[i0 - 1]
            for j in range(1, n_cols + 1):
                if not used[j]:
                    cur = float(row_costs[j - 1]) - u[i0] - v[j]
                    if cur < minv[j]:
                        minv[j] = cur
                        way[j] = j0
                    if minv[j] < delta:
                        delta = minv[j]
                        j1 = j
            if delta >= infeasible_cut:
                return None
            for j in range(n_cols + 1):
                if used[j]:
                    u[p[j]] += delta
                    v[j] -= delta
                else:
                    minv[j] -= delta
            j0 = j1
            if p[j0] == 0:
                break
        while True:
            j1 = way[j0]
            p[j0] = p[j1]
            j0 = j1
            if j0 == 0:
                break

    ans = [-1] * n_rows
    for j in range(1, n_cols + 1):
        if p[j] > 0:
            ans[p[j] - 1] = j - 1
    if any(c < 0 for c in ans):
        return None
    return ans
