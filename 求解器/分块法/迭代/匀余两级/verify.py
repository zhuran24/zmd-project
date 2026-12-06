"""从持久化文件独立验合同、每个正例、单测核心和延时/焦点见证。"""

from audit_run import (
    RUN,
    SIM,
    audit_plan,
    check,
    read,
    recheck,
    subprocess,
    verify_survey,
    write,
)
import json


def official():
    root = RUN / "正式"
    surveys = []
    sources = set()
    extra = []
    candidates = 0
    for p in sorted(root.glob("**/普查.json")):
        if "中断" in str(p.relative_to(RUN)):
            continue
        z = read(p)
        n = verify_survey(p.parent)
        sources.update(r["source"] for r in z["leaves"] if "witness" in r)
        surveys.append(dict(folder=str(p.parent.relative_to(RUN)), passed=n))
    for p in root.glob("矩阵/*/结果.json"):
        r = read(p)
        if r["status"] == "准入":
            b = read(p.with_name("层级.json"))
            check(audit_plan(b) == read(p.with_name("全厂.json")), "矩阵摊平")
            candidates += 1
    trials = []
    for p in root.glob("cap*/反馈.json"):
        for turn in read(p)["rounds"]:
            trials.extend(t["trial"] for t in turn.get("trials", []) if "trial" in t)
    for p in root.glob("cap*/延时/延时.json"):
        trials.extend(read(p)["trials"])
    for t in trials:
        if "witness" in t and t["source"] not in sources:
            d = RUN / t["source"]
            check(t == read(d / "结果.json"), "额外实测账")
            recheck(
                (t, read(d / "segments.json"), read(d / "题目.json"), d / "独立复验")
            )
            sources.add(t["source"])
            extra.append(t["source"])
    cores = []
    for f in sorted((RUN / "核心单测").glob("*/sealed.json")):
        out = subprocess.run([SIM, f, "--走", "0"], capture_output=True, check=True)
        check(
            json.loads(out.stdout) == read(f.with_name("模拟器零步.json")),
            "单测核心复验",
        )
        cores.append(f.parent.name)
    check(len(cores) == 6, "核心用例丢失")
    result = dict(
        surveys=surveys,
        unique=len(sources),
        extra=extra,
        cores=cores,
        matrix=candidates,
    )
    write(root / "核验总账.json", result)
    print(
        "完整普查",
        len(surveys),
        "独立正例来源",
        len(sources),
        "门验核心",
        len(cores),
        "准入矩阵",
        candidates,
    )


if __name__ == "__main__":
    import argparse

    ap = argparse.ArgumentParser()
    ap.add_argument("folder", nargs="?")
    a = ap.parse_args()
    if a.folder:
        d = (RUN / a.folder).resolve()
        check(d.is_relative_to(RUN.resolve()), "路径")
        print(verify_survey(d))
    else:
        official()
