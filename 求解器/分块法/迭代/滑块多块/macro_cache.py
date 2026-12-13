"""从可追溯的定稿叶与分法重建大区，独立重封验收后发布。"""
from collections import defaultdict, deque
from tempfile import TemporaryDirectory
from pathlib import Path
from common_u import RUN, digest, read, output, accepted_segments, walls
from fast_positive import candidate
from physical_u import certify_leaf, assemble_real, FAILED
from witnesses import translate, local_contract


def section(s):
    return s["side"], s["io"], s["item"], s["rate"], s["n"], tuple(sorted(s["slots"]))


def relative(q, seg):
    return digest(local_contract(q))


class MacroCache:
    def __init__(self):
        self.exact = {}
        self.relative = defaultdict(list)
    def lookup(self, q, seg):
        if digest([q, seg]) in self.exact:
            return "精确"
        key = relative(q,seg)
        if self.relative.get(key):
            return "平移"
        return None

    def save(self, q, seg, state):
        if not state["joined"]:
            raise ValueError("入库需要完整大区")
        self.exact[digest([q, seg])] = state
        key = relative(q, seg)
        if key and all(v[2]["path"] != state["path"] for v in self.relative[key]):
            self.relative[key].append((q, seg, state))

    def fetch(self, q, seg, dest, donors=()):
        exact = self.exact.get(digest([q, seg]))
        if exact and set(map(tuple,exact.get("donors", ()))) <= set(donors):
            return exact, "精确"
        key = relative(q, seg)
        for old, outer, state in tuple(self.relative.get(key, ())):
            dx,dy = (a-b for a,b in zip(q["框"][:2], old["框"][:2]))
            needed = {(x+dx,y+dy) for x,y in state.get("donors", ())}
            if not needed <= set(donors):
                continue
            try:
                moved = self.move(q, seg, old, outer, state, dest, needed)
            except FAILED:
                continue
            self.save(q, seg, moved)
            return moved, "平移"
        return None, None

    def move(self, q, seg, old, outer, state, dest, needed):
        source = RUN / state["path"]
        dx, dy = (a-b for a,b in zip(q["框"][:2], old["框"][:2]))
        if state.get("atomic"):
            cand = translate(q, old, candidate(old, read(source/"见证.json")))
            for u in cand[0]:
                if "spec" in u:
                    u["name"] = f'{u["spec"]}@{u["x"]},{u["y"]}'
            seen = certify_leaf(q,seg,cand,needed,dest)
            return dict(state,path=str(dest.relative_to(RUN)),translated_from=state["path"],
                        delta=[dx,dy],donors=seen.get("现有桩",[]))
        plan = read(source / "分法.json")
        solutions = read(source / "定稿叶.json")
        children, chosen = [], []
        (RUN / "临时").mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=RUN / "临时") as tmp:
            stage = Path(tmp) / "实物"
            for i, (child, parts, seen) in enumerate(zip(plan["blocks"], plan["segments"], solutions, strict=True)):
                x,y,w,h = child["框"]
                target = dict(child, 框=[x+dx,y+dy,w,h])
                if "核心" in child:
                    cx,cy = child["核心"]["位置"]
                    target["核心"] = dict(child["核心"], 位置=[cx+dx,cy+dy])
                if "空地" in child:
                    sx,sy = child["空地"]
                    target["空地"] = [sx+dx,sy+dy]
                moved = translate(target, child, candidate(child, seen))
                for u in moved[0]:
                    if "spec" in u:
                        u["name"] = f'{u["spec"]}@{u["x"]},{u["y"]}'
                internal = [r for r in parts if r["outer"] is None]
                outside = [r for r in parts if r["outer"] is not None]
                ports = seen["实际格位"]
                remapped = []
                for j,r in enumerate(seg):
                    ax = int(r["side"] in "左右")
                    delta = target["框"][ax] - q["框"][ax]
                    key = r["side"],r["io"],r["item"],r["rate"]
                    old_slots = {t for a in outside if
                                 (a["side"],a["io"],a["item"],a["rate"]) == key
                                 for t in a["slots"]}
                    slots = sorted(old_slots & {t-delta for t in r["slots"]})
                    n = sum((p["边"],p["向"],p["货"],p["速"])==key and p["格"] in slots for p in ports)
                    if n:
                        remapped.append(dict(r,peer=None,outer=j,n=n,slots=slots))
                if sum(r["n"] for r in remapped)!=sum(r["n"] for r in outside):
                    raise AssertionError("归档格位与当前外缝不兼容")
                parts[:] = internal+remapped
                donors = [(x+dx, y+dy) for x,y in seen.get("现有桩", [])]
                chosen.append(certify_leaf(target, parts, moved, donors, stage / f"叶{i}"))
                children.append(target)
            result = assemble_real(q, children, chosen, stage / "对口/大区", needed)
            if not accepted_segments(q, seg, result):
                raise AssertionError("平移后的大区错段")
            output(stage / "分法.json", dict(plan, blocks=children))
            output(stage / "定稿叶.json", chosen)
            dest.parent.mkdir(parents=True, exist_ok=True)
            stage.rename(dest)
        return dict(state, path=str(dest.relative_to(RUN)),
                    translated_from=state["path"], delta=[dx,dy], donors=sorted(needed))
