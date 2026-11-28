from pathlib import Path
from local import decide
from enumerate import cases
from collections import Counter
import re
def main():
    summary=Path('tracks.txt').read_text().splitlines()
    expected=set(cases())
    observed={tuple(map(int,row.split()[:6])) for row in summary}
    assert expected==observed and len(expected)==len(summary)
    total=0; unresolved=[]
    for row in sorted(summary):
        w,h,p,budget,small,medium,num,nopen,lb=map(int,re.findall(r'-?\d+',row))
        assert num==(67-w)*(67-h)
        total+=num
        path=Path('tracks')/('line_'+'_'.join(map(str,(w,h,p,budget,small,medium)))+'.open')
        rows=path.read_text().splitlines()
        assert len(rows)==nopen
        for entry in rows:
            case=tuple(map(int,entry.split()))[:8]
            result=decide(case,30,6)
            print(case,result,flush=True)
            if result[0]!='INFEASIBLE':unresolved.append(case)
    print('总行',len(expected),'尺寸/桩数/预算分支计起点',total,'未清',unresolved,flush=True)
    assert not unresolved
if __name__=='__main__':main()
