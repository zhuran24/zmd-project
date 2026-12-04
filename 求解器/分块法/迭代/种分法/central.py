from seeds import *
z=Plan('乙26x36','研磨贴田')
for j in range(2):
 y=j*18;t,g,end=[f'{s}{j}' for s in ('田','双磨','钢')]
 z.tile(t,16,y,10,12,plant)
 z.tile(g,10,y,6,12,{C:2})
 z.tile(end,10,y+12,16,6,{C:1,D:3})
 for i in range(3):
  k='前'+str(3*j+i)
  z.tile(k,0,y+6*i,10,6,{A:2,B:2});z.flow(k,g if i<2 else end,F,2)
 z.flow(t,g,P,2);z.flow(t,end,P);z.flow(g,end,'致密蓝铁粉末',2);z.flow(end,'右',S,3)
z.save()
