"""半件为一单位，穷举三格存货边，再合并同类各台的总进料。"""
from itertools import product
from fractions import Fraction
from math import ceil
from 数值 import weights,counts
rates={}
for flow in product(range(3),repeat=3):
    total=sum(flow)
    if total>4:continue
    active=[i for i,q in enumerate(flow) if q]
    weight=sum(flow[i]+flow[j] for i,j in zip(active,active[1:]))
    rates[total]=min(rates.get(total,100),weight)
dp={0:0}
for n in range(1,8):
    table={}
    for used,cost in dp.items():
        for z,v in rates.items():
            total=used+z
            table[total]=min(table.get(total,1000),cost+v)
    dp=table
    if n>=6:
        shaper=Fraction(dp[22],2)
        g,old,f,l=weights(counts)
        rounding=ceil(g+shaper+f+l)
        delta=4*9+rounding-ceil(g+old+f+l)
        print(n,'台可进料','塑形权重',shaper,'向上取整',rounding,'Δ',delta,
              'A=1085, P=10的预算',4558-160-4*1085-delta)

