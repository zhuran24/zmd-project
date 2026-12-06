from base import RUN, read
from select_plans import run, audit
from checks import flatten
from feedback import iterate
from report import main


def finish():
    for group, n in (("单级", 32), ("单级一核", 32), ("两级", 48)):
        rows = list((RUN / group).glob("*/结果.json"))
        if len(rows) != n:
            raise SystemExit(f"{group} 已完成 {len(rows)}/{n} 组")
        if group == "两级" and any(
            len(v["rounds"]) < 3 and "cross" not in v["rounds"][-1]
            for v in map(read, rows)
        ):
            raise SystemExit("尚有大区回割未完成")
    best = run(6)
    cap = 6 if (6, "两级") in best else 8
    source = (RUN / best[cap, "两级"][1]).parent
    dest = RUN / "物理回传"
    if not (dest / "完成.json").exists() or read(dest / "完成.json")["source"] != str(
        source.relative_to(RUN)
    ):
        record = iterate(source, dest)
        for r in record["rounds"]:
            folder = dest / f"轮{r['turn']}"
            if "passed" in r:
                flat, _ = flatten(read(folder / "层级.json"))
                audit(flat, folder / "普查")
        from base import write

        write(
            dest / "完成.json",
            dict(
                source=record["source"],
                best=record["best"],
                rounds=len(record["rounds"]),
            ),
        )
    main()


if __name__ == "__main__":
    finish()
