"""用已自动切通的合同生成减叶起点，在相同大区数上再次自由求两级 A。"""

from collections import Counter
from itertools import combinations
from time import monotonic
from allocation_a import blanks, row
from repair import strip
from routes import emit
from joint_a import JointA, run_joint
from formal import ROOT, RUN, write, read, proofrows, corecheck
from compare import stats


def contraction(b, cap):
    groups = b["children"]
    labels = [q for sub, _ in groups for q in sub["块"]]
    if max(sum(r["合同"]["规格"].values()) for r in labels) > cap:
        return
    off = 0
    for j, (sub, _) in enumerate(groups):
        qs = [r["合同"] for r in sub["块"]]
        if len(qs) <= 4:
            off += len(qs)
            continue
        for i, k in combinations(range(len(qs)), 2):
            a, c = qs[i], qs[k]
            if not a["规格"] or not c["规格"]:
                continue
            stock = Counter(a["规格"]) + Counter(c["规格"])
            if sum(stock.values()) > cap:
                continue
            x, y, w, h = a["框"]
            X, Y, W, H = c["框"]
            frame = (
                min(x, X),
                min(y, Y),
                max(x + w, X + W) - min(x, X),
                max(y + h, Y + H) - min(y, Y),
            )
            if frame[2] * frame[3] != w * h + W * H:
                continue
            rows = [[strip(r) for r in p["块"]] for p, _ in groups]
            rows[j][i] = row(blanks([(frame, None)], "上下")[0], stock)
            rows[j].pop(k)

            def project(z):
                return off + i if z == off + k else z - int(z > off + k)

            lines = Counter()
            for (u, v, t), n in JointA.seed_lines(b).items():
                U, V = project(u), project(v)
                if U != V:
                    lines[U, V, t] += n
            b2 = emit(
                [r["合同"]["框"] for r in b["macro"]["块"]],
                [len(g) for g in rows],
                rows,
                [[u, v, *t, n] for (u, v, t), n in lines.items()],
                cap,
            )
            yield b2, j
        off += len(qs)


def recover():
    catalog = []
    for p in sorted(ROOT.glob("cap*/**/普查.json")):
        if not p.with_name("复验.json").exists() or "中断" in str(p):
            continue
        b = read(p.with_name("层级.json"))
        catalog.append((str(p.parent.relative_to(RUN)), b))
    for p in sorted((ROOT / "矩阵").glob("*/结果.json")):
        r = read(p)
        if r["status"] == "独验退回" and "geometry_retry" not in r:
            src = RUN / r["seed"]
            if src.is_dir():
                src = src / "层级.json"
            if src.exists():
                before = monotonic()
                b = read(src)
                b["cap"] = r["cap"]
                bad, _ = proofrows(b)
                active = sorted(bad) or [max(0, r["m"] // 2 - 1), r["m"] // 2]
                ans, log = run_joint(
                    b,
                    [cut for cs in bad.values() for cut in cs],
                    active,
                    9011,
                    7,
                    free_macro=True,
                    workers=8,
                )
                retry = dict(joint=log)
                if ans:
                    try:
                        corecheck(ans, p.parent)
                        residual, checks = proofrows(ans)
                        retry.update(
                            status="快筛仍证否" if residual else "准入",
                            screen=checks,
                            **stats(ans),
                        )
                    except ValueError as exc:
                        retry.update(status="独验退回", reason=str(exc))
                r.update(
                    geometry_retry=retry, seconds=r["seconds"] + monotonic() - before
                )
                if "cross" in retry:
                    first_status = r["status"]
                    r.update(
                        {k: v for k, v in retry.items() if k not in ("joint", "screen")}
                    )
                    r["previous_status"] = first_status
                write(p, r)
        if r["status"] == "准入":
            catalog.append(
                (str(p.parent.relative_to(RUN)), read(p.with_name("层级.json")))
            )
        elif r["k"] == 40:
            viable = [
                (name, b)
                for name, b in catalog
                if b["cap"] == r["cap"]
                and len(b["budgets"]) == r["m"]
                and sum(b["budgets"]) == 40
            ]
            if viable:
                name, b = min(
                    viable, key=lambda v: sum(JointA.seed_lines(v[1]).values())
                )
                start = monotonic()
                corecheck(b, p.parent)
                write(
                    p,
                    dict(
                        k=40,
                        m=r["m"],
                        cap=r["cap"],
                        status="准入",
                        seed=name,
                        first_trial=r,
                        existing_admission=True,
                        seconds=r["seconds"] + monotonic() - start,
                        **stats(b),
                    ),
                )
    for k in (39, 38):
        for m in (6, 7, 8):
            for cap in (7, 8):
                d = ROOT / "矩阵" / f"K{k}-M{m}-C{cap}"
                path = d / "结果.json"
                if not path.exists():
                    continue
                old = read(path)
                if old["status"] == "准入" or "merge_trials" in old:
                    continue
                begin = monotonic()
                attempts = []
                seen = set()
                accepted = False
                for name, b in list(catalog):
                    if len(b["budgets"]) != m or sum(b["budgets"]) != k + 1:
                        continue
                    for candidate, j in contraction(b, cap):
                        sig = tuple(
                            (
                                tuple(r["合同"]["框"]),
                                tuple(sorted(r["合同"]["规格"].items())),
                            )
                            for sub, _ in candidate["children"]
                            for r in sub["块"]
                        )
                        if len(seen) >= 8:
                            break
                        if sig in seen:
                            continue
                        seen.add(sig)
                        bad, _ = proofrows(candidate)
                        if bad:
                            continue
                        other = j + 1 if j + 1 < m else j - 1
                        ans, log = run_joint(
                            candidate,
                            [],
                            [j, other],
                            7011 + k + j,
                            6,
                            free_macro=True,
                            workers=6,
                        )
                        attempts.append(dict(source=name, district=j, joint=log))
                        if ans:
                            bad, screen = proofrows(ans)
                            if not bad:
                                corecheck(ans, d)
                                rec = dict(
                                    k=k,
                                    m=m,
                                    cap=cap,
                                    status="准入",
                                    seed=name,
                                    first_trial=old,
                                    merge_trials=attempts,
                                    screen=screen,
                                    seconds=old["seconds"] + monotonic() - begin,
                                    **stats(ans),
                                )
                                write(path, rec)
                                catalog.append((str(d.relative_to(RUN)), ans))
                                print(
                                    "并叶起点再切", k, m, cap, rec["cross"], flush=True
                                )
                                accepted = True
                                break
                        if len(attempts) >= 2 or len(seen) >= 8:
                            break
                    if accepted or len(attempts) >= 2 or len(seen) >= 8:
                        break
                if not accepted:
                    old.update(merge_trials=attempts, merge_seconds=monotonic() - begin)
                    write(path, old)


if __name__ == "__main__":
    recover()
