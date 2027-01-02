"""自检用：前几条是已经证过的，应当零违反；后几条故意写错，应当被真图打中。"""
from collections import Counter
from math import ceil
TALL = {"粉碎机": (3, 3), "精炼炉": (3, 3), "配件机": (3, 3), "塑形机": (3, 3), "采种机": (5, 5), "种植机": (5, 5), "研磨机": (6, 4), "封装机": (6, 4), "灌装机": (6, 4)}
def 式(k):
    use = Counter((t.边, t.格, t.向) for t in k.过 if t.速); many = Counter((a, b) for a, b, _ in {(t.边, t.格, t.向) for t in k.过 if t.速})
    amount = Counter()
    for t in k.过: amount[t.边, t.格, t.向] += t.速
    row = []
    for y in range(k.H): row.append(k.W - sum(m.w for m in k.机 if m.y <= y < m.y + m.h))
    net = Counter()
    for t in k.过: net[t.边] += 1 if t.速 else 0
    return {
        "对 机身加运输加桩不超过面积": k.面积 - k.机格 - len(k.运) - len(k.桩格) - sum(max(0, min(f.x + f.w, k.W) - max(f.x, 0)) * max(0, min(f.y + f.h, k.H) - max(f.y, 0)) for f in k.定),
        "对 一格边一个方向每 tick 至多 1 件": 20 - max(amount.values(), default=0),
        "错 一格边一个方向至多一种货（混带能走几种）": 1 - max(use.values(), default=0),
        "对 自供的块每 23 台至少一桩": 23 * len(k.内桩) - len(k.机) if k.自供 and k.机 else None,
        "对 有机器的窗口前格": len(k.运) + sum(t.里 == "机" for t in k.过) - len(k.机) if k.机 else None,
        "错 一格边至多一条带（桥能一进一出）": 1 - max(many.values(), default=0),
        "错 每行至少空一格": min(row) - 1 if k.机 else None,
        "错 自供的块每 12 台至少一桩": 12 * len(k.内桩) - len(k.机) if k.自供 and k.机 else None,
    }

def 合同式(c):
    """自检：对的面积账；和一条拍脑袋的“每台至少 3 格空地”。"""
    return {"对 机身不超过面积": c.面积 - c.机格, "错 每台 3 格": c.面积 - c.机格 - 3 * c.台}
