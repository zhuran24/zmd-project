"""按整厂零步通过叶数、制造机台数选优，最终冷核不复用已有记录。"""

from feedback_a import (
    ROOT,
    RUN,
    check,
    read,
    score,
    survey,
    verify_survey,
    write,
)


def cold():
    options = []
    for p in ROOT.glob("cap*/**/普查.json"):
        if "中断" in str(p.relative_to(RUN)) or not p.with_name("复验.json").exists():
            continue
        d = p.parent
        obs = read(p)
        cross = sum(z[-1] for z in read(d / "全厂.json")["线路"])
        options.append((score(obs["leaves"]), -cross, str(d.relative_to(RUN))))
    _, _, rel = max(options)
    src = RUN / rel
    d = ROOT / "最终冷核"
    b = read(src / "层级.json")
    if (d / "普查.json").exists():
        check(read(d / "层级.json") == b, "最终冷核目录已有不同方案")
        o = read(d / "普查.json")
    else:
        o = survey(b, d)
    verify_survey(d)
    check(o["retested"] == list(range(o["count"])), "冷核必须逐叶新建")
    write(d / "选择.json", dict(source=rel, ranking=options))
    print(rel, o["passed"], o["machines"], flush=True)


if __name__ == "__main__":
    cold()
