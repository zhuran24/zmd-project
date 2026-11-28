"""Show zero-hit branch directions and code regions, combining generic instantiations."""
from collections import defaultdict
from pathlib import Path
import json
import sys

targets = ["src/site.rs","src/site/geometry.rs","src/site_input.rs","src/json.rs","src/lib.rs","src/main.rs","src/oracle.rs"]
source = json.loads(Path(sys.argv[1]).read_bytes())["data"][0]
roots = {Path(f["filename"]).parents[1] for f in source["files"]
         if f["filename"].endswith("/规则模拟器/src/site.rs")}
assert len(roots) == 1, roots
root = roots.pop()
for name in targets:
    filename = str(root/name)
    branches = defaultdict(lambda:[0,0])
    regions = defaultdict(int)
    for file in source["files"]:
        if file["filename"] == filename:
            for l,c,e,d,t,f,*_ in file["branches"]:
                branches[l,c,e,d][0] += t
                branches[l,c,e,d][1] += f
    for fun in source["functions"]:
        for l,c,e,d,count,idx,expanded,kind,*_ in fun["regions"]:
            if kind==0 and fun["filenames"][idx] == filename:
                regions[l,c,e,d] += count
    print(name)
    for what,holes,total in [
        ("分支方向",[f"{l}.{c}{side}" for (l,c,e,d),counts in sorted(branches.items())
                  for side,n in zip("TF",counts) if n==0],len(branches)*2),
        ("代码区域",[f"{l}.{c}-{e}.{d}" for (l,c,e,d),n in sorted(regions.items()) if n==0],len(regions))]:
        print(f"  {what} 已命中 {total-len(holes)}/{total}，零计数", " ".join(holes) or "无")
