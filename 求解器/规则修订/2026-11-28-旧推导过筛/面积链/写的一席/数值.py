"""所有预算按整数或有理数计算。只读本程序，无外部数据依赖。"""
from collections import Counter
from fractions import Fraction as Q
from functools import cache
from itertools import combinations
from math import ceil

types = ('粉碎', '精炼', '研磨', '塑形', '配件', '种植', '采种', '封装', '灌装', '箱')
rates = (68, 51, Q(63,2), Q(11,2), 6, 32, 16, Q(3,5), Q(11,20))
counts = tuple(ceil(r*t) for r,t in zip(rates,(1,1,1,1,1,1,1,5,5)))+(0,)
areas = (9,9,24,9,9,25,25,24,24,9)
def weights(n):
    g,s,f,l=n[2],n[3],n[7],n[8]
    return (max(0,Q(379-8*g,2)), max(0,22-2*s),
            dict(zip(range(3,8),(24,18,10,6,2))).get(f,0),
            {3:14,4:6,5:2}.get(l,0))
def delta(n):
    return 4*sum((a-b)*k for a,b,k in zip(n,counts,areas))+ceil(sum(weights(n)))-ceil(sum(weights(counts)))
def jmax(p):
    return min(p,(23*p-217)//10,(54*p-520)//25)
def shift(i,k):
    return tuple(n+(k if j==i else 0) for j,n in enumerate(counts))
def products(a):
    return [(w,a//w) for w in range(6,67) if not a%w and w<=a//w<=66]
def band_sources(d):
    return {i+1+(i>=d) for i in range(0,69,3)}
def pole_table():
    hist=Counter()
    # Vertical+horizontal bands, both from index 1. A source is the midpoint of a 3-cell mouth.
    for u in range(0,70,3):
        for v in range(0,70,3):
            if u and v: continue
            src={(1,y) for y in band_sources(u)}|{(x,1) for x in band_sources(v)}
            assert len(src)==46
            # Starts on x=1 or y=1. Only cross-arm conflicts have starts within the 2x2 corner.
            starts=[(x,y) for x in range(1,69) for y in range(1,69) if min(x,y)==1]
            cells=lambda x,y: frozenset((x+i,y+j) for i in range(2) for j in range(2))
            pieces=[(x,y,cells(x,y)) for x,y in starts if not (cells(x,y)&src)]
            corner=[r for r in pieces if max(r[:2])<=2]
            arms=[r for r in pieces if max(r[:2])>2]
            best=0
            for k in range(len(corner)+1):
                for chosen in combinations(corner,k):
                    used=frozenset().union(*(r[2] for r in chosen))
                    if len(used)!=4*k: continue
                    take=sum(min(x,y)==1 for x,y in used)
                    for index in (0,1):
                        intervals=sorted(r[index] for r in arms if r[index]>2 and not used&r[2])
                        @cache
                        def best_suffix(i):
                            if i>=len(intervals): return 0
                            j=i+1
                            if j<len(intervals) and intervals[j]==intervals[i]+1: j+=1
                            return max(best_suffix(i+1),2+best_suffix(j))
                        take+=best_suffix(0)
                    best=max(take,best)
            d=max(u,v)
            h=9 if d in (0,69) else 2 if d in (3,66) else 0
            hist[h,best]+=1
    return hist

if __name__=='__main__':
    fixed=sum(n*a for n,a in zip(counts,areas))+9**2+2*23*3
    base=4*(70**2-fixed)-(273+312+307)-ceil(sum(weights(counts)))
    print('台数',counts,'分类',tuple(sum(n for n,a in zip(counts,areas) if a==k) for k in (9,25,24)))
    print('占地',fixed,4900-fixed,'权重',weights(counts),ceil(sum(weights(counts))),'面积常数',base)
    hist=pole_table()
    print('h,Kmax,排布数',sorted(hist.items()))
    transport=ceil(Q(312+307+273+ceil(sum(weights(counts)))+min(h-k for h,k in hist),4))
    print('T+F+E下限',transport,'A+4P上限',4900-fixed-transport)
    for i,name in enumerate(types):
        diff=[delta(shift(i,k+1))-delta(shift(i,k)) for k in range(20)]
        print(name,'首件、各步、尾部恒值',diff[0],diff[:17],diff[-1])
    print('P,Jmax,16P-2Jmax',[(p,jmax(p),16*p-2*jmax(p)) for p in range(10,15)])
    for name,cost,end in [('下限',0,1092),('加塑',34,1083),('普通小机或箱',36,1083),
                          ('箱塑',70,1075),('箱小',72,1075),('指定两机',136,1060)]:
        top=(base-160-cost)//4
        print(name,'标量',top,'无尺寸',[a for a in range(top,end-1,-1) if not products(a)])
        print('有尺寸',[(a,products(a)) for a in range(top,end-1,-1) if products(a)])
    visits=sum(map(Q,('34','18','34','34','18','31.5','21','21','11','11','11','17','17','9','5.5','6','5.5','0.6','0.55')))
    for a,fee in ((1092,0),(1085,34),(1085,36),(1083,34),(1083,36),(1075,70),(1075,72),(1060,136)):
        allowed={}
        for p in range(10,(base-4*a-fee)//14+1):
            values=[j for j in range(jmax(p)+1) if 4*a+16*p-2*j+fee<=base]
            if values:allowed[p]=(min(values),max(values))
        print('标量 P:J 范围',a,fee,allowed)
    print('旧档1044',products(1044),'>=三件/箱加大中机',(base-160-102)//4,(base-160-124)//4)
    for box in (0,1):
        flow=visits+(0 if box else 8)
        a=4900-fixed-40-9*box-ceil(flow)
        print('无桥 箱数下限',box,'访问',flow,'标量',a,'尺寸',products(a),'扣q',a-1,products(a-1))
