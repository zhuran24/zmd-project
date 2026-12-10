"""用同一组格位同时满足缝两侧各叶的配额，优先保留已有施工。"""
from collections import defaultdict
from time import monotonic
from common_u import SIDES, edge, step, cp, solve, OK


def shared_slots(upper, proofs, seed, end):
    model = cp.CpModel()
    groups = []
    incidences = defaultdict(list)
    used = defaultdict(list)
    for i,(sub, leaves, _) in enumerate(proofs):
        for j,(q,rs,witness) in enumerate(zip(sub["blocks"],sub["segments"],leaves,strict=True)):
            for k,r in enumerate(rs):
                if r["outer"] is None:
                    continue
                peer = upper["segments"][i][r["outer"]]["peer"]
                if peer is None:
                    continue
                actual = {p["格"] for p in witness["实际格位"] if
                          (p["边"],p["向"],p["货"],p["速"]) == (r["side"],r["io"],r["item"],r["rate"])}
                options = []
                for t in r["slots"]:
                    pos = edge(q["框"],r["side"],t)
                    d = SIDES.index(r["side"])
                    e = tuple(sorted((pos,step(pos,d))))
                    source = i if r["io"]=="出" else peer
                    key = e,source,r["item"],r["rate"]
                    z = model.new_bool_var("")
                    incidences[key].append((i,z))
                    options.append((t,z))
                    if t not in actual:
                        used[i,j].append(z)
                model.add(sum(z for _,z in options)==r["n"])
                groups.append((i,j,k,options))
    if not groups:
        return None
    physical = defaultdict(list)
    for (e,src,_,_), rows in incidences.items():
        live=model.new_bool_var("")
        model.add(sum(z for i,z in rows if i==src)==live)
        model.add(sum(z for i,z in rows if i!=src)==live)
        physical[e].append(live)
    for zs in physical.values():
        model.add(sum(zs)<=1)
    changed=[]
    for moves in used.values():
        if moves:
            v=model.new_bool_var("")
            model.add_max_equality(v,moves)
            changed.append(v)
    model.minimize(1000*sum(changed)+sum(z for moves in used.values() for z in moves))
    import os
    s,st=solve(model,min(end,monotonic()+0.35),seed,len(os.sched_getaffinity(0)))
    if st not in OK:
        return None
    chosen={(i,j,k):[t for t,z in options if s.value(z)] for i,j,k,options in groups}
    result=[]
    for i,(sub,_,_) in enumerate(proofs):
        rows=[]
        for j,rs in enumerate(sub["segments"]):
            row=[]
            for k,r in enumerate(rs):
                if (i,j,k) in chosen:
                    row.extend(dict(r,n=1,slots=[t]) for t in chosen[i,j,k])
                else:
                    row.append(r)
            rows.append(row)
        result.append(dict(sub,segments=rows))
    return result
