from arithmetic import tilings
from ortools.sat.python import cp_model as cp
from collections import defaultdict
from itertools import product

def verify(sources):
    # The corner subset suffices if already impossible. Expand to all if needed.
    for span in (12,24,70):
        pool={pt for pt in sources if max(pt)<=span}
        m=cp.CpModel()
        by_source=defaultdict(list)
        cell_users=defaultdict(list)
        charge=[]
        for x,y in product(range(1,min(span+9,68)+1),repeat=2):
            if x>67 or y>67:continue
            if x>9 and y>9:continue
            footprint={(x+i,y+j) for i,j in product(range(3),repeat=2)}
            if footprint&sources:continue
            choices=[]
            for s,t in sorted(pool):
                dist=abs(s-min(max(s,x),x+2))+abs(t-min(max(t,y),y+2))
                if dist>8:continue
                v=m.new_bool_var('')
                choices.append(v)
                by_source[s,t].append(v)
                charge.append((dist-1)*v)
            if choices:
                use=m.new_bool_var('')
                m.add(sum(choices)==use)
                for p in footprint:cell_users[p].append(use)
        for p in pool:m.add_exactly_one(by_source[p])
        for occ in cell_users.values():m.add_at_most_one(occ)
        m.add(sum(charge)<=7)
        solver=cp.CpSolver();solver.parameters.num_workers=1
        status=solver.solve(m)
        if status==cp.INFEASIBLE:return span,len(pool),solver.status_name(status)
    raise AssertionError('没有排除')
if __name__=='__main__':
    for gap,sources in tilings():
        print(gap,verify(sources),flush=True)
