// 独立松弛。在一条贴边线上用最短路计缺口，将有限物体数与桩亏额用整数价格计账。
#include <algorithm>
#include <array>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <iostream>
#include <map>
#include <set>
#include <string>
#include <tuple>
#include <vector>
using namespace std;
const int SCALE=8, INF=100000;
struct Rect {
 int x,y,w,h;
 bool has(int i,int j) const {return x<=i && i<x+w && y<=j && j<y+h;}
 bool intersects(Rect b) const {return x<b.x+b.w && b.x<x+w && y<b.y+b.h && b.y<y+h;}
 Rect flip()const{return {y,x,h,w};}
};
const Rect none={-100,-100,0,0};
enum Kind {Machine,Core,Free3,Free5,Pole};
struct Piece {int next,depth,head,tail,loss; Kind kind; Rect body;};
struct Line{
 int first=0,last=0;
 array<vector<Piece>,71> start;
 array<int,70> gap{};
};
// Count nonempty groups of possible lower-left corners of 3-by-3 subblocks.
// Nine partitions, each group is represented by an integer bit in one of two words.
int cap(Rect p,Rect q) {
 int x=p.x,y=p.y;
 int edge=(x==1||x==68)+(y==1||y==68);
 int best=edge==2?8:edge==1?13:23;
 for(int k=0;k<2;k++){
  if(q.x<=p.x-5&&p.x+6<q.x+q.w){
   int g=max(q.y-p.y-2,p.y-q.y-q.h);
   const int caps[]={13,14,14,17,18,19,22};
   if(0<=g && g<=6)best=min(best,caps[g]);
  }
  q=q.flip();p=p.flip();
 }
 // Normalized distances: only the 14-by-14 window matters for candidate starts.
 typedef array<int,8> CKey;
 static map<CKey,int> memo;
 auto clip=[](int a){return clamp(a,-9,9);};
 CKey key={min(x-1,8),min(68-x,8),min(y-1,8),min(68-y,8),
           clip(q.x-x),clip(q.x+q.w-x),clip(q.y-y),clip(q.y+q.h-y)};
 auto found=memo.find(key);if(found!=memo.end())return min(best,found->second);
 int ans=25;
 for(int s=0;s<3;s++)for(int t=0;t<3;t++){
  unsigned long long groups=0;
  for(int i=max(1,x-7);i<=min(67,x+6);i++)for(int j=max(1,y-7);j<=min(67,y+6);j++){
   Rect block={i,j,3,3};
   if(block.intersects(q)||block.intersects(p))continue;
   int bit=((i-x+7+s)/3)*6+(j-y+7+t)/3;
   groups|=1ULL<<bit;
  }
  ans=min(ans,__builtin_popcountll(groups));
 }
 memo[key]=ans;return min(best,ans);
}
struct Prices {int core,free3,free5,pole,loss;};
using LineKey=array<int,12>;
struct Track {Line line;map<array<int,5>,int> table;};
map<LineKey,Track> pool;
Track& make_line(Rect q, int side,Rect fixed,int free3,int free5,bool edgepole,bool poles) {
 // side 0 = outer top, 1 = lower side of Q, 2 = upper side of Q.
 int v=side==0?69:(side==1?q.y-1:q.y+q.h);
 int lo=side==0?1:q.x,hi=side==0?70:q.x+q.w;
 // Outer side too far away to interact with Q, even in a pole capacity calculation.
 if(side==0 && 70-(q.y+q.h)>=17)q=none;
 LineKey key={q.x,q.y,q.w,q.h,side,fixed.x,fixed.y,fixed.w,free3>0,free5>0,edgepole,poles};
 auto [it,created]=pool.try_emplace(key);
 if(!created)return it->second;
 Line &l=it->second.line;
 if(v>=70)return it->second;
 l.first=lo;l.last=hi;
 auto open=[&](int i,int j){return i>=1&&i<70&&j>=1&&j<70&&!q.has(i,j)&&!fixed.has(i,j);};
 for(int i=lo;i<hi;i++)l.gap[i]=(fixed.has(i,v)||q.has(i,v))?0:SCALE;
 auto add=[&](Kind kind,int w,int h,int axis){
  int y=side==2?v:v+1-h;
  if(y<1||y+h>70)return;
  for(int x=max(1,lo+1-w);x<hi&&x+w<=70;x++){
   Rect b={x,y,w,h};
   if(b.intersects(q)||b.intersects(fixed))continue;
   int hd=12,tl=12;
   if(kind==Machine||kind==Core){
    bool ok=true;
    for(int e=0;e<2;e++){
     int sideLen=axis==0?h:w,usable=0;
     for(int z=0;z<sideLen;z++){
      if(kind==Core && z%3!=1)continue;
      int i=axis==0?(e?x+w:x-1):x+z;
      int j=axis==0?y+z:(e?y+h:y-1);
      if(open(i,j))usable=max(usable,axis==0?(side==2?z+1:h-z):1);
      else if(kind==Core)ok=false;
     }
     if(!usable)ok=false;
     if(axis==0)(e?tl:hd)=kind==Core?2:usable;
    }
    if(!ok)continue;
   }
   bool edge=(x==1||x+w==70||y==1||y+h==70);
   if(kind==Pole&&edge&&!edgepole)continue;
   int deficit=kind==Pole?23-cap(b,q):0;
   l.start[max(x,lo)].push_back({min(x+w,hi),h,hd,tl,deficit,kind,b});
  }
 };
 for(int axis:{0,1}){add(Machine,3,3,axis);add(Machine,5,5,axis);add(Core,9,9,axis);}
 add(Machine,4,6,0);add(Machine,6,4,1);
 if(free3)add(Free3,3,3,-1);
 if(free5)add(Free5,5,5,-1);
 if(poles)add(Pole,2,2,-1);
 return it->second;
}
int solve_line(Track& t,Prices c){
 array<int,5> key={c.core,c.free3,c.free5,c.pole,c.loss};
 auto f=t.table.find(key);if(f!=t.table.end())return f->second;
 auto &l=t.line;
 // The last body's depth and the greatest depth permitted for its touching neighbour.
 // Maintain the cost of admissible predecessors of every (new depth, new head threshold).
 typedef array<array<int,13>,10> State;
 vector<State> dp(l.last+1);
 for(auto &s:dp)for(auto &row:s)row.fill(INF);
 for(auto &row:dp[l.first])row.fill(0);
 auto extend=[&](int pos,int depth,int tail,int cost){
  if(cost>=INF)return;
  for(int h: {2,3,4,5,6,9})if(h<tail)
    for(int head=depth+1;head<=12;head++)dp[pos][h][head]=min(dp[pos][h][head],cost);
  dp[pos][0][12]=min(dp[pos][0][12],cost);
 };
 for(int i=l.first;i<l.last;i++){
  extend(i+1,0,12,dp[i][0][12]+l.gap[i]);
  for(auto p:l.start[i]){
   int charge= p.kind==Core?c.core:p.kind==Free3?c.free3:p.kind==Free5?c.free5:
              p.kind==Pole?c.pole+p.loss*c.loss:0;
   extend(p.next,p.depth,p.tail,dp[i][p.depth][p.head]+charge);
  }
 }
 return t.table[key]=dp[l.last][0][12];
}
struct Test {string name;int cost,sm,med,low;};
struct Result{int seen=0,pass=0,minlb=INF;set<pair<int,int>> coords;};
#ifndef LINE_LIBRARY
int main(int argc,char** argv){
 vector<Test> cases={{"base",0,0,0,1092},{"shaper",34,1,0,1085},{"box",36,1,0,1083},
                     {"mix",70,2,0,1075},{"special",136,1,1,1060}};
 // Set level to zero for the inexpensive first pass, one for all prices.
 int level=argc>1?atoi(argv[1]):1;
 for(auto test:cases){
  int top=(4558-160-test.cost)/4;
  for(int A=top;A>=test.low;A--)for(int w=6;w*w<=A;w++){
   if(A%w||A/w>66)continue;
   int h=A/w;
   for(int P=10;14*P<=4558-4*A-test.cost;P++){
    int J=min({P,(23*P-217)/10,(54*P-520)/25});
    int budget=4558-4*A-16*P+2*J-test.cost;
    if(budget<0)continue;
    Result out;
    for(int a=4;a+w<=70;a++)for(int b=4;b+h<=70;b++){
     Rect q={a,b,w,h};int xclear=70-a-w,yclear=70-b-h;
     bool corner=(xclear==0&&yclear==0);
     int bestAny=INF;
     // At the two elbows of a top-right corner all in-production bodies and the core are impossible.
     vector<Rect> fixeds={none};
     if(corner&&P==10){
      for(int k:{3,5})if(k==3?test.sm:test.med){
       fixeds.push_back({a-k,70-k,k,k});fixeds.push_back({70-k,b-k,k,k});
      }
     }
     // Free bodies may occupy both elbows when there are two, so also include a branch
     // with no forced elbow state. In fact the generic no-fixed branch always allows this.
     for(Rect fixed:fixeds){
      int sm=test.sm-(fixed.w==3),md=test.med-(fixed.w==5);
      vector<Track*> X,Y;
      for(int flip=0;flip<2;flip++){
       for(int side=0;side<=2;side++){
        Track &t=make_line(q,side,fixed,sm,md,J>0,side!=0||J>0);
        (side==0?X:Y).push_back(&t);
       }
       q=q.flip();fixed=fixed.flip();
      }
      auto price_bound=[&](vector<Track*> const& lines,bool outer,int coreprice,int freeprice,int lp,int pp){
       int multiple=(outer&&!corner)?2:1;
       Prices c={coreprice,freeprice,freeprice,pp,lp};
       int cost=0;for(auto l:lines)cost+=solve_line(*l,c);
       return cost-coreprice-freeprice*(sm+md)*multiple-
              pp*(outer?J*multiple:P)-lp*(23*P-217)*multiple;
      };
      int lx=0,ly=0,global=0;
      for(int cp:{8,0,16})for(int fp:{16,0,8,24}){
       if(!sm&&!md&&fp!=0)continue;
       for(int pp: {0,8,16,24,40}) {
        if(!J&&pp!=0)continue;
        lx=max(lx,price_bound(X,true,cp,fp,0,pp));
       }
       for(int lp:{0,1,2,3,5,8}) {
        ly=max(ly,price_bound(Y,false,cp,fp,lp,0));
        // Distinct active bodies on both families when Q fills the top-right corner.
        // Share core count, but allow every free body in both families.
        if(corner){
         int cx=price_bound(X,true,cp,fp,0,J?16:0);
         int cy=price_bound(Y,false,cp,fp,lp,0);
         global=max(global,cx+cy+cp);
        }
       }
       if((lx+7)/8+(ly+7)/8>budget|| (global+7)/8>budget)goto enough;
       if(!level)goto enough;
      }
      enough:
      int lb=max((lx+7)/8+(ly+7)/8,(global+7)/8);
      bestAny=min(bestAny,lb);
     }
     out.minlb=min(out.minlb,bestAny);out.seen++;
     if(bestAny<=budget){out.pass++;out.coords.insert({a,b});}
    }
    cout<<test.name<<" "<<A<<" "<<w<<"x"<<h<<" P"<<P<<" J<="<<J<<" budget "<<budget
        <<" lb "<<out.minlb<<" pass "<<out.pass<<"/"<<out.seen;
    if(out.pass<=120){for(auto [a,b]:out.coords)cout<<" "<<a<<","<<b;}
    cout<<endl;
    pool.clear();
   }
  }
 }
}
#endif
