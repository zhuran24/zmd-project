"""从可追溯的定稿叶与分法重建大区，独立重封验收后发布。"""
from collections import defaultdict, deque
from tempfile import TemporaryDirectory
from pathlib import Path
from common_u import RUN, digest, read, output, accepted_segments, walls
from fast_positive import candidate
from physical_u import certify_leaf, assemble_real, FAILED
from witnesses import translate


def section(s):
    return s["side"], s["io"], s["item"], s["rate"], s["n"], tuple(sorted(s["slots"]))


def relative(q, seg):
    if any(k in q for k in ("核心", "空地", "成品箱", "现有桩")):
        return None
    canonical = dict(q, 框=q["框"][2:], 墙口=sorted(walls(q)),
                     过界带=sorted(digest(p) for p in q["过界带"]))
    return digest(canonical)


class MacroCache:
    def __init__(self):
        self.exact = {}
        self.relative = defaultdict(list)
        self.archive = defaultdict(list)
        self.archived = False

    def enable_archive(self):
        if self.archived:
            return
        for gen, batch in (("逐区合拢", "正式四档"), ("双引擎合拢", "四档定稿")):
            root = RUN.with_name("分块迭代-" + gen)
            for f in sorted((root/batch).glob("*/轮*/区*/区域结果.json")):
                state = read(f)["best"]
                if state and state["joined"]:
                    plan = read(f.parent.parent/"一级.json")
                    i = int(f.parent.name[1:])
                    q, seg = plan["blocks"][i], plan["segments"][i]
                    record = q, seg, dict(state, archive=root.name)
                    self.archive[digest([q,seg])].append(record)
                    from archive_seed import padded
                    for expanded in padded(q):
                        if key := relative(expanded,seg):
                            self.archive[key].append(record)
        self.archived = True

    def lookup(self, q, seg):
        if digest([q, seg]) in self.exact:
            return "精确"
        key = relative(q,seg)
        if self.relative.get(key):
            return "平移"
        if self.archive.get(key) or self.archive.get(digest([q, seg])):
            return "归档候选"
        return None

    def save(self, q, seg, state):
        if not state["joined"]:
            raise ValueError("入库需要完整大区")
        self.exact[digest([q, seg])] = state
        key = relative(q, seg)
        if key and all(v[2]["path"] != state["path"] for v in self.relative[key]):
            self.relative[key].append((q, seg, state))

    def fetch(self, q, seg, dest):
        exact = self.exact.get(digest([q, seg]))
        if exact:
            return exact, "精确"
        key = relative(q, seg)
        rows = [*self.relative.get(key, []), *self.archive.get(digest([q, seg]), []),
                *self.archive.get(key, [])]
        for old, outer, state in rows:
            try:
                moved = self.move(q, seg, old, outer, state, dest)
            except FAILED:
                continue
            self.save(q, seg, moved)
            return moved, "归档重验" if "archive" in state else "平移"
        return None, None

    def move(self, q, seg, old, outer, state, dest):
        source = (RUN.with_name(state["archive"]) if "archive" in state else RUN) / state["path"]
        plan = read(source / "分法.json")
        from split_u import LEAF_BODY_CAP, base_count, contains, fixtures
        from common_u import body_area, count
        if not base_count(q) <= len(plan["blocks"]) <= base_count(q)+(count(q)>=12):
            raise AssertionError("归档叶数超出本代选案域")
        if any(body_area(child) > LEAF_BODY_CAP or any(not contains(child["框"], f)
                for _,_,f in fixtures(child)) for child in plan["blocks"]):
            raise AssertionError("归档大区含超限叶或核心面不合")
        solutions = read(source / "定稿叶.json")
        dx, dy = (a-b for a,b in zip(q["框"][:2], old["框"][:2]))
        children, chosen = [], []
        with TemporaryDirectory(dir=RUN / "临时") as tmp:
            stage = Path(tmp) / "实物"
            for i, (child, parts, seen) in enumerate(zip(plan["blocks"], plan["segments"], solutions, strict=True)):
                x,y,w,h = child["框"]
                target = dict(child, 框=[x+dx,y+dy,w,h])
                pad = q["框"][2]-old["框"][2] if x+w==old["框"][0]+old["框"][2] else 0
                target["框"][2] += pad
                moved = translate(target, child, candidate(child, seen))
                if pad:
                    units, lines = moved
                    for u in units:
                        if u.get("virtual") and child["过界带"][u["pin"]]["边"]=="右":
                            u["x"] += pad
                    for a,b,_,_,path in lines:
                        if units[a].get("virtual") and child["过界带"][units[a]["pin"]]["边"]=="右":
                            x0,y0=path[0]
                            path[:0]=[(x0+t,y0) for t in range(pad,0,-1)]
                        if units[b].get("virtual") and child["过界带"][units[b]["pin"]]["边"]=="右":
                            x0,y0=path[-1]
                            path.extend((x0+t,y0) for t in range(1,pad+1))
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
            result = assemble_real(q, children, chosen, stage / "对口/大区")
            if not accepted_segments(q, seg, result):
                raise AssertionError("平移后的大区错段")
            output(stage / "分法.json", dict(plan, blocks=children))
            output(stage / "定稿叶.json", chosen)
            dest.parent.mkdir(parents=True, exist_ok=True)
            stage.rename(dest)
        return dict({k:v for k,v in state.items() if k != "archive"}, path=str(dest.relative_to(RUN)),
                    translated_from=state["path"], source_run=state.get("archive",RUN.name), delta=[dx,dy], extend_width=q["框"][2]-old["框"][2])
