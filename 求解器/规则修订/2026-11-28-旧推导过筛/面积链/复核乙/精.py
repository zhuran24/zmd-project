import sys, time
from ortools.sat.python import cp_model
import 周边
def decide(Q,P,k3,k5,budget,workers=8,tl=300,mode='feas'):
    m=周边.build(Q,P,k3,k5,budget=budget if mode=='feas' else None)
    s=cp_model.CpSolver(); s.parameters.num_workers=workers; s.parameters.max_time_in_seconds=tl
    t=time.time(); st=s.Solve(m)
    return s.StatusName(st), (s.ObjectiveValue() if mode!='feas' and st in (2,4) else None), (s.BestObjectiveBound() if mode!='feas' else None), round(time.time()-t,1)
if __name__=='__main__':
    a,b,W,H,P,k3,k5,bud=map(int,sys.argv[1:9]); mode=sys.argv[9] if len(sys.argv)>9 else 'feas'
    print(decide((a,b,W,H),P,k3,k5,bud,mode=mode,tl=float(sys.argv[10]) if len(sys.argv)>10 else 300))
