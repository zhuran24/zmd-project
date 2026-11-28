from fractions import Fraction as Fr
from math import ceil, floor
# machine minima & sizes
mins={'粉':68,'精':51,'研':32,'塑':6,'配':6,'种':32,'采':16,'封':3,'灌':3}
size={'粉':9,'精':9,'研':24,'塑':9,'配':9,'种':25,'采':25,'封':24,'灌':24}
foot=sum(mins[k]*size[k] for k in mins); print('min footprint',foot, 'fixed',foot+46*3+81, 'T+F+A+4P+E=',4900-foot-138-81)
def f(n):
    fy=max(Fr(0),Fr(379-8*n['研'],2))
    fs=max(0,22-2*n['塑'])
    fe={3:24,4:18,5:10,6:6,7:2}.get(n['封'],0)
    fg={3:14,4:6,5:2}.get(n['灌'],0)
    return fy+fs+fe+fg
def Delta(n,boxes=0):
    E=sum((n[k]-mins[k])*size[k] for k in n)+9*boxes
    return 4*E+ceil(f(n))-110
print('Omega min',f(mins),ceil(f(mins)))
for k in mins:
    seq=[]
    for add in range(1,25):
        n=dict(mins); n[k]+=add; m=dict(mins); m[k]+=add-1
        seq.append(Delta(n)-Delta(m))
    print(k,seq[:18],'min',min(seq))
print('box',Delta(mins,1))
def j(P): return max(0,min(P,(23*P-217)//10,(54*P-520)//25))
print([(P,j(P),16*P-2*j(P)) for P in range(10,16)])
def pairs(A): return [(w,A//w) for w in range(6,int(A**.5)+1) if A%w==0 and A//w<=66]
cases={'base':0,'shaper':34,'small/box':36,'box+shaper':70,'box+small':72,'2shaper':68,'special':Delta({**mins,'粉':69,'采':17})}
for name,D in cases.items():
    top=(4398-D)//4
    print(name,D,'scalar',top,[(A,pairs(A),{P:(max(0,ceil((4*A+16*P+D-4558)/2)),j(P)) for P in range(10,14) if max(0,ceil((4*A+16*P+D-4558)/2))<=j(P)}) for A in range(top,1055,-1) if pairs(A)][:6])
for A in (1036,1035,1034,1044): print(A,pairs(A))
