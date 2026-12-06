"""局部回割后在同一大区划分上重新协调已失败区域的外带，冻结制造正例的全部邻带。"""

from feedback_a import (
    JointA,
    ROOT,
    RUN,
    corecheck,
    linked,
    monotonic,
    read,
    score,
    write,
)
from routes import lanes, emit
from repair import strip


def network_round(cap):
    d = ROOT / f"cap{cap}"
    book = read(d / "反馈.json")
    if len(book["rounds"]) >= 6:
        return
    if len(book["rounds"]) != 5:
        raise ValueError("缺前五轮")
    source = RUN / book["best"]
    b = read(source / "层级.json")
    obs = read(source / "普查.json")
    rs = obs["leaves"]
    start = monotonic()
    folder = d / "反馈6"
    reg = [j for j, n in enumerate(b["budgets"]) for _ in range(n)]
    failed = sorted({reg[r["i"]] for r in rs if "witness" not in r})
    locked = {r["i"] for r in rs if r["n"] and "witness" in r}
    stocks = [[strip(r) for r in p["块"]] for p, _ in b["children"]]
    arc = JointA.seed_lines(b)
    lines, rec = lanes(
        [r for g in stocks for r in g], reg, 20, 7610 + cap, fixed_edges=(locked, arc)
    )
    r = dict(
        turn=6,
        chosen=failed,
        regions={},
        reconciliation=rec,
        old_cross=sum(arc.values()),
    )
    if lines is not None and {
        (a, b, t): n for (a, b, t), n in arc.items() if a in locked or b in locked
    } != {
        (a, b, (it, rate)): n
        for a, b, it, rate, n in lines
        if a in locked or b in locked
    }:
        r["reject"] = "未保持已通过制造叶的对端线路"
        lines = None
    if lines is not None:
        proposal = emit(
            [r["合同"]["框"] for r in b["macro"]["块"]],
            b["budgets"],
            stocks,
            lines,
            cap,
        )
        corecheck(proposal, folder)
        new = linked(folder, proposal, rs)
        r.update(
            passed=new["passed"],
            machines=new["machines"],
            retested=new["retested"],
            cross=sum(z[-1] for z in lines),
        )
        if score(new["leaves"]) >= score(rs):
            source = folder
            obs = new
    r.update(best=[obs["passed"], obs["machines"]], seconds=monotonic() - start)
    book["rounds"].append(r)
    book["best"] = str(source.relative_to(RUN))
    write(d / "反馈.json", book)
    print("重协调", cap, r.get("cross"), r["best"], flush=True)


if __name__ == "__main__":
    for cap in (6, 7, 8):
        network_round(cap)
