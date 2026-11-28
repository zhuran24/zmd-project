# Independent per-line DP lower bound on X0+Y0; each line may use all limited resources independently (sound, weaker).
import sys
from 周边 import polecap, jmax, rect_hits_Q, inQ, valid
INF=10**9
def lines(Q):
    a,b,W,H=Q; L=[]
    L.append(('R',lambda t,j:(70-j,t),range(1,70)))
    L.append(('T',lambda t,j:(t,70-j),range(1,70)))
    L.append(('B',lambda t,j,b=b:(t,b-j),range(a,a+W)))
    if b+H<=69: L.append(('U',lambda t,j,bb=b+H:(t,bb+j-1),range(a,a+W)))
    L.append(('L',lambda t,j,a=a:(a-j,t),range(b,b+H)))
    if a+W<=69: L.append(('Rr',lambda t,j,aa=a+W:(aa+j-1,t),range(b,b+H)))
    return L
def rect_of(cell,t0,t1,d):
    xs=[];ys=[]
    for t in (t0,t1):
        for j in (1,d):
            x,y=cell(t,j); xs.append(x); ys.append(y)
    return min(xs),min(ys),max(xs)-min(xs)+1,max(ys)-min(ys)+1
TYPES=[('m',3,3,'AN'),('m',5,5,'AN'),('m',4,6,'A'),('m',6,4,'N'),('c',9,9,'AN'),('f3',3,3,''),('f5',5,5,''),('p',2,2,'')]
def line_lb(Q,cell,rng,P,k3,k5):
    J=jmax(P); defbud=23*P-217
    tmin,tmax=rng[0],rng[-1]
    lo,hi=tmin-9,tmax+10
    def w(t):
        if tmin<=t<=tmax:
            x,y=cell(t,1); return 0 if inQ(Q,x,y) else 1
        return 0
    starts={}
    for kind,ln,d,axes in TYPES:
        if kind=='f3' and not k3: continue
        if kind=='f5' and not k5: continue
        for s in range(tmin-ln+1,tmax+1):
            x,y,ww,hh=rect_of(cell,s,s+ln-1,d)
            if x<1 or y<1 or x+ww-1>69 or y+hh-1>69 or rect_hits_Q(Q,x,y,ww,hh): continue
            if kind in('m','c'):
                for ax in axes:
                    if ax=='A':
                        if kind=='m':
                            Vh=[j for j in range(1,d+1) if valid(Q,*cell(s-1,j))]
                            Vt=[j for j in range(1,d+1) if valid(Q,*cell(s+ln,j))]
                            if not Vh or not Vt: continue
                            eta,tau=max(Vh),max(Vt)
                        else:
                            if not all(valid(Q,*cell(s-1,j)) and valid(Q,*cell(s+ln,j)) for j in (2,5,8)): continue
                            eta=tau=2
                    else:
                        if kind=='m':
                            if not any(valid(Q,*cell(t,0)) for t in range(s,s+ln)): continue
                            if not any(valid(Q,*cell(t,d+1)) for t in range(s,s+ln)): continue
                        else:
                            if not all(valid(Q,*cell(s+o,0)) and valid(Q,*cell(s+o,d+1)) for o in (1,4,7)): continue
                        eta=tau=99
                    starts.setdefault(s,[]).append((ln,d,eta,tau,(1 if kind=='c' else 0,0,0,0,0)))
            elif kind=='p':
                cap,isj=polecap(Q,x,y)
                if isj and J==0: continue
                df=23-cap
                if df>defbud: continue
                starts.setdefault(s,[]).append((ln,d,99,99,(0,0,0,1 if isj else 0,df)))
            else:
                starts.setdefault(s,[]).append((ln,d,99,99,(0,1 if kind=='f3' else 0,1 if kind=='f5' else 0,0,0)))
    lim=(1,k3,k5,J,defbud)
    dp={lo:{(0,99,0,0,0,0,0):0}}
    for t in range(lo,hi):
        cur=dp.pop(t,{})
        if not cur: continue
        nxt=dp.setdefault(t+1,{})
        wt=w(t)
        for st,c in cur.items():
            k=(0,99)+st[2:]
            if nxt.get(k,INF)>c+wt: nxt[k]=c+wt
        for (ln,d,eta,tau,res) in starts.get(t,[]):
            tgt=dp.setdefault(t+ln,{})
            for st,c in cur.items():
                dprev,tp=st[0],st[1]
                if dprev and (dprev>=eta or d>=tp): continue
                r=tuple(st[2+i]+res[i] for i in range(5))
                if any(r[i]>lim[i] for i in range(5)): continue
                k=(d,tau)+r
                if tgt.get(k,INF)>c: tgt[k]=c
    return min(dp[hi].values())
def lb(Q,P,k3,k5):
    return sum(line_lb(Q,cell,rng,P,k3,k5) for _,cell,rng in lines(Q)), [ (n,line_lb(Q,cell,rng,P,k3,k5)) for n,cell,rng in lines(Q)]
if __name__=='__main__':
    a,b,W,H,P,k3,k5=map(int,sys.argv[1:8]); print(lb((a,b,W,H),P,k3,k5))
