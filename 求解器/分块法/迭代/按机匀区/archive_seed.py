"""已有实物作为一级候选，仍由本题联合模型求出全厂完整合同。"""
from functools import lru_cache
from collections import Counter
from common_u import RUN, read, count, digest, walls, SIDES, body_area
from balance import empty_cells
from split_u import base_count, LEAF_BODY_CAP


def padded(q):
    x,y,w,h = q["框"]
    extra = 0 if any(s=="下" for s,t,ore in walls(q)) else min(2,70-w)
    for pad in range(extra+1):
        yield dict(q,框=[x,y,w+pad,h])


@lru_cache(None)
def stock():
    seen = {}
    for gen, batch in (("逐区合拢","正式四档"), ("双引擎合拢","四档定稿")):
        root = RUN.with_name("分块迭代-"+gen)
        for f in sorted((root/batch).glob("*/轮*/区*/区域结果.json")):
            state = read(f)["best"]
            if not state or not state["joined"]:
                continue
            i = int(f.parent.name[1:])
            q = read(f.parents[1]/"一级.json")["blocks"][i]
            if any(k in q for k in ("核心","空地","成品箱","现有桩")):
                continue
            children = read(root/state["path"]/"分法.json")["blocks"]
            if (not base_count(q) <= len(children) <= base_count(q)+(count(q)>=12)
                    or any(body_area(c)>LEAF_BODY_CAP for c in children)):
                continue
            key = digest([q["框"][2:], q["规格"], sorted(walls(q)),
                          sorted(digest(p) for p in q["过界带"])])
            seen.setdefault(key, q)
    return [p for q in seen.values() for p in padded(q)]


def guide(a, model, seed):
    n = count(a.p)
    e = empty_cells(a.p)
    factory_walls = list(walls(a.p))
    flags = []
    options = []
    for q in stock():
        k = count(q)
        w,h = q["框"][2:]
        if (not max(2,n-(a.K-1)*a.cap) <= k <= a.cap
                or w>a.layout.w or h>a.layout.h or 100*empty_cells(q)<84*e//n*k
                or 100*(e-empty_cells(q)) < (84*e//n)*(n-k)
                or any(a.p["规格"].get(s,0)<num for s,num in q["规格"].items())):
            continue
        src = Counter((s,ore) for s,t,ore in walls(q))
        if src - Counter((s,ore) for s,t,ore in factory_walls):
            continue
        options.append((abs(n-a.K*k), abs(n*empty_cells(q)-e*k)/k, q))
    options.sort(key=lambda v: v[:2])
    # Limit equivalent/redundant candidates to keep presolve inside the pilot budget.
    for _,_,q in options:
        w,h=q["框"][2:]
        inventory=Counter((s,ore) for s,t,ore in walls(q))
        pins=Counter((p["边"],p["向"],(p["货"],p["速"])) for p in q["过界带"])
        for i, ids in enumerate(a.layout.leaves):
            if any((ids[j]==-1-j) != bool(any(s==side for s,t,ore in walls(q)))
                   for side,j in (("左",0),("下",3)) if any(s==side for s,t,ore in factory_walls)):
                continue
            x,y,u,v=a.g.bounds[i]
            on = model.new_bool_var("验通大区")
            flags.append(on)
            conditions=[u-x==w,v-y==h]
            conditions.extend(z==q["规格"].get(k,0) for k,z in a.counts[i].items())
            conditions.extend(owners[i]==0 for _,_,_,owners in a.fixtures.values())
            conditions.extend(owners[i]==0 for owners in a.boxes)
            conditions.extend(z==inventory[side,ore] for (j,side),ores in a.ores.items()
                              if i==j for ore,z in ores.items())
            for (tag,d,io), vs in a.ports[i].items():
                if vs or pins[SIDES[d],io,tag]:
                    conditions.append(sum(vs)==pins[SIDES[d],io,tag])
            for condition in conditions:
                model.add(condition).only_enforce_if(on)
    if flags:
        model.add_bool_or(flags)
    return bool(flags)
