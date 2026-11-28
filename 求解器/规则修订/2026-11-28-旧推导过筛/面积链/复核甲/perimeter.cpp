// One relaxation for all sides: apportion each body's resource costs by the
// exact number of counting lines it meets. Integer dual prices give lower bounds.
#include <algorithm>
#include <array>
#include <cassert>
#include <iostream>
#include <vector>
using namespace std;
struct R {int x,y,w,h;
  int r()const{return x+w;} int t()const{return y+h;}
  R transpose()const{return {y,x,h,w};}
  bool at(int u,int v)const{return x<=u && u<r() && y<=v && v<t();}
  bool overlaps(R s)const{return x<s.r() && s.x<r() && y<s.t() && s.y<t();}
};
struct Line {R box; bool vertical, above;};
struct Step {int until,depth,left,right,kind,copies,edge,loss,kcost;};
struct Track {int lo,hi; array<int,71> skip{};array<vector<Step>,71> starts;};
struct Job {int w,h,p,budget,small,medium;};
int jmax(int p){return min({p,(54*p-520)/25,(23*p-217)/10});}
int power_loss(R p,R q){
  int sides=(p.x==1||p.x==68)+(p.y==1||p.y==68);
  int cap=sides==0?23:sides==1?13:8;
  for(int t=0;t<2;t++){
    if(q.x<=p.x-5 && p.x+6<q.r()){
      int g=max(q.y-p.t(),p.y-q.t());
      const int capacities[]={13,14,14,17,18,19,22};
      if(g>=0 && g<=6)cap=min(cap,capacities[g]);
    }
    q=q.transpose();p=p.transpose();
  }
  return 23-cap;
}
vector<Line> segments(R q){
  vector<Line> all;
  for(int flip=0;flip<2;flip++){
    for(int side=0;side<3;side++){
      int y=side==0?69:side==1?q.y-1:q.t();
      if(y==70)continue;
      R line=side==0?R{1,y,69,1}:R{q.x,y,q.w,1};
      all.push_back({flip?line.transpose():line,bool(flip),side==2});
    }
    q=q.transpose();
  }
  return all;
}
Track prepare(Line s, const vector<Line>& sides,R q,Job job){
  R grid=s.vertical?s.box.transpose():s.box;
  if(s.vertical)q=q.transpose();
  int v=grid.y;
  Track line;
  line.lo=grid.x;line.hi=grid.r();
  for(int i=line.lo;i<line.hi;i++)line.skip[i]=q.at(i,v)?0:12;
  auto valid=[q](int x,int y){return x>=1 && y>=1 && x<70 && y<70 && !q.at(x,y);};
  // kind 0 active, 1 core, 2 surplus small, 3 surplus medium, 4 pole.
  vector<array<int,4>> kinds={{0,3,3,0},{0,3,3,1},{0,5,5,0},{0,5,5,1},
    {0,4,6,0},{0,6,4,1},{1,9,9,0},{1,9,9,1},{4,2,2,0}};
  if(job.small)kinds.push_back({2,3,3,0});
  if(job.medium)kinds.push_back({3,5,5,0});
  for(auto [kind,w,h,axis]:kinds){
    int y=s.above?v:v-h+1;
    for(int x=max(1,grid.x-w+1);x<=min(70-w,grid.r()-1);x++){
      R p={x,y,w,h};
      if(y<1 || p.t()>70 || p.overlaps(q))continue;
      int limit[2]={10,10};
      bool allowed=true;
      if(kind<=1){
        for(int end=0;end<2;end++){
          int count=0, clearance=kind==0?0:10;
          for(int off=0;off<(axis?w:h);off++){
            if(kind==1 && off%3!=1)continue;
            int u=axis?x+off:(end?p.r():x-1);
            int t=axis?(end?p.t():y-1):y+off;
            if(!valid(u,t))continue;
            count++;
            if(axis==0){
              int depth=s.above?off+1:h-off;
              clearance=kind==0?max(clearance,depth):min(clearance,depth);
            }
          }
          if(count<(kind==0?1:3))allowed=false;
          if(axis==0)limit[end]=clearance;
        }
      }
      if(!allowed)continue;
      int edge=0,loss=0,kcost=0,mult=1;
      if(kind){
        R actual=s.vertical?p.transpose():p;
        mult=0;
        for(auto z:sides)mult+=actual.overlaps(z.box);
        assert(mult>=1);
        if(kind==4){
          edge=x==1||x==68||y==1||y==68;
          loss=power_loss(p,q);
          if((edge && !jmax(job.p)) || loss>23*job.p-217)continue;
          kcost=2*(edge && x>1 && y>1);
        }
      }
      Step a={min(grid.r(),p.r()),h,limit[0],limit[1],kind,mult,edge,loss,kcost};
      line.starts[max(grid.x,p.x)].push_back(a);
    }
  }
  return line;
}
struct Prices {int core,free3,free5,edge,loss;};
int line_bound(Track const& t,Prices c){
  // DP over the last interval. A gap is an interval of depth zero.
  const int inf=1000000;
  struct End {int depth,right,cost;};
  array<vector<End>,71> ends;
  ends[t.lo].push_back({0,10,0});
  for(int i=t.lo;i<t.hi;i++){
    int best=inf;
    for(auto e:ends[i])best=min(best,e.cost);
    ends[i+1].push_back({0,10,best+t.skip[i]});
    for(const auto &s:t.starts[i]){
      int bestbefore=inf;
      for(auto e:ends[i])if(e.depth<s.left && s.depth<e.right)bestbefore=min(bestbefore,e.cost);
      if(bestbefore==inf)continue;
      int fee=(s.kind==1?c.core:s.kind==2?c.free3:s.kind==3?c.free5:0)
             +s.edge*c.edge+s.loss*c.loss+s.kcost*12;
      int val=bestbefore+fee/s.copies;
      auto &dest=ends[s.until];
      bool duplicate=false;
      for(auto &e:dest)if(e.depth==s.depth && e.right==s.right){e.cost=min(e.cost,val);duplicate=true;break;}
      if(!duplicate)dest.push_back({s.depth,s.right,val});
    }
  }
  int best=inf;
  for(auto e:ends[t.hi])best=min(best,e.cost);
  return best;
}
int certify(int a,int b,Job j){
  R q={a,b,j.w,j.h};
  auto lines=segments(q);
  vector<Track> tracks;
  for(auto line:lines)tracks.push_back(prepare(line,lines,q,j));
  int best=0;
  vector<Prices> prices={{12,24,24,12,3},{18,24,24,24,4},{12,24,24,0,2},{24,36,36,24,6},{0,0,0,0,0}};
  for(int loss:{0,1,2,3,4,5,6,8,12})for(int core:{0,9,18,24,36}){
    for(int freecost:{0,12,24,36,48}){
      if(!j.small&&!j.medium&&freecost)continue;
      prices.push_back({core,freecost,freecost,0,loss});
      if(jmax(j.p))prices.push_back({core,freecost,freecost,24,loss});
    }
  }
  for(auto c:prices){
    int bound=-c.core-j.small*c.free3-j.medium*c.free5-jmax(j.p)*c.edge-(23*j.p-217)*c.loss;
    for(auto &t:tracks)bound+=line_bound(t,c);
    best=max(best,(bound+11)/12);
    if(best>j.budget)break;
  }
  return best;
}
int main(int argc,char **argv){
  if(argc!=7)return 2;
  Job job={atoi(argv[1]),atoi(argv[2]),atoi(argv[3]),atoi(argv[4]),atoi(argv[5]),atoi(argv[6])};
  int total=0,open=0,minlb=100000;
  for(int a=4;a+job.w<=70;a++)for(int b=4;b+job.h<=70;b++){
    int value=certify(a,b,job);
    total++;minlb=min(minlb,value);
    if(value<=job.budget){
      cout<<a<<" "<<b<<" "<<job.w<<" "<<job.h<<" "<<job.p<<" "<<job.budget<<" "<<job.small<<" "<<job.medium<<" "<<value<<"\n";
      open++;
    }
  }
  cerr<<job.w<<" "<<job.h<<" "<<job.p<<" "<<job.budget<<" "<<job.small<<" "<<job.medium
      <<" starts "<<total<<" local "<<open<<" minlb "<<minlb<<"\n";
}
