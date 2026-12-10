"""试箱逐面先构造总线，可沿法向引出并沿切向展宽，检查真实外桩。"""
from fixture_retry import joint_anchors
from seal import compact_fixture
from common_u import SIDES, bounded, edge, step, rect_cells, FixtureFailure


def cap_faces(p, pins, direct, poles=()):
    frame = p["框"]
    occupied = {c for x,y in poles for c in rect_cells((x,y,2,2))}
    parts = [dict(种类=["供电桩"], 位置=list(pos), 名=f"邻桩{pos[0]},{pos[1]}") for pos in poles]
    tails = {}
    for d, side in enumerate(SIDES):
        rows = [dict(r, 货="零步试箱", 速=20) for r in pins if r["边"] == side]
        if not rows:
            continue
        depth = (frame[1], 70-frame[0]-frame[2], 70-frame[1]-frame[3], frame[0])[d]
        if depth < 1:
            raise FixtureFailure("试箱引出越过场界")
        axis = d%2
        def layout(pad, offset):
            f = list(frame)
            lo = max(0, f[axis]-pad)
            hi = min(70, f[axis]+f[axis+2]+pad)
            f[axis], f[axis+2] = lo, hi-lo
            f[1-axis] += offset * (-1 if d in (0,3) else 1)
            group = [dict(r, 格=r["位置"][axis]-lo) for r in rows]
            return f, group
        def install(option, offset):
            if not option:
                return False
            pieces, paths = option
            pieces, paths = list(pieces), dict(paths)
            for r in rows:
                stem = [tuple(r["位置"])]
                for _ in range(offset):
                    stem.append(step(stem[-1],d))
                    forward = d if r["向"] == "出" else (d+2)%4
                    pieces.append(dict(种类=["传送带",SIDES[(forward+2)%4],SIDES[forward]],
                                       位置=list(stem[-1])))
                tail = paths[r["线"]]
                assert stem[-1] == tuple(tail[0])
                paths[r["线"]] = stem[:-1] + tail
            used = set()
            for u in pieces:
                k = 3 if u["种类"][0] == "协议储存箱" else 1
                cells = set(rect_cells((*u["位置"],k,k)))
                if cells & (occupied | used) or any(min(c)<0 or max(c)>=70 for c in cells):
                    return False
                used.update(cells)
            occupied.update(used)
            parts.extend(pieces)
            tails.update(paths)
            return True
        done = False
        for offset in range(min(5, depth-2)):
            for pad in (0, 3, 7):
                f, group = layout(pad, offset)
                if install(joint_anchors(f, side, group), offset):
                    done = True
                    break
            if done:
                break
        if not done:
            for pad in (0,3,7):
                f, group = layout(pad, 0)
                try:
                    option = bounded(compact_fixture, 0.22)(f,side,group,occupied,direct)
                except FixtureFailure:
                    continue
                if install(option, 0):
                    done = True
                    break
        if not done:
            raise FixtureFailure(f"{side} 面试箱未封通")
    return parts, tails
