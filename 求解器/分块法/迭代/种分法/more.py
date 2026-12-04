from seeds import *
def stagger(case,swap=False):
 z=Plan(case,'两级错配' if not swap else '上下游成对');n=z.p['规格'][D];h=z.h
 heights=[h//2,h-h//2] if n==4 else [6,h-6]
 for j,(nn,hh) in enumerate(zip([n//2,n-n//2],heights)):
  y=heights[0]*j;a,b=f'前{j}',f'后{j}';s=nn if not swap else max(0,2*nn-1)
  x=round((2*nn+s)*9/(69*nn)*z.w)
  z.tile(a,0,y,x,hh,{A:2*nn,B:s})
  z.tile(b,x,y,z.w-x,hh,{B:2*nn-s,C:nn,D:nn})
  z.flow('左',a,O,2*nn);z.flow(a,b,'蓝铁块',2*nn-s);z.flow(a,b,F,s)
  z.flow('上' if j==0 else '后0',b,P,n if j==0 else nn)
  z.flow(b,'右',S,nn)
 z.save()
def offsetbeta(pw):
 z=Plan('乙26x36',f'方田错行{pw}')
 for j in range(2):
  a,b,c,t=[f'{s}{j}' for s in ['上钢','下钢','右钢','田']]
  y=j*18;x=26-pw
  z.tile(a,0,y,x,9,group);z.tile(b,0,y+9,x,9,group)
  z.tile(t,x,y,pw,10,plant);z.tile(c,x,y+10,pw,8,group)
  z.flow(a,b,O);z.flow(b,c,O,2)
  z.flow(t,a,P);z.flow(t,b,P);z.flow(t,c,P)
  z.flow(a,t,S);z.flow(b,c,S);z.flow(t,'右',S);z.flow(c,'右',S,2)
 z.save()
if __name__=='__main__':
 for c in ['甲4-23x24','甲4-21x21','甲4-20x19','甲4-19x18','甲3-17x17']:stagger(c)
 offsetbeta(12);offsetbeta(13)
