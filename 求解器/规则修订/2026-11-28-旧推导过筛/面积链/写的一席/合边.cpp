// 对第一道筛留下的坐标，把各边的核心、自由机身、桩及容量亏额一起记账。
#define LINE_LIBRARY
#include "边线.cpp"
#include <sstream>
using RKey=array<int,4>;
RKey key(Rect r){return {r.x,r.y,r.w,r.h};}
struct Site {int x,y,ix,iy;}; // ix/iy: +1 if a covering square starts here, -1 if it ends here
struct Segment {bool outer;Line line;};
struct Quotas{int c,s,m,j,l;};
using Cost=short;
const Cost BIG=30000;
struct End {int depth,tail;vector<Cost> cost;};
int chain(const vector<Segment>& seq,Quotas n,int stop){
 int L=n.l+1,J=(n.j+1)*L,M=(n.m+1)*J,S=(n.s+1)*M,N=(n.c+1)*S;
 vector<Cost> start(N,BIG);start[0]=0;
 map<array<int,5>,vector<pair<int,int>>> shifts;
 for(auto &s:seq){
  auto &line=s.line;
  vector<vector<End>> ending(line.last+1);
  ending[line.first].push_back({0,12,move(start)});
  for(int i=line.first;i<line.last;i++){
   auto push=[&](int next,int dep,int head,int tail,int gap,array<int,5> change){
    auto [f,fresh]=shifts.try_emplace(change);
    if(fresh){
     auto [c,sm,md,j,l]=change;
     for(int r=0;r<N;r++){
      if(r/S+c>n.c || r%S/M+sm>n.s || r%M/J+md>n.m || r%J/L+j>n.j || r%L+l>n.l)continue;
      f->second.emplace_back(r,r+c*S+sm*M+md*J+j*L+l);
     }
    }
    if(f->second.empty())return;
    int idx=0;
    while(idx<(int)ending[next].size() &&
          (ending[next][idx].depth!=dep||ending[next][idx].tail!=tail))idx++;
    if(idx==(int)ending[next].size())ending[next].push_back({dep,tail,vector<Cost>(N,BIG)});
    auto &out=ending[next][idx].cost;
    for(auto &e:ending[i])if(e.depth<head && dep<e.tail){
     for(auto [r,d]:f->second)if(e.cost[r]<=stop)
        out[d]=min<int>(out[d],e.cost[r]+gap);
    }
   };
   push(i+1,0,12,12,line.gap[i]/SCALE,{0,0,0,0,0});
   for(auto &p:line.start[i]){
    auto b=p.body;
    bool edge=p.kind==Pole && (b.x==1||b.y==1||b.x==68||b.y==68);
    int kPenalty=(s.outer&&edge&&min(b.x,b.y)>1)?2:0;
    push(p.next,p.depth,p.head,p.tail,kPenalty,{p.kind==Core,p.kind==Free3,p.kind==Free5,edge,p.loss});
   }
  }
  start.assign(N,BIG);
  for(auto &e:ending[line.last])for(int i=0;i<N;i++)start[i]=min(start[i],e.cost[i]);
  if(*min_element(start.begin(),start.end())>stop)return stop+1;
 }
 return min<int>(stop+1,*min_element(start.begin(),start.end()));
}
struct Audit{
 Rect q;int p,j,sm,md,budget;
 vector<Site> sites;
 vector<Rect> fixed,empty;
 int best=1000,branches=0;
 Audit(Rect box,int p_,int j_,int s_,int m_,int b_):q(box),p(p_),j(j_),sm(s_),md(m_),budget(b_){
  int a=q.x,b=q.y,r=a+q.w,t=b+q.h;
  if(!q.has(69,69))sites.push_back({69,69,-1,-1});
  if(r==70){sites.push_back({69,b-1,-1,-1});if(t<70)sites.push_back({69,t,-1,1});}
  if(t==70){sites.push_back({a-1,69,-1,-1});if(r<70)sites.push_back({r,69,1,-1});}
 }
 void assess(){
  int small=sm,medium=md,edges=j,loss=23*p-217,paid=0;
  for(Rect b:fixed){
   if(b.w==3)small--;if(b.w==5)medium--;
   if(b.w==2){edges--;loss-=23-cap(b,q);if(min(b.x,b.y)>1)paid+=2;}
  }
  if(min({small,medium,edges,loss})<0)return;
  branches++;
  vector<Segment> outer,inner;
  array<set<RKey>,5> xs,ys;
  int budgetLeft=budget-paid;
  if(budgetLeft<0)return;
  for(int flip=0;flip<=1;flip++){
   for(int side=0;side<=2;side++){
    Rect local=flip?q.flip():q;
    auto &src=make_line(local,side,none,small,medium,edges>0,edges>0||side!=0).line;
    if(src.first==src.last)continue;
    Line dest;dest.first=src.first;dest.last=src.last;dest.gap=src.gap;
    int v=side==0?69:side==1?local.y-1:local.y+local.h;
    for(int u=src.first;u<src.last;u++){
     int x=flip?v:u,y=flip?u:v;
     for(auto f:fixed)if(f.has(x,y))dest.gap[u]=0;
     for(auto a:src.start[u]){
      Rect body=flip?a.body.flip():a.body;
      bool skip=false;
      for(auto z:fixed)if(body.intersects(z))skip=true;
      for(auto z:empty)if(body.intersects(z))skip=true;
      if(skip)continue;
      dest.start[u].push_back(a);
      (side==0?xs:ys)[a.kind].insert(key(body));
     }
    }
    (side==0?outer:inner).push_back({side==0,move(dest)});
   }
  }
  auto common=[&](Kind k){
   for(auto v:xs[k])if(ys[k].count(v))return 1;
   return 0;
  };
  Quotas n={1,small,medium,edges,loss};
  int x=chain(outer,n,budgetLeft);
  if(x>budgetLeft){best=min(best,budget+1);return;}
  int y=chain(inner,n,budgetLeft-x);
  if(x+y>budgetLeft){best=min(best,budget+1);return;}
  n.c*=1+common(Core);n.s*=1+common(Free3);n.m*=1+common(Free5);
  int poleFactor=1+common(Pole);
  n.j*=poleFactor;n.l*=poleFactor;
  outer.insert(outer.end(),make_move_iterator(inner.begin()),make_move_iterator(inner.end()));
  int together=chain(outer,n,budgetLeft);
  best=min(best,paid+max(x+y,together));
 }
 void branch(size_t i){
  if(i==sites.size()){assess();return;}
  auto [x,y,ix,iy]=sites[i];
  for(auto f:fixed)if(f.has(x,y)){branch(i+1);return;}
  empty.push_back({x,y,1,1});branch(i+1);empty.pop_back();
  for(int k:{2,3,5}){
   if((k==2&&!j)||(k==3&&!sm)||(k==5&&!md))continue;
   Rect r={ix==1?x:x+1-k,iy==1?y:y+1-k,k,k};
   if(r.x<1||r.y<1||r.x+k>70||r.y+k>70||r.intersects(q))continue;
   bool ok=true;for(auto f:fixed)if(r.intersects(f))ok=false;
   for(auto e:empty)if(r.intersects(e))ok=false;
   if(ok){fixed.push_back(r);branch(i+1);fixed.pop_back();}
  }
 }
};
int main(){
 string name;int a,b,w,h,p,j,sm,md,budget;
 while(cin>>name>>a>>b>>w>>h>>p>>j>>sm>>md>>budget){
  Audit audit({a,b,w,h},p,j,sm,md,budget);audit.branch(0);
  cout<<name<<" "<<a<<","<<b<<" "<<w<<"x"<<h<<" P"<<p<<" J<="<<j<<" budget "<<budget
      <<" branches "<<audit.branches<<" lb "<<min(budget+1,audit.best)
      <<" "<<(audit.best>budget?"排除":"保留")<<endl;
  pool.clear();
 }
}
