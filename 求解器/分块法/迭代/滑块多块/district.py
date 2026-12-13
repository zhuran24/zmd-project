"""大区证明只依赖局部设施、规格和逐面货速。现场边段仅作为可追溯来源。"""
from collections import Counter
from time import monotonic

from common_u import count, digest, sections, wall_cells
from contracts import shape_counts
from library_soft import assert_proof, face, matches, profile, variants
from screens_soft import fixture, quick
from split_u import separate


def orientations(kind, rule):
    if kind == "pack":
        yield from variants(rule)
        return
    yield rule
    if not any(rule["fixture"].values()) and not rule.get("boxes"):
        sides = dict(zip("上右下左", "左下右上"))
        other = dict(
            rule,
            w=rule["h"],
            h=rule["w"],
            face=sorted([sides[s], *rest] for s, *rest in rule["face"]),
        )
        if other != rule:
            yield other


def guard_matches(kind, r, q):
    p = profile(q)
    if kind == "pack":
        return matches(r, p)
    return (
        p["fixture"] == r["fixture"]
        and p["specs"] == r["specs"]
        and p["face"] == r["face"]
        and Counter(map(digest, q.get("成品箱", [])))
        == Counter(map(digest, r.get("boxes", [])))
        and all(p[k] == r[k] if r["face"] else p[k] <= r[k] for k in ("w", "h"))
    )


def district_hits(cuts, blocks, include_tree=True):
    for cut in cuts:
        if not include_tree and cut["kind"] == "region_wide":
            continue
        for r in orientations(cut["kind"], cut["rule"]):
            for i, q in enumerate(blocks):
                if guard_matches(cut["kind"], r, q):
                    yield i, cut, r


def avoid_rule(q):
    return dict(
        w=q["框"][2], h=q["框"][3], walls=wall_cells(q), shapes=shape_counts(q)
    )


def macro_screen(q):
    status, proof = quick(q, 1, deadline=monotonic() + 0.22)
    if status == "INFEASIBLE" and proof:
        rule, evidence = proof
        assert_proof(rule, evidence)
        return status, dict(
            kind="pack", rule=rule, evidence=evidence, engine="CP-SAT"
        )
    return status, None


def valid_m_domain(parent):
    n = count(parent)
    allow_corridor = int(n >= 5 and "核心" not in parent and "空地" not in parent)
    max_valid = min(5, n + int("核心" in parent) + int("空地" in parent) + allow_corridor)
    return list(range(2, max_valid + 1))


def complete_proof(parent, evidence):
    expected = {f"自由{m}块" for m in valid_m_domain(parent)}
    return bool(expected) and set(evidence) == expected and all(
        e["status"] == "INFEASIBLE"
        and e["clean"]
        and not e.get("local")
        and not e.get("retained")
        for e in evidence.values()
    )


def proof_contract(r):
    f = r["fixture"]
    q = dict(
        版本=1,
        框=[0, 0, r["w"], r["h"]],
        规格=r["specs"],
        过界带=[
            dict(边=s, 向=io, 货=t, 速=v)
            for s, io, t, v, n in r["face"]
            for _ in range(n)
        ],
    )
    if f["core"]:
        q["核心"] = f["core"]
    if f["reserve"]:
        q["空地"] = f["reserve"]
    if f["walls"]:
        q["墙口"] = [dict(边=s, 起=t, 矿=o, 数=1) for s, t, o, _ in f["walls"]]
    if r.get("boxes"):
        q["成品箱"] = r["boxes"]
    return q


def fast_district_disproof(q, seg, pool, deadline):
    """对全部合法块数 m in 2..5（含 5 块风车形）逐一做单核自由矩形域无解证明。"""
    rule = dict(
        w=q["框"][2],
        h=q["框"][3],
        fixture=fixture(q),
        specs=q["规格"],
        face=face(q),
        boxes=q.get("成品箱", []),
    )
    proofs = []
    for r in orientations("region_wide", rule):
        parent = proof_contract(r)
        ms = valid_m_domain(parent)
        if not ms:
            return None
        outer = sections(parent)
        active, proof = set(), {}
        for m in ms:
            if monotonic() >= deadline:
                return None
            _, trial = separate(
                parent,
                outer,
                pool,
                (),
                active,
                (m, count(parent)),
                317,
                deadline,
                1,
                proof_mode=True,
            )
            if trial["status"] != "INFEASIBLE":
                return None
            proof[f"自由{m}块"] = trial
        if not complete_proof(parent, proof):
            return None
        proofs.append(proof)
    return dict(kind="region_wide", rule=rule, evidence=proofs, engine="CP-SAT")
