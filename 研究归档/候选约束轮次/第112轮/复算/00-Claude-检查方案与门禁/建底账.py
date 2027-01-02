"""建正例底账：把三处核过的真图读成同一种中性记录，格边上每种货的流量也还原好，存成 pickle。以后核候选式只读底账，不再碰求解器。

来源  A1  最终评测表 10,927 键，各用它的最终用图（自供 6,657、借桩 4,263、固定 1、忽略 6）
      大图 大图重切.py 的 pictures(1)，按题面去重，验图 VALID
      角格 A2 的 34 张共格真图
流量：把图的通道全写进一个小模型解一组满足配方、守恒、每格每 tick 一件的整流量（单位 1/20 件）。这是存在性的一组，不是唯一的一组；
      候选式若对流量有要求，真图里至少这一组是合法静态流。
用法 建底账.py 进程数 [A1|大图|角格] [只做前几张]
"""
import csv, json, os, pickle, sys, time
from collections import Counter
from multiprocessing import get_context
Pool = get_context("fork").Pool  # 前置脚本会把临时目录换成很深的路径，forkserver 的套接字名会超长
from pathlib import Path
H = Path(__file__).resolve().parent; O = Path("~/zmd-work/runs/约束与任务制-20261230"); A = O / "A/供电"; OUT = H / "底账"
os.environ.update(CHECK_TREE="~/zmd-work/约束与任务制-20261230", OMP_NUM_THREADS="1", A1_OUT=str(OUT / "a1临时")); sys.dont_write_bytecode = True
(OUT / "a1临时/数据").mkdir(parents=True, exist_ok=True)
sys.path.insert(0, str(A / "脚本"))

def side_io(p, io): return sorted({t.side for t in p.ports if t.io == io})

def guess(p, rows):
    """旧大图有的机器没写规格名：按机型和它实际进出的货、总量认回来；负荷不在规格表里的写 机型:产物。"""
    from blocks.catalog import SPECS
    def total(end): 
        c = Counter()
        for e, it, v in rows:
            n = getattr(e, end)
            if n.kind == "piece" and n.index == p.index and v: c[it] += v
        return c
    got = total("dst"), total("src"); add = lambda L: dict(sum((Counter({r[0]: r[1]}) for r in L), Counter()))
    for name, d in SPECS.items():
        if d["机型"] == p.unit.kind[1] and (add(d["进货"]), add(d["出货"])) == (dict(got[0]), dict(got[1])): return name
    return p.unit.kind[1] + ":" + "＋".join(sorted(got[1]))

def record(src, q, g, mode):
    """一张图的中性记录。坐标相对框的左上角，y 往下。"""
    import real_edges
    from blocks.contract import coverage, pole_body
    from dataclasses import replace
    if g.nets: g = replace(g, nets=())
    ps, rows = real_edges.physical(q, g); f = q.frame; fx, fy = f.x, f.y; W, Ht = q.root
    name = lambda n: ("口", n.index) if n.kind != "piece" else ("件", n.index)
    mach, trans, fixed = [], {}, []
    for p in ps:
        r = p.rect; box = (r.x - fx, r.y - fy, r.w, r.h)
        if p.category == "制造": mach.append((p.index, p.unit.spec or guess(p, rows), p.unit.kind[1], *box, side_io(p, "进")[0], side_io(p, "出")[0]))
        elif p.is_transport: trans[box[0], box[1]] = (p.index, p.category, tuple((t.side, t.io, t.sub_unit) for t in p.ports))
        else: fixed.append((p.index, p.category, *box))
    flow = []
    for e, it, v in rows:
        a, b = e.src_port, e.dst_port
        if a is not None: x, y, s = *a.xy, a.side
        else: x, y, s = *b.xy, {"上": "下", "下": "上", "左": "右", "右": "左"}[b.side]; x, y = (x, y + 1) if b.side == "下" else (x, y - 1) if b.side == "上" else (x - 1, y) if b.side == "左" else (x + 1, y)
        flow.append((x - fx, y - fy, s, it, v, name(e.src), name(e.dst), e.src.sub, e.dst.sub))
    poles = sorted({tuple(p) for p in g.poles} | {u.xy for u in g.units if u.kind[0] == "供电桩"} | set(q.power.fixed))
    return dict(src=src, W=f.w, H=f.h, xy=(fx, fy), root=(W, Ht), 供电=mode, 机=mach, 运=trans, 定=fixed, 流=flow, 桩=[(x - fx, y - fy) for x, y in poles], 空地=[(r.x - fx, r.y - fy, r.w, r.h) for r in q.reserves])

def setup():
    global G1, GA
    sys.path.insert(0, "~/zmd-work/runs/lbbd-重构对齐-20261228/02-gpt-群席/核查"); import setup_audit
    sys.path.insert(0, "~/zmd-work/runs/lbbd-重构对齐-20261228/02-gpt-群席/比对脚本/A"); import real_edges

def a1_env():
    R = A / "实物复查"; env = {"__name__": "复查"}
    exec(compile((R / "复查.py").read_text().split("if __name__")[0].replace("__file__", repr(str(R / "复查.py"))), "复查", "exec"), env); return env

ENV = LIB = None
def one_a1(row):
    global ENV, LIB
    if ENV is None: setup(); ENV = a1_env(); LIB = ENV["library"]()
    k = row["原库键"]
    try:
        q, g, _ = ENV["picture"](ENV["historical"](LIB[k]), row["最终用图"], row["最终评测供电"]); return record("A1:" + k, q, g, row["口径"])
    except Exception as e: return ("坏", k, type(e).__name__ + " " + str(e)[:150])

def one_big(job):
    from blocks.codec import read_contract
    from blocks.contract import GridLayout
    qd, gd, f = job
    try: return record("大图:" + f, read_contract(qd), GridLayout.from_dict(gd), "自供" if read_contract(qd).power.mode == "self_contained" else "借桩")
    except Exception as e: return ("坏", f, type(e).__name__ + " " + str(e)[:150])

def main():
    n, which, top = int(sys.argv[1]), sys.argv[2], int(sys.argv[3]) if len(sys.argv) > 3 else None; t0 = time.monotonic()
    if which == "A1":
        rows = list(csv.DictReader(open(A / "最终评测表.tsv"), delimiter="\t"))[:top]
        with Pool(n) as p: out = p.map(one_a1, rows, chunksize=24)
    elif which == "大图":
        setup(); src = Path("~/zmd-work/runs/lbbd-防漏-20261229/Claude-行投影/大图重切.py").read_text(); env = {"__name__": "x"}; exec(compile(src[:src.rindex("main()")], "大图重切", "exec"), env)
        jobs = [(q.to_dict(), g.to_dict(), f) for q, g, f in env["pictures"](1)][:top]
        with Pool(n, initializer=setup) as p: out = p.map(one_big, jobs, chunksize=2)
    elif which == "密图":
        setup(); src = Path("~/zmd-work/runs/lbbd-防漏-20261229/Claude-行投影/大图重切.py").read_text(); env = {"__name__": "x"}; exec(compile(src[:src.rindex("main()")], "大图重切", "exec"), env); dig, read_contract, GridLayout, verify = (env[k] for k in ("dig", "read_contract", "GridLayout", "verify"))
        B = Path("~/zmd-work/runs/lbbd-双线攻坚-20261229"); seen, jobs = set(), []
        for f in [*sorted((B / "02-GPT-机位与回割/证据/87c11e8aaced").rglob("*.json")), *sorted((B / "Claude-v4/下切").rglob("*.jsonl"))]:
            if f.stat().st_size > 6e7: continue
            try: docs = [json.loads(x) for x in f.open()] if f.suffix == ".jsonl" else [json.loads(f.read_text())]
            except Exception: continue
            for d in docs:
                gs = list(dig(d, ("units", "occupied_cells")))
                if not gs: continue
                for qd in dig(d, ("根框", "框", "规格")):
                    for gd in gs:
                        try: q, g = read_contract(qd), GridLayout.from_dict(gd); mark = (q.frame, tuple(sorted(map(str, g.units)))); ok = mark not in seen and verify.check(q, g) == "VALID"
                        except Exception: continue
                        if ok: seen.add(mark); jobs.append((q.to_dict(), g.to_dict(), str(f.relative_to(B)) + f"#{len(jobs)}"))
        with Pool(n, initializer=setup) as p: out = p.map(one_big, jobs, chunksize=2)
        for r in out: isinstance(r, dict) and r.update(src=r["src"].replace("大图:", "密图:"))
    else:
        setup(); sys.path.insert(0, str(O / "A/角格")); import 角格 as J
        out = []
        book = J.book(); book = [dict(题=k, **r) for k, r in book.items()] if isinstance(book, dict) and all(isinstance(r, dict) and "合同" in r for r in book.values()) else next(v for v in book.values() if isinstance(v, list)) if isinstance(book, dict) else book
        for row in book:
            q = J.variants(row)["实位自供"]
            try: out.append(record("角格:" + str(row.get("题") or row.get("编号") or len(out)), q, J.picture(q, row), "自供"))
            except Exception as e: out.append(("坏", str(len(out)), repr(e)[:200]))
    bad = [r for r in out if isinstance(r, tuple)]; good = [r for r in out if not isinstance(r, tuple)]
    pickle.dump(good, open(OUT / f"{which}.pkl", "wb")); print(which, "收", len(good), "坏", len(bad), Counter(b[2][:60] for b in bad).most_common(6), "口径", dict(Counter(r["供电"] for r in good)), "机器", sum(len(r["机"]) for r in good), "秒", round(time.monotonic() - t0))
    (OUT / f"{which}_坏.json").write_text(json.dumps(bad, ensure_ascii=False, indent=0))
if __name__ == "__main__": main()
