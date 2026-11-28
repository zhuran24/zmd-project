"""Use interior windows of the two consecutive loops, excluding fixture construction."""
import re
import sys
from pathlib import Path
from collections import Counter
tmp=Path(sys.argv[1])
bare,probe=map(float,re.search(r'步共 ([\d.]+) s），探针 10000 步 ([\d.]+) s', (tmp/'run.log').read_text()).groups())
samples=[]
for row in (tmp/'samples').read_text().splitlines():
    t,n,ip,s=row.strip().split(None,3)
    samples.append((float(t.rstrip(':')),int(n),s))
end=max(t for t,_,_ in samples)
print((tmp/'run.log').read_text().strip())
# Last user CPU sample is near the test's return. Use only the middle
# half of each loop, leaving ~460ms slack at each timing boundary.
for label,start,duration in [('step',end-probe-bare,bare),('probe',end-probe,probe)]:
    weights=Counter()
    hits=0
    lo,hi=start+duration/4,start+3*duration/4
    for t,w,s in samples:
        if lo<=t<=hi:
            weights[s]+=w
            hits+=1
    print(label,round(lo,6),round(hi,6),hits,'samples')
    for sym,w in weights.most_common(15):
        print(f'{100*w/weights.total():.2f}% {sym}')
