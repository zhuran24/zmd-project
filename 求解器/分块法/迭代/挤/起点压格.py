import argparse
from leaf import RUN, fixed, run
from 起图 import original, TAGS

if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("name", choices=TAGS)
    ap.add_argument("--seconds", type=float, default=150)
    a = ap.parse_args()
    p, ss = original(a.name)
    for k, q in p["叶"].items():
        r, s = run(
            RUN,
            RUN / "原图压格" / a.name / "叶调用.jsonl",
            k,
            fixed(q, ss[k]),
            a.seconds,
            minimize=True,
            incumbent=ss[k],
        )
        print(k, r, flush=True)
