from replay import *
d=ROOT/'甲4-23x24/两级错配';k='后1';q=read(d/'分法.json')['叶'][k]
st=check(q,d/'定边加提示'/k,merge_hint(q,[sol(d/'边段均排'/k)]),False)[1]
print(st)
