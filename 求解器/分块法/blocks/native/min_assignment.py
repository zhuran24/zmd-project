"""同尺寸机身与初排槽位间的最小费用指派，按列号打破平局。"""

from math import inf


def _augment(costs, row, owner, u, v):
    """从新加入的行出发，找一条到空列的最短增广路。下标 0 是哨兵。"""
    owner[0] = row
    previous = [0] * len(owner)
    distance = [inf] * len(owner)
    visited = [False] * len(owner)
    column = 0
    while owner[column]:
        visited[column] = True
        i = owner[column]
        delta, nearest = inf, 0
        for j, cost in enumerate(costs[i - 1], 1):
            if visited[j]:
                continue
            reduced = cost - u[i] - v[j]
            if reduced < distance[j]:
                distance[j], previous[j] = reduced, column
            if distance[j] < delta:
                delta, nearest = distance[j], j
        if nearest == 0:
            return False
        for j, seen in enumerate(visited):
            if seen:
                u[owner[j]] += delta
                v[j] -= delta
            else:
                distance[j] -= delta
        column = nearest
    while column:
        owner[column] = owner[previous[column]]
        column = previous[column]
    return True


def min_cost_bipartite_assign(costs: list[list[float]]) -> list[int] | None:
    """匈牙利算法。返回每个机身占用的槽号，槽不足或无完整匹配时返回 None。"""
    if not costs:
        return []
    n, m = len(costs), len(costs[0])
    if n > m:
        return None
    u, v = [0.0] * (n + 1), [0.0] * (m + 1)
    owner = [0] * (m + 1)
    for row in range(1, n + 1):
        if not _augment(costs, row, owner, u, v):
            return None
    assignment = [-1] * n
    for column, row in enumerate(owner[1:]):
        if row:
            assignment[row - 1] = column
    return assignment
