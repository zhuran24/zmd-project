"""大区证明只依赖局部设施、规格和逐面货速。现场边段仅作为可追溯来源。"""
from time import monotonic
from collections import Counter
from common_u import digest, sections, wall_cells
from contracts import shape_counts
from library_soft import assert_proof, face, profile, matches, variants
from screens_soft import fixture, quick
from split_u import separate, topologies, complete_proof


def orientations(kind, rule):
    if kind == "pack":
        yield from variants(rule)
        return
    yield rule
    if not any(rule["fixture"].values()) and not rule["boxes"]:
        sides = dict(zip("上右下左", "左下右上"))
        other = dict(rule, w=rule["h"], h=rule["w"],
                     face=sorted([sides[s], *rest] for s,*rest in rule["face"]))
        if other != rule:
            yield other


def guard_matches(kind, r, q):
    p = profile(q)
    if kind == "pack":
        return matches(r, p)
    return (p["fixture"] == r["fixture"] and p["specs"] == r["specs"] and p["face"] == r["face"]
            and Counter(map(digest, q.get("成品箱", []))) == Counter(map(digest, r["boxes"]))
            and all(p[k] == r[k] if r["face"] else p[k] <= r[k] for k in ("w","h")))


def district_hits(cuts, blocks):
    for cut in cuts:
        for r in orientations(cut["kind"], cut["rule"]):
            for i,q in enumerate(blocks):
                if guard_matches(cut["kind"],r,q):
                    yield i,cut,r


def avoid_rule(q):
    return dict(w=q["框"][2], h=q["框"][3], walls=wall_cells(q), shapes=shape_counts(q))


def macro_screen(q):
    status, proof = quick(q, 1, deadline=monotonic()+.22)
    if status == "INFEASIBLE" and proof:
        rule, evidence = proof
        assert_proof(rule, evidence)
        return status, dict(kind="pack", rule=rule, evidence=evidence, engine="CP-SAT")
    return status, None


def proof_contract(r):
    f = r["fixture"]
    q = dict(版本=1, 框=[0,0,r["w"],r["h"]], 规格=r["specs"],
             过界带=[dict(边=s,向=io,货=t,速=v) for s,io,t,v,n in r["face"] for _ in range(n)])
    if f["core"]:
        q["核心"] = f["core"]
    if f["reserve"]:
        q["空地"] = f["reserve"]
    if f["walls"]:
        q["墙口"] = [dict(边=s,起=t,矿=o,数=1) for s,t,o,_ in f["walls"]]
    if r["boxes"]:
        q["成品箱"] = r["boxes"]
    return q


def fast_district_disproof(q, seg, pool, deadline):
    rule = dict(w=q["框"][2], h=q["框"][3], fixture=fixture(q),
                specs=q["规格"], face=face(q), boxes=q.get("成品箱", []))
    proofs = []
    for r in orientations("region_wide", rule):
        parent = proof_contract(r)
        outer = sections(parent)
        active, proof = set(), {}
        for choice in topologies(parent):
            if monotonic() >= deadline:
                return None
            _, trial = separate(parent, outer, pool, (), active, choice, 317, deadline, 1,
                                proof_mode=True)
            if trial["status"] != "INFEASIBLE":
                return None
            proof["%d/%s" % choice] = trial
        if not complete_proof(parent, proof):
            return None
        proofs.append(proof)
    return dict(kind="region_wide", rule=rule, evidence=proofs, engine="CP-SAT")
