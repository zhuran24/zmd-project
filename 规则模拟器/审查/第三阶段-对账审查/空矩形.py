"""Read input footprints and enumerate every choice of x, y, width and height in numpy."""
import json
import os
import random
import sys
from pathlib import Path
import numpy as np

here = Path(__file__).resolve().parent
sys.path.insert(0, str(here.parents[2] / "规则模型" / "对拍"))
import 生成场地 as gen

work = Path(os.environ["AUDIT_WORK"])
seed = 838631
holes = [
    [], [(11, 54, 6, 6)], [(23, 0, 5, 70)],
    [(8, 2, 7, 11), (8, 44, 11, 7)],
    [(0, 60, 15, 8), (59, 3, 10, 12)],
    [(19, 31, 9, 12), (19, 31, 12, 9)],
    [(24, 0, 14, 6), (0, 30, 6, 14)],
]
def generate():
    rng = random.Random(seed)
    sites = [gen.example(make(rng),rng) for make in (gen.packed, gen.dense) for _ in range(107)]
    sites.append(gen.example([]))
    for rects in holes:
        pieces = [gen.piece(70*y+x, x, y, "传送带", "下", "上") for y in range(70)
                  for x in range(70) if not any(i<=x<i+w and j<=y<j+h for i,j,w,h in rects)]
        sites.append(gen.example(pieces))
    (work/"sites.json").write_text(json.dumps(sites, ensure_ascii=False))

def check():
    # Axes are x then y, with exclusive upper endpoints.
    sizes = np.arange(6,71)
    dims = sorted(((w*h,min(w,h),w,h) for w in sizes for h in sizes), reverse=True)
    sites = json.loads((work/"sites.json").read_bytes())
    results = json.loads((work/"rect.json").read_bytes())
    unique = set()
    for index,(site,got) in enumerate(zip(sites,results,strict=True)):
        mask = np.zeros((70,70), dtype=np.int32)
        for p in site["摆件"]:
            x,y = p["位置"]
            w,h = gen.footprint(p["种类"])
            mask[x:x+w,y:y+h] = 1
        assert mask.tobytes() not in unique
        unique.add(mask.tobytes())
        sums = np.pad(mask,((1,0),(1,0))).cumsum(0).cumsum(1)
        best = choice = None
        for area,short,w,h in dims:
            if best and (area,short)<best:
                break
            count = sums[w:,h:] - sums[w:,:-h] - sums[:-w,h:] + sums[:-w,:-h]
            xy = np.argwhere(count==0)
            if len(xy):
                x,y = xy[0]
                best = area,short
                candidate = tuple(map(int,(x,y,w,h,area,short)))
                choice = min(choice,candidate) if choice else candidate
        assert (list(choice) if choice else None)==got,(index,choice,got)
        if index>=214:
            print(index,got)
    print(f"密铺 107、模板 107、自造 8；{len(unique)} 张不同占格，差异 0")
if __name__=="__main__":
    {"generate":generate,"check":check}[sys.argv[1]]()
