// Joint placement and routing of rectangles on a bounded grid. All sizes,
// source locations, material nets and output counts come from the problem state.
#include <algorithm>
#include <array>
#include <chrono>
#include <cstdlib>
#ifdef __linux__
#include <csignal>
#include <sys/prctl.h>
#include <unistd.h>
#endif
#include <cmath>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <numeric>
#include <queue>
#include <random>
#include <string>
#include <vector>
using namespace std;
using Clock=chrono::steady_clock;
mt19937 rng;
int ri(int n){return int(rng()%n);}
double rnd(){return (rng()+.5)/(double(rng.max())+1);}
enum class Objective { Skyline, Rect, Fit };
Objective objective=Objective::Skyline;
bool fixedInterfaces=false;
int desiredWidth=0;
bool intensive=false;
bool bendPins=false;
int cutAxis=-1,cutAt=-1;
int directMode=2; bool allowBoundaryBridge=true; bool ignorePower=false;
bool softRoutes=false; double conflictWeight=25;
// Motion is an explicit property of the request. A core and its mouths
// form one rigid assembly. Other type-5 obstacles never become movable.
struct FacilityMotion{
    int core=-1,reserve=-1;
    bool rotate=false,fullWalls=false;
    int ox=0,oy=0,rootW=0,rootH=0;
    bool enabled() const {return core>=0 || reserve>=0;}
} motion;
int stride,xmax,low,high,rightEdge,gridSize,dx[4],xstep[4]={0,1,0,-1},ystep[4]={-1,0,1,0};
int at(int x,int y){return (y-low+1)*stride+x+1;}
int xx(int c){return c%stride-1;}
int yy(int c){return c/stride-1+low;}
int dir(int c,int e){int a=e-c;return a==-stride?0:a==1?1:a==stride?2:3;}
struct Body{
    int type,x,y,bw,bh,d;
    int w() const{return d%2?bh:bw;}
    int h() const{return d%2?bw:bh;}
    int x2()const{return x+w()-1;}
    int y2()const{return y+h()-1;}
};
struct Net {int a,b,mat;vector<int> path;};
struct State{
    vector<Body> body;vector<Net> nets;
    vector<int> depths,unpowered,missing,congested;
    int rect=0,sky=0,length=0,crosses=0,poles=0,conflicts=0,cut=0;
    double score=0;
};
bool overlaps(const Body&a,const Body&b){return a.type<10 && b.type<10 && a.x<=b.x2()&&b.x<=a.x2()&&a.y<=b.y2()&&b.y<=a.y2();}
bool hits(int c,const Body&u){return xx(c)>=u.x&&xx(c)<=u.x2()&&yy(c)>=u.y&&yy(c)<=u.y2();}
bool supplies(const Body&p,const Body&u){return p.x-5<=u.x2()&&u.x<=p.x2()+5&&p.y-5<=u.y2()&&u.y<=p.y2()+5;}
void read_state(string path,State&s){
    ifstream f(path);int n,m;f>>xmax>>low>>high>>n>>m;
    if(!f)throw runtime_error("state header");
    stride=xmax+3;gridSize=(high-low+2)*stride;dx[0]=-stride;dx[1]=1;dx[2]=stride;dx[3]=-1;
    for(int i=0;i<n;i++){Body b;f>>b.type>>b.x>>b.y>>b.bw>>b.bh>>b.d;s.body.push_back(b);}
    for(int i=0;i<m;i++){Net n;int l;f>>n.a>>n.b>>n.mat>>l;while(l--){int x,y;f>>x>>y;n.path.push_back(at(x,y));}s.nets.push_back(n);}
    if(!f)throw runtime_error("state records");
    string marker;
    if(f>>marker){
        if(marker!="MOTION" || !(f>>motion.core>>motion.reserve>>motion.rotate
                >>motion.fullWalls>>motion.ox>>motion.oy>>motion.rootW>>motion.rootH))
            throw runtime_error("invalid facility motion");
        for(auto [i,type]:{pair{motion.core,6},pair{motion.reserve,5}})
            if(i < -1 || i>=n || (i>=0 && s.body[i].type!=type))
                throw runtime_error("invalid facility index");
    }
}
void save(const State&s,string path){
    ofstream f(path+".new");f<<xmax<<" "<<low<<" "<<high<<" "<<s.body.size()<<" "<<s.nets.size()<<"\n";
    for(auto&b:s.body)f<<b.type<<" "<<b.x<<" "<<b.y<<" "<<b.bw<<" "<<b.bh<<" "<<b.d<<"\n";
    for(auto&n:s.nets){f<<n.a<<" "<<n.b<<" "<<n.mat<<" "<<n.path.size();
        for(int c:n.path)f<<" "<<xx(c)<<" "<<yy(c);f<<"\n";}
    f.close();filesystem::rename(path+".new",path);
}
struct Grid{
    vector<int> mask; // -1 = solid; other values are used belt sides (N/E/S/W bits).
    vector<unsigned char> portUsed;
    Grid(const State&s):mask(gridSize,-1),portUsed(gridSize*4,0){
        for(int y=low;y<high;y++)fill(mask.begin()+at(0,y),mask.begin()+at(rightEdge,y),0);
        for(auto&b:s.body)if(b.type!=3 && b.type<10)for(int y=b.y;y<=b.y2();y++)for(int x=b.x;x<=b.x2();x++)mask[at(x,y)]=-1;
    }
    bool hasPort(int c,int d)const{return portUsed[c*4+d]!=0;}
    void add(const vector<int>&p){
        if(p.size()>=2){
            portUsed[p.front()*4+dir(p.front(),p[1])]=1;
            int m=int(p.size());
            portUsed[p[m-1]*4+dir(p[m-1],p[m-2])]=1;
        }
        for(int i=1;i+1<(int)p.size();i++)
            mask[p[i]]|=1<<dir(p[i],p[i-1])|1<<dir(p[i],p[i+1]);
    }
};
int lastFormal(const Net&n){
    int k=int(n.path.size())-2;
    if(n.b<0)while(k>1&&n.path[k-1]+1==n.path[k]&&n.path[k]+1==n.path[k+1])--k;
    return k;
}
struct Weights{double length=.16, cross=.10, power=55, miss=64,poles=.40;};
Weights weights;
vector<double> rowPrice; vector<int> envelope; double gravity=0,spillPrice=0,trimPrice=0; int trimAt=0;
vector<int> ports(const Body&u,bool output);
bool isJunction(const Body& b){return b.type==8 || b.type==9;}

// d is the direction of flow, including at a receiving mouth.
bool acceptsDirection(const Body& b,int d,bool out){
    if((b.type==8 && out) || (b.type==9 && !out) || (bendPins && b.type==4))
        return d!=(b.d+2)%4;
    return d==b.d;
}
bool directAllowed(const Body& a,const Body& b){
    if(isJunction(a) || isJunction(b))return true;
    if((a.type==4 || b.type==4) && a.type<8 && b.type<8)return true;
    if(b.type==11)return directMode>=1 && (a.type==0 || a.type==1 || a.type==7);
    if(a.type==10)return directMode>=2 && (b.type==1 || b.type==7);
    return false;
}
// Count usable machine mouths independently of temporary track assignment.
// A directly adjacent edge transport is a valid first or last cell.
double contactPenalty(const State& s){
    vector<int> occupant(gridSize,-2);
    for(int y=low;y<high;y++)fill(occupant.begin()+at(0,y),occupant.begin()+at(rightEdge,y),-1);
    for(int i=0;i<(int)s.body.size();++i){
        const auto& b=s.body[i];if(b.type==3 || b.type>=10)continue;
        for(int y=b.y;y<=b.y2();++y)for(int x=b.x;x<=b.x2();++x)occupant[at(x,y)]=i;
    }
    vector<array<int,2>> degree(s.body.size());
    for(auto& n:s.nets){degree[n.a][1]++;if(n.b>=0)degree[n.b][0]++;}
    int deficit=0;
    for(int i=0;i<(int)s.body.size();++i){
        const auto& b=s.body[i];if(b.type!=1)continue;
        for(int out=0;out<=1;++out){
            if(!degree[i][out])continue;
            int d=out?b.d:(b.d+2)%4,open=0;
            for(int c:ports(b,out)){
                int adj=c+dx[d], j=occupant[adj];
                bool extPin=false;
                if(j==-2 && ((out && directMode>=1) || (!out && directMode>=2))){
                    int wantType=out?11:10;
                    for(const auto& q:s.body)if(q.type==wantType && q.d==b.d){
                        auto pp=ports(q,!out);
                        if(find(pp.begin(),pp.end(),adj)!=pp.end()){extPin=true;break;}
                    }
                }
                open+=j==-1 || extPin || (j>=0 && (isJunction(s.body[j]) || s.body[j].type==4)
                    && acceptsDirection(s.body[j],b.d,!out));
            }
            deficit+=max(0,degree[i][out]-open);
        }
    }
    return deficit*19.;
}
// Retain a routed port if sliding its machine still leaves the same physical
// endpoint. This also transports intact routes inside a group translation.
bool endpointOK(const Body& b,int cell,int d,bool out){
    if(!acceptsDirection(b,d,out))return false;
    if(isJunction(b) || (b.type==4 && bendPins))return hits(cell,b);
    // Virtual endpoints lie one cell OUTSIDE the grid, not inside b.
    auto pp=ports(b,out);
    return find(pp.begin(),pp.end(),cell)!=pp.end();
}
void evaluate(State&s){
    s.depths.assign(high-low,0);s.unpowered.clear();s.missing.clear();
    s.poles=0;s.sky=0;s.length=0;s.crosses=0;s.conflicts=0;s.congested.clear();
    for(auto&u:s.body)if(u.type!=3&&u.type!=5&&u.type<10){
        for(int y=u.y;y<=u.y2();y++)s.depths[y-low]=max(s.depths[y-low],u.x2()+1);
        if(u.type==2)++s.poles;
    }
    if(!ignorePower){
        for(int i=0;i<(int)s.body.size();i++)if(s.body[i].type==1){
            bool ok=false;for(auto&p:s.body)if(p.type==2&&supplies(p,s.body[i])){ok=true;break;}
            if(!ok)s.unpowered.push_back(i);
        }
    }
    vector<unsigned char> used(gridSize);
    double missDist=0;vector<pair<int,int>> external;
    for(int j=0;j<(int)s.nets.size();j++){
        auto&n=s.nets[j];if(n.path.empty()){
            s.missing.push_back(j);
            if(n.b>=0){auto&a=s.body[n.a];auto&b=s.body[n.b];missDist+=abs(a.x-b.x)+abs(a.y-b.y);}
            continue;
        }
        int k=n.b<0?(objective==Objective::Skyline?1:lastFormal(n)):int(n.path.size())-2;
        if(n.b<0)external.emplace_back(j,1);
        for(int i=1;i<=k;i++){int c=n.path[i];s.depths[yy(c)-low]=max(s.depths[yy(c)-low],xx(c)+1);}
    }
    bool extended=true;
    while(extended){
        extended=false;
        for(auto&[j,k]:external){
            auto&p=s.nets[j].path;int end=k;
            for(int i=k+1;i+1<(int)p.size();i++){int c=p[i];if(xx(c)<s.depths[yy(c)-low])end=i;}
            for(int i=k+1;i<=end;i++){int c=p[i];s.depths[yy(c)-low]=max(s.depths[yy(c)-low],xx(c)+1);}
            if(end>k){k=end;extended=true;}
        }
    }
    for(auto&n:s.nets)for(int i=1;i+1<(int)n.path.size();i++){
        int c=n.path[i];if(xx(c)>=s.depths[yy(c)-low])continue;
        if(used[c]++)++s.crosses;else ++s.length;
    }
    if(softRoutes){
        vector<unsigned char> axes(gridSize);
        for(int j=0;j<(int)s.nets.size();j++){
            bool bad=false;auto&p=s.nets[j].path;
            for(int k=1;k+1<(int)p.size();k++){
                int c=p[k],pa=dir(c,p[k-1])%2,pb=dir(c,p[k+1])%2,need=(1<<pa)|(1<<pb);
                if(axes[c]&need){s.conflicts+=__builtin_popcount(axes[c]&need);bad=true;}
                axes[c]|=need;
            }
            if(bad)s.congested.push_back(j);
        }
    }
    s.sky=accumulate(s.depths.begin(),s.depths.end(),0);
    // Use the occupied row range. Edge pins are real, single-cell belts.
    int top=high,bottom=low,left=xmax,right=0;
    for(auto& b:s.body)if(b.type!=3&&b.type!=5&&b.type<10){top=min(top,b.y);bottom=max(bottom,b.y2());left=min(left,b.x);right=max(right,b.x2());}
    for(auto& n:s.nets) if(!n.path.empty()){
        int k=n.b<0?lastFormal(n):int(n.path.size())-2;
        for(int i=1;i<=k;i++){int c=n.path[i];left=min(left,xx(c));right=max(right,xx(c));top=min(top,yy(c));bottom=max(bottom,yy(c));}
    }
    s.rect=(right-left+1)*(bottom-top+1);
    double pressure=0;
    if(objective==Objective::Rect && desiredWidth>0)
        for(int d:s.depths){int spill=max(0,d-desiredWidth);pressure+=1.4*spill*spill;}
    if(!rowPrice.empty())for(int i=0;i<(int)s.depths.size();i++)pressure+=rowPrice[i]*s.depths[i];
    if(spillPrice)for(int i=0;i<(int)s.depths.size();i++)pressure+=spillPrice*max(0,s.depths[i]-envelope[i]);
    if(trimPrice)for(int depth:s.depths)pressure+=trimPrice*max(0,depth-trimAt);
    for(auto&b:s.body)if(b.type==1)pressure+=gravity*b.x*b.w()*b.h();
    s.cut=0;
    if(cutAxis>=0){
        for(auto& b:s.body){
            if(b.type==3 || b.type>=10)continue;
            int lo=cutAxis?b.y:b.x,hi=cutAxis?b.y2():b.x2();
            if(lo<=cutAt && cutAt<=hi)s.cut+=4+3*min(cutAt-lo+1,hi-cutAt+1);
        }
        for(auto& n:s.nets){auto& p=n.path;
            for(int i=1;i+1<(int)p.size();++i){
                if((cutAxis?yy(p[i]):xx(p[i]))!=cutAt)continue;
                int a=dir(p[i-1],p[i]),b=dir(p[i],p[i+1]);
                if(a!=b || a%2==cutAxis)++s.cut;
                else if(p.size()==3 && s.body[n.a].type!=4 && s.body[n.b].type!=4)++s.cut;
            }
        }
    }
    s.score=(objective==Objective::Rect ? .35*s.sky+1.1*s.rect : objective==Objective::Fit ? .05*s.sky : s.sky)+pressure+weights.length*s.length+weights.cross*s.crosses+weights.poles*s.poles
        +(cutAxis>=0?6.5*s.cut:0)+(intensive?contactPenalty(s):0)+weights.miss*s.missing.size()+weights.power*s.unpowered.size()+missDist*.5+conflictWeight*s.conflicts;
}
vector<int> ports(const Body&u,bool output){
    int d=output?u.d:(u.d+2)%4;vector<int> pts;
    if(d%2){int x=d==1?u.x2():u.x;for(int y=u.y;y<=u.y2();y++)pts.push_back(at(x,y));}
    else{int y=d==2?u.y2():u.y;for(int x=u.x;x<=u.x2();x++)pts.push_back(at(x,y));}
    // Boundary contracts describe a span of exterior endpoint cells.
    // Their inner neighbours are ordinary wire cells in the A* search.
    if(u.type==10 || u.type==11){
        int outward=output?(u.d+2)%4:u.d;
        for(int& c:pts)c+=dx[outward];
    }
    if(u.type==0){int middle=pts[pts.size()/2];return {middle};}
    return pts;
}
struct Node {int f,g,v;bool operator<(const Node&o)const{return f==o.f?g<o.g:f>o.f;}};
struct Router{
    vector<int> best,prev,stamp,goal;int epoch=0;
    Router():best(gridSize*4),prev(gridSize*4),stamp(gridSize*4),goal(gridSize){}
    bool route(State& s,int j,Grid& g,int noise){
        auto& n=s.nets[j];
        if(!bendPins || (s.body[n.a].type!=4 && (n.b<0 || s.body[n.b].type!=4)))
            return oriented(s,j,g,noise,0,0);
        vector<pair<int,int>> options;
        for(int so:{0,1,3})for(int to:{0,1,3}){
            if(so && s.body[n.a].type!=4)continue;
            if(to && (n.b<0 || s.body[n.b].type!=4))continue;
            options.emplace_back(so,to);
        }
        shuffle(options.begin()+(ri(4)!=0),options.end(),rng);
        for(auto [so,to]:options)if(oriented(s,j,g,noise,so,to))return true;
        return false;
    }
    bool oriented(State&s,int j,Grid&g,int noise,int sourceOffset,int destOffset){
        auto&n=s.nets[j];auto&a=s.body[n.a];int sourceDir=(a.d+sourceOffset)%4;
        int toDir=n.b<0?1:(s.body[n.b].d+destOffset)%4;
        if(a.type==8)sourceDir=(sourceDir+4+ri(3)-1)%4;
        int xmin=rightEdge-1,xhi=rightEdge-1,ymin=low,yhi=high-1;
        // A junction itself is transport. A touching pair of physical ports
        // needs no intermediate belt, including on the boundary.
        if(n.b>=0 && directAllowed(a,s.body[n.b])){
            const auto& b=s.body[n.b];
            auto outs=ports(a,true);
            auto inputs=ports(b,false);
            for(int k=0;k<(a.type==8 ? 4 : 1);++k){
                int d=(sourceDir+k)%4;
                if(!acceptsDirection(a,d,true) || !acceptsDirection(b,d,false))continue;
                if(b.type==4 && d!=toDir)continue;
                shuffle(outs.begin(),outs.end(),rng);
                for(int c:outs){
                    int e=c+dx[d];
                    if(find(inputs.begin(),inputs.end(),e)==inputs.end())continue;
                    if(g.hasPort(c,d) || g.hasPort(e,(d+2)%4))continue;
                    n.path={c,e};
                    g.add(n.path);
                    return true;
                }
            }
        }
        vector<int> targets;
        epoch++;
        if(n.b>=0){
            auto&b=s.body[n.b];
            if(b.type==9)toDir=(toDir+4+ri(3)-1)%4;
            xmin=rightEdge;xhi=-1;ymin=high;yhi=low-1;
            for(int c:ports(b,false)){
                if(g.hasPort(c,(toDir+2)%4))continue;
                int e=c-dx[toDir];if(g.mask[e]<0)continue;
                targets.push_back(e);xmin=min(xmin,xx(e));xhi=max(xhi,xx(e));ymin=min(ymin,yy(e));yhi=max(yhi,yy(e));
            }
            if(targets.empty())return false;
            for(int c:targets)goal[c]=epoch;
        }
        bool perimeter=n.b<0&&ri(100)<65;
        auto h=[&](int c){int x=xx(c),y=yy(c);if(perimeter)return 0;
            return 10*(max({0,xmin-x,x-xhi})+max({0,ymin-y,y-yhi}));};
        int bestExit=1000000;vector<int> bestPath;
        priority_queue<Node> queue;
        // Random permutations change tie breaking without changing legal port directions.
        auto starts=ports(a,true);shuffle(starts.begin(),starts.end(),rng);
        for(int c:starts){
            if(g.hasPort(c,sourceDir))continue;
            int e=c+dx[sourceDir];if(g.mask[e]<0)continue;
            int v=e*4+sourceDir;stamp[v]=epoch;best[v]=0;prev[v]=-1;queue.push({h(e)+ri(4),0,v});}
        int collisionPenalty=softRoutes?24+ri(110):100000;
        int rot=ri(4),crossPenalty=2+ri(10),turnPenalty=1+ri(8),outPenalty=2+ri(11);
        while(!queue.empty()){
            auto [f,cost,v]=queue.top();queue.pop();if(cost!=best[v])continue;
            if(perimeter&&cost>=bestExit){n.path=move(bestPath);g.add(n.path);return true;}
            int c=v/4,in=v%4,occ=g.mask[c];bool wallEnd=n.b<0&&xx(c)==rightEdge-1;
            bool canEnd=wallEnd||goal[c]==epoch;
            for(int k=0;k<4;k++){
                int d=(k+rot)%4;if(d==(in+2)%4)continue;
                int sides=(1<<((in+2)%4)) | (1<<d);
                bool collision=occ && (in!=d || (occ&sides) || (occ!=5 && occ!=10));
                if(collision&&!softRoutes)continue;
                if(!allowBoundaryBridge && occ && (xx(c)==0 || xx(c)==rightEdge-1 || yy(c)==low || yy(c)==high-1))continue;
                int e=c+dx[d];
                if(perimeter&&d==1){
                    bool clear=true;
                    for(int t=e;xx(t)<rightEdge;t++){int used=g.mask[t];if(used!=0&&used!=5){clear=false;break;}}
                    int expense=cost+10*max(0,s.depths[yy(c)-low]-xx(c)-1);
                    if(clear&&expense<bestExit){
                        vector<int> path;
                        for(int t=v;t>=0;t=prev[t])path.push_back(t/4);
                        path.push_back(path.back()-dx[sourceDir]);reverse(path.begin(),path.end());
                        for(int t=e;xx(t)<=rightEdge;t++)path.push_back(t);
                        auto sorted=path;sort(sorted.begin(),sorted.end());
                        if(adjacent_find(sorted.begin(),sorted.end())==sorted.end()){bestExit=expense;bestPath=move(path);}
                    }
                }
                if(canEnd&&d==toDir){
                    vector<int> p{e};
                    for(int t=v;t>=0;t=prev[t])p.push_back(t/4);
                    p.push_back(p.back()-dx[sourceDir]);
                    reverse(p.begin(),p.end());
                    // A path intersecting itself would introduce an unintended local channel.
                    if(p.size()>6){auto check=p;sort(check.begin(),check.end());if(adjacent_find(check.begin(),check.end())!=check.end())continue;}
                    n.path=move(p);g.add(n.path);return true;
                }
                if(g.mask[e]<0)continue;
                int extra=10+(d!=in?turnPenalty:0)+(occ?crossPenalty:0)+(collision?collisionPenalty:0);
                if(noise)extra+=ri(noise+1);
                if((n.b>=0||d!=1)&&xx(e)>=s.depths[yy(e)-low])extra+=outPenalty;
                int nc=cost+extra,vv=e*4+d;
                if(stamp[vv]==epoch&&best[vv]<=nc)continue;
                stamp[vv]=epoch;best[vv]=nc;prev[vv]=v;queue.push({nc+h(e),nc,vv});
            }
        }
        if(perimeter&&!bestPath.empty()){n.path=move(bestPath);g.add(n.path);return true;}
        return false;
    }
};
bool bounding(const Body&u){return u.x>=0&&u.y>=low&&u.x2()<rightEdge&&u.y2()<high;}
struct Search{
    int facilityMoves=0;
    bool changedFacility=false;
    // A moved core may expose another port on the same face. Keep the
    // assigned material, face and direction, only change the local offset.
    bool slidePort(State& s,vector<char>& moved){
        vector<int> mouths;
        for(int i=0;i<int(s.body.size());++i)if(s.body[i].type==7)mouths.push_back(i);
        if(mouths.empty())return false;
        int index=mouths[ri(mouths.size())];
        auto& pin=s.body[index];
        const auto& core=s.body[motion.core];
        int side=pin.x==core.x?3:pin.x==core.x2()?1:pin.y==core.y?0:2;
        int offset=pin.d==side ? 1+3*ri(3) : 1+ri(7);
        int& coord=side%2 ? pin.y : pin.x;
        int next=(side%2 ? core.y : core.x)+offset;
        if(coord==next)return false;
        coord=next;
        moved[index]=1;
        changedFacility=true;
        return true;
    }
    bool moveFacility(State& s,vector<char>& moved){
        bool core=motion.core>=0 && (motion.reserve<0 || ri(2));
        if(core && ri(3)==0)return slidePort(s,moved);
        int index=core?motion.core:motion.reserve;
        auto& u=s.body[index];
        Body old=u;
        int turns=core && motion.rotate && ri(2) ? 1+ri(3) : 0;
        if(turns){
            u.d=(u.d+turns)%4;
        }else{
            int d=ri(4);
            u.x+=xstep[d]; u.y+=ystep[d];
            if(!bounding(u))return false;
        }
        if(motion.fullWalls){
            int x=motion.ox+u.x,y=motion.oy+u.y;
            if(x<2 || y+u.h()>motion.rootH-2)return false;
            if(!core && x==2 && y+u.h()==motion.rootH-2)return false;
        }
        moved[index]=1;
        if(core){
            for(int i=0;i<int(s.body.size());++i){
                auto& pin=s.body[i];
                if(pin.type!=7)continue;
                int x=pin.x-old.x,y=pin.y-old.y;
                for(int k=0;k<turns;++k){int t=x;x=old.w()-1-y;y=t;}
                pin.x=u.x+x;pin.y=u.y+y;pin.d=(pin.d+turns)%4;
                moved[i]=1;
            }
        }
        changedFacility=true;
        return true;
    }
    Router router; State best,cur,closest; double closestTie=1e30;string prefix;int bestArea=1000000,partialDefects=1000000,bestSky=1000000;double bestTie=1e12;
    array<double,8> profileBest{1e12,1e12,1e12,1e12,1e12,1e12,1e12,1e12};
    int iter=0,changes=0,feasible=0,accepted=0; Clock::time_point start=Clock::now();
    bool focusing=false;int fx=0,fy=0,rx=0,ry=0;
    bool inFocus(const Body&b)const{return !focusing || (abs(2*b.x+b.w()-1-2*fx)<=2*rx && abs(2*b.y+b.h()-1-2*fy)<=2*ry);}
    int selectNet(const State&s){
        int j=ri(s.nets.size());
        if(intensive && !s.missing.empty() && ri(3)!=0)j=s.missing[ri(s.missing.size())];
        if(!focusing)return j;
        for(int k=0;k<15;k++){auto&n=s.nets[j];if(inFocus(s.body[n.a])||(n.b>=0&&inFocus(s.body[n.b])))break;j=ri(s.nets.size());}
        return j;
    }
    double seconds(){return chrono::duration<double>(Clock::now()-start).count();}
    vector<int> movable(const State&s){
        vector<int> result;for(int i=0;i<(int)s.body.size();i++)if((s.body[i].type==1||s.body[i].type==2||s.body[i].type==8||s.body[i].type==9)&&inFocus(s.body[i]))result.push_back(i);
        if(result.empty())for(int i=0;i<(int)s.body.size();i++)if(s.body[i].type==1||s.body[i].type==2)result.push_back(i);
        return result;
    }
    void record(const State&s){
        int defects=s.unpowered.size()+s.missing.size()+s.conflicts;
        if(intensive && defects && (defects<partialDefects || (defects==partialDefects && s.score<closestTie))){
            closest=s;closestTie=s.score;
        }
        if(defects && defects<partialDefects){
            partialDefects=defects;save(s,prefix+".partial.state");
            cerr<<"partial "<<defects<<" missing "<<s.missing.size()<<" unpowered "<<s.unpowered.size()<<" conflicts "<<s.conflicts<<"\n";
        }
        if(defects)return;
        feasible++;
        int area=cutAxis>=0?s.cut:(objective==Objective::Rect?s.rect:s.sky);
        double tie=(objective==Objective::Rect?s.sky*1000.:0.)+s.length+.35*s.crosses+.7*s.poles;
        if(make_pair(area,tie)>=make_pair(bestArea,bestTie))return;
        if(bestArea==1000000)save(s,prefix+".first.state");
        cerr<<"sec "<<seconds()<<" iter "<<iter<<" rect "<<s.rect<<" skyline "<<s.sky<<" wire "<<s.length<<"\n";
        best=s;bestSky=s.sky;bestArea=area;bestTie=tie;save(s,prefix+".best.state");
    }
    bool addPole(State&s,vector<char>&moved,bool urgent){
        vector<int> empty,targets;
        for(int i=0;i<(int)s.body.size();i++){
            if(s.body[i].type==3)empty.push_back(i);
            if(s.body[i].type==1&&inFocus(s.body[i]))targets.push_back(i);
        }
        // Fixed-port and obstacle problems can start without a single pole.
        // Grow the state only when all spare slots are occupied and a real
        // uncovered machine is requesting another pole.
        if(fixedInterfaces && empty.empty() && urgent && !s.unpowered.empty()
                && s.poles<count_if(s.body.begin(),s.body.end(),[](const Body& b){return b.type==1;})){
            empty.push_back(s.body.size());
            s.body.push_back({3,1,low,2,2,0});
            moved.push_back(0);
        }
        if(empty.empty()||targets.empty())return false;
        int id=empty[ri(empty.size())],t=urgent?s.unpowered[ri(s.unpowered.size())]:targets[ri(targets.size())];
        auto&u=s.body[t];Body winner=s.body[id];double bestCost=1e20;
        for(int attempt=0;attempt<36;attempt++){
            Body b=s.body[id];b.type=2;b.x=u.x-6+ri(u.w()+12);b.y=u.y-6+ri(u.h()+12);
            if(!bounding(b)||!supplies(b,u))continue;
            bool free=true;for(auto&q:s.body)if(q.type!=3&&overlaps(b,q)){free=false;break;}
            if(!free)continue;
            double cost=rnd()*7;
            for(int y=b.y;y<=b.y2();y++)cost+=max(0,b.x2()+1-s.depths[y-low]);
            for(auto&q:s.body)if(q.type==1&&supplies(b,q))cost-=.25;
            for(int j:s.unpowered)if(supplies(b,s.body[j]))cost-=4;
            if(cost<bestCost){bestCost=cost;winner=b;}
        }
        if(bestCost>1e19)return false;
        s.body[id]=winner;moved[id]=1;return true;
    }
    bool bodyMove(State&s,vector<char>&moved,double temp){
        if((!s.unpowered.empty()&&ri(7)==0)||ri(90)==0){
            if(addPole(s,moved,!s.unpowered.empty()))return true;
        }
        auto candidates=movable(s);int id=candidates[ri(candidates.size())];
        if(cutAxis>=0 && ri(100)<55){
            for(int k=0;k<14;k++){int j=candidates[ri(candidates.size())];auto& b=s.body[j];
                if((cutAxis?b.y:b.x)<=cutAt && cutAt<=(cutAxis?b.y2():b.x2())){id=j;break;}}
        }
        if(!s.congested.empty()&&ri(4)==0){
            auto&n=s.nets[s.congested[ri(s.congested.size())]];int e=ri(2)?n.a:n.b;
            if(e>=0&&s.body[e].type==1)id=e;
        }
        if(ri(4)==0&&!s.missing.empty()){
            auto&n=s.nets[s.missing[ri(s.missing.size())]];int e=ri(2)?n.a:n.b;
            if(e>=0&&s.body[e].type==1)id=e;
        }
        if(ri(12)==0&&!s.unpowered.empty()){
            auto&u=s.body[s.unpowered[ri(s.unpowered.size())]];
            vector<int> pp;for(int i=0;i<(int)s.body.size();i++)if((s.body[i].type==2||s.body[i].type==3))pp.push_back(i);
            if(!pp.empty()){id=pp[ri(pp.size())];auto&p=s.body[id];
                p.type=2;p.x=u.x+ri(u.w()+12)-6;p.y=u.y+ri(u.h()+12)-6;
                moved[id]=1;return bounding(p);}
        }
        auto&u=s.body[id];moved[id]=1;
        if(u.type==2&&ri(30)==0){u.type=3;return true;}
        int kind=ri(100);
        if(kind<12&&(u.type==1||u.type>=8)){u.d=(u.d+1+ri(3))%4;return bounding(u);}
        if(kind<16){ // Swap similar footprints, with their directions available to mutate later.
            int j=candidates[ri(candidates.size())];auto&b=s.body[j];
            if(j==id||b.w()!=u.w()||b.h()!=u.h())return false;
            swap(b.x,u.x);swap(b.y,u.y);moved[j]=1;return true;
        }
        int d=ri(4);if(ri(7)==0)d=3;
        if(cutAxis>=0 && ri(3)!=0){
            int lo=cutAxis?u.y:u.x,hi=cutAxis?u.y2():u.x2();
            if(lo<=cutAt && cutAt<=hi){bool positive=(lo+hi>=2*cutAt);if(ri(5)==0)positive=!positive;
                d=cutAxis?(positive?2:0):(positive?1:3);}
        }
        int distance=ri(10)<7?1:2+ri(temp>3?7:3);
        if(u.type==2&&ri(6)==0){u.x+=ri(15)-7;u.y+=ri(17)-8;return bounding(u);}
        bool push=ri(100)<53;
        vector<int> group{id};
        for(int ix=0;ix<(int)group.size();ix++){
            auto&v=s.body[group[ix]];v.x+=distance*xstep[d];v.y+=distance*ystep[d];if(!bounding(v))return false;
            if(!push)continue;
            for(int j=0;j<(int)s.body.size();j++){
                if(moved[j]||s.body[j].type==3||!overlaps(v,s.body[j]))continue;
                if(s.body[j].type==0||(s.body[j].type>=4&&s.body[j].type<8))return false;
                moved[j]=1;group.push_back(j);
            }
        }
        return true;
    }
    int endpointDistance(const State&s,int a,int b){
        auto&u=s.body[a];if(b<0)return u.d==1?0:3;
        auto&v=s.body[b];int ux=2*u.x+u.w()-1+xstep[u.d]*(u.w()+1);
        int uy=2*u.y+u.h()-1+ystep[u.d]*(u.h()+1);
        int vx=2*v.x+v.w()-1-xstep[v.d]*(v.w()+1);
        int vy=2*v.y+v.h()-1-ystep[v.d]*(v.h()+1);
        return abs(ux-vx)+abs(uy-vy);
    }
    bool scatterMove(State&s,vector<char>&moved){
        auto choices=movable(s);int root=choices[ri(choices.size())];
        bool contact=ri(100)<72;int anchor=-1;bool backward=false;
        if(contact){
            int j=selectNet(s);
            if(ri(2)){int alt=selectNet(s);if(s.nets[alt].path.size()>s.nets[j].path.size())j=alt;}
            auto&n=s.nets[j];if(n.b<0)return false;
            backward=s.body[n.a].type==1&&ri(100)<43;
            root=backward?n.a:n.b;anchor=backward?n.b:n.a;
        }
        if(s.body[root].type!=1&&s.body[root].type!=2)return false;
        Body original=s.body[root];auto&v=s.body[root];
        if(contact){
            auto&fixed=s.body[anchor];int from=backward?(fixed.d+2)%4:fixed.d;
            auto pins=ports(fixed,!backward);int cell=pins[ri(pins.size())];
            int flow=(from+(ri(3)==0?0:(ri(2)?1:3)))%4;
            if(ri(4)==0)flow=from;
            int gap=ri(5)?1:2+ri(2);
            int x=xx(cell)+xstep[from]*gap+xstep[flow],y=yy(cell)+ystep[from]*gap+ystep[flow];
            v.d=backward?(flow+2)%4:flow;
            int side=backward?v.d:(v.d+2)%4;
            if(side%2){v.x=x-(side==1?v.w()-1:0);v.y=y-ri(v.h());}
            else{v.x=x-ri(v.w());v.y=y-(side==2?v.h()-1:0);}
        }else{
            int range=3+ri(8);v.x+=ri(2*range+1)-range;v.y+=ri(2*range+1)-range;
            if(v.type==1&&ri(3)==0)v.d=(v.d+1+ri(3))%4;
        }
        if(!bounding(v))return false;
        moved[root]=1;vector<int> displaced;
        for(int j=0;j<(int)s.body.size();j++)if(j!=root&&s.body[j].type!=3&&overlaps(v,s.body[j])){
            if(s.body[j].type==0||s.body[j].type>=4||j==anchor)return false;
            displaced.push_back(j);moved[j]=1;
        }
        if(displaced.empty())return true;
        if(displaced.size()>6)return false;
        shuffle(displaced.begin(),displaced.end(),rng);
        // Relocate the obstructing pieces into nearby vacancies, including the
        // old root footprint. Already settled pieces reserve their physical cells.
        vector<char> pending(s.body.size());
        for(int i:displaced)pending[i]=1;
        for(int i:displaced){
            Body old=s.body[i],winner;double bestCost=1e20;
            for(int k=0;k<95;k++){
                Body trial=old;int r=k<70?4:9;
                if(k<20){trial.x=original.x+ri(5)-2;trial.y=original.y+ri(5)-2;}
                else{trial.x+=ri(2*r+1)-r;trial.y+=ri(2*r+1)-r;}
                if(trial.type==1&&ri(7)==0)trial.d=(trial.d+1+ri(3))%4;
                if(!bounding(trial))continue;
                bool free=true;
                for(int j=0;j<(int)s.body.size();j++)if(!pending[j]&&s.body[j].type!=3&&overlaps(trial,s.body[j])){free=false;break;}
                if(!free)continue;
                double cost=abs(trial.x-old.x)+abs(trial.y-old.y)+rnd()*4;
                for(int y=trial.y;y<=trial.y2();y++)cost+=.6*max(0,trial.x2()+1-s.depths[y-low]);
                if(cost<bestCost){bestCost=cost;winner=trial;}
            }
            if(bestCost>1e19)return false;
            s.body[i]=winner;pending[i]=0;
        }
        return true;
    }
    void localMatching(State&s,const vector<char>&moved,vector<char>&rip){
        for(int i=0;i<(int)s.nets.size();i++){
            auto&n=s.nets[i];if(!moved[n.a]&&(n.b<0||!moved[n.b]))continue;
            int bestGain=0,bestJ=-1;
            for(int j=0;j<(int)s.nets.size();j++){
                auto&m=s.nets[j];
                if(n.mat!=m.mat||n.a==m.a||n.b==m.b)continue;
                int gain=endpointDistance(s,n.a,n.b)+endpointDistance(s,m.a,m.b)
                    -endpointDistance(s,n.a,m.b)-endpointDistance(s,m.a,n.b);
                if(gain>bestGain){bestGain=gain;bestJ=j;}
            }
            if(bestJ>=0){swap(n.b,s.nets[bestJ].b);rip[i]=rip[bestJ]=1;}
        }
    }
    bool clusterMove(State&s,vector<char>&moved, vector<char>&keep) {
        auto choices=movable(s);int root=choices[ri(choices.size())];
        auto&anchor=s.body[root];vector<int> group{root};moved[root]=1;
        if(ri(2)){
            int goal=2+ri(7);
            while((int)group.size()<goal){
                vector<int> next;
                for(auto&n:s.nets)if(n.b>=0&&moved[n.a]!=moved[n.b]){
                    int j=moved[n.a]?n.b:n.a;
                    if(s.body[j].type==1)next.push_back(j);
                }
                if(next.empty())break;
                int j=next[ri(next.size())];moved[j]=1;group.push_back(j);
            }
        }else{
            int left=anchor.x-ri(7),top=anchor.y-ri(8);
            int right=anchor.x2()+ri(8),bottom=anchor.y2()+ri(9);
            for(int j:choices){
                auto&b=s.body[j];int cx=b.x+b.w()/2,cy=b.y+b.h()/2;
                if(!moved[j]&&left<=cx&&cx<=right&&top<=cy&&cy<=bottom){moved[j]=1;group.push_back(j);}
            }
        }
        if(group.size()<2)return false;
        int x0=rightEdge,y0=high,x1=0,y1=low;
        for(int i:group){auto&b=s.body[i];x0=min(x0,b.x);y0=min(y0,b.y);x1=max(x1,b.x2());y1=max(y1,b.y2());}
        int w=x1-x0+1,h=y1-y0+1;int rot=ri(5),mirror=ri(2);
        if(rot>=3){rot=0;if(ri(2))mirror=0;}
        int sx=ri(3)-1,sy=ri(3)-1;
        if(ri(5)==0){sx=ri(7)-3;sy=ri(7)-3;}
        if(rot%2){sx+=(w-h)/2;sy+=(h-w)/2;}
        auto mapPoint=[&](int x,int y){
            x-=x0;y-=y0;if(mirror)x=w-1-x;
            int px=x,py=y;
            if(rot==1){px=h-1-y;py=x;}
            if(rot==2){px=w-1-x;py=h-1-y;}
            if(rot==3){px=y;py=w-1-x;}
            return pair{x0+sx+px,y0+sy+py};
        };
        for(int i:group){
            auto&b=s.body[i];auto [ax,ay]=mapPoint(b.x,b.y);auto [bx,by]=mapPoint(b.x2(),b.y2());
            b.x=min(ax,bx);b.y=min(ay,by);b.d=((mirror?(4-b.d)%4:b.d)+rot)%4;
            if(!bounding(b))return false;
        }
        for(int j=0;j<(int)s.nets.size();j++){
            auto&n=s.nets[j];
            if(n.b<0||!moved[n.a]||!moved[n.b]||n.path.empty())continue;
            vector<int> path;bool ok=true;
            for(int c:n.path){auto [x,y]=mapPoint(xx(c),yy(c));
                if(x<0||x>=rightEdge||y<low||y>=high){ok=false;break;}
                path.push_back(at(x,y));
            }
            if(ok){n.path=move(path);keep[j]=1;}
        }
        return true;
    }
    bool legalPath(const Grid&g,const vector<int>&p){
        if(p.size()<2)return false;
        if(g.hasPort(p.front(),dir(p.front(),p[1])))return false;
        int m=int(p.size());
        if(g.hasPort(p[m-1],dir(p[m-1],p[m-2])))return false;
        for(int k=1;k+1<(int)p.size();k++){
            int occ=g.mask[p[k]];
            if(!occ)continue;
            if(!allowBoundaryBridge && (xx(p[k])==0 || xx(p[k])==rightEdge-1 || yy(p[k])==low || yy(p[k])==high-1))return false;
            if(occ<0||occ==15)return false;
            int sides=(1<<dir(p[k],p[k-1]))|(1<<dir(p[k],p[k+1]));
            if(!((sides==5&&occ==10)||(sides==10&&occ==5)))return false;
        }
        return true;
    }
    void ripupRepair(State&s,int broken){
        // First find a physical route with a random subset of the other belts
        // protected. Displace only the tracks that conflict with that route.
        auto&net=s.nets[broken];if(!net.path.empty())return;
        Grid trial(s);int protect=ri(75);
        for(int j=0;j<(int)s.nets.size();j++)if(j!=broken&&ri(100)<protect)trial.add(s.nets[j].path);
        if(!router.route(s,broken,trial,ri(16)))return;
        vector<int> occupied(gridSize),conflicts;
        for(int k=1;k+1<(int)net.path.size();k++){
            int c=net.path[k];occupied[c]=(1<<dir(c,net.path[k-1]))|(1<<dir(c,net.path[k+1]));
        }
        for(int j=0;j<(int)s.nets.size();j++)if(j!=broken){
            auto&p=s.nets[j].path;
            for(int k=1;k+1<(int)p.size();k++){
                int c=p[k],occ=occupied[c];if(!occ)continue;
                int mask=(1<<dir(c,p[k-1]))|(1<<dir(c,p[k+1]));
                if(!((occ==5&&mask==10)||(occ==10&&mask==5))){conflicts.push_back(j);break;}
            }
        }
        if(conflicts.size()>7){net.path.clear();return;}
        for(int j:conflicts)s.nets[j].path.clear();
        Grid cleaned(s);for(auto&n:s.nets)cleaned.add(n.path);
        shuffle(conflicts.begin(),conflicts.end(),rng);
        for(int j:conflicts)router.route(s,j,cleaned,ri(12));
    }
    bool propose(State&s,double temp){
        vector<char> moved(s.body.size()),rip(s.nets.size()),keep(s.nets.size());int op=ri(100);
        if(s.nets.empty())op=42;
        changedFacility=false;
        bool onlySites=op<72 && none_of(s.body.begin(),s.body.end(),[](const Body& b){
            return b.type==1 || b.type==2 || b.type==8 || b.type==9;
        });
        if(onlySites && !motion.enabled())op=80;
        if(op<72){
            if(motion.enabled() && (onlySites || ri(8)==0)){
                if(!moveFacility(s,moved))return false;
            }
            else if(op<9){if(!scatterMove(s,moved))return false;}
            else if(op<19){if(!clusterMove(s,moved,keep))return false;}
            else if(!bodyMove(s,moved,temp))return false;
            for(int i=0;i<(int)s.body.size();i++)if(moved[i]&&s.body[i].type!=3)
                for(int j=0;j<(int)s.body.size();j++){
                    if(i==j || s.body[j].type==3)continue;
                    if((i==motion.core && s.body[j].type==7) ||
                       (j==motion.core && s.body[i].type==7))continue;
                    if(overlaps(s.body[i],s.body[j]))return false;
                }
            if(intensive){
                for(int j=0;j<(int)s.nets.size();++j){
                    auto& n=s.nets[j];if(n.b<0 || n.path.size()<2 || keep[j] || (!moved[n.a]&&!moved[n.b]))continue;
                    auto& a=s.body[n.a];auto& b=s.body[n.b];
                    for(auto [sx,sy]:{pair{0,0},pair{a.x-cur.body[n.a].x,a.y-cur.body[n.a].y},
                                        pair{b.x-cur.body[n.b].x,b.y-cur.body[n.b].y}}){
                        int offset=sy*stride+sx;
                        // Only the routed interior must stay within the frame.
                        // Endpoint positions are validated by their own port sets.
                        bool inside=all_of(n.path.begin()+1,n.path.end()-1,[&](int c){
                            return xx(c)+sx>=0 && xx(c)+sx<rightEdge && yy(c)+sy>=low && yy(c)+sy<high;
                        });
                        if(!inside)continue;
                        int first=n.path.front()+offset,last=n.path.back()+offset;
                        if(!endpointOK(a,first,dir(n.path[0],n.path[1]),true) ||
                           !endpointOK(b,last,dir(n.path[n.path.size()-2],n.path.back()),false))continue;
                        for(int& c:n.path)c+=offset;
                        keep[j]=1;break;
                    }
                }
            }
            if(op<9||ri(6)==0)localMatching(s,moved,rip);
        }else if(op<78){
            int i=selectNet(s);auto&n=s.nets[i];vector<int> choices;
            for(int j=0;j<(int)s.nets.size();j++){
                auto&u=s.nets[j];if(n.mat==u.mat&&u.a!=n.a&&u.b!=n.b&&(!focusing||inFocus(s.body[u.a])||(u.b>=0&&inFocus(s.body[u.b]))))choices.push_back(j);
            }
            if(choices.empty())return false;
            int j=choices[ri(choices.size())];swap(n.b,s.nets[j].b);rip[i]=rip[j]=1;
        }else{
            int i=selectNet(s);
            if(!s.congested.empty()&&ri(3)!=0)i=s.congested[ri(s.congested.size())];
            if(!s.missing.empty()&&ri(3)!=0)i=s.missing[ri(s.missing.size())];
            rip[i]=1;
            if(ri(4)==0){auto&u=s.body[s.nets[i].a];int rad=2+ri(7);
                for(int j=0;j<(int)s.nets.size();j++)if(ri(3)!=0)for(int c:s.nets[j].path){
                    if(abs(xx(c)-u.x)+abs(yy(c)-u.y)<rad){rip[j]=1;break;}
                }}
        }
        vector<int> todo;Grid g(s);
        for(int j=0;j<(int)s.nets.size();j++){
            auto&n=s.nets[j];
            if((!keep[j]&&(moved[n.a]||(n.b>=0&&moved[n.b])))||n.path.empty())rip[j]=1;
            if(!rip[j]&&!legalPath(g,n.path)){
                if(!softRoutes||ri(4)==0)rip[j]=1;
                else for(int k=1;k+1<(int)n.path.size();k++)if(g.mask[n.path[k]]<0){rip[j]=1;break;}
            }
            if(rip[j]){todo.push_back(j);n.path.clear();}else g.add(n.path);
        }
        shuffle(todo.begin(),todo.end(),rng);int noise=ri(3)==0?ri(12):0;
        vector<int> broken;
        for(int j:todo)if(!router.route(s,j,g,noise))broken.push_back(j);
        if(!broken.empty()&&ri(100)<62){ripupRepair(s,broken[ri(broken.size())]);}
        evaluate(s);changes++;return true;
    }
    void run(State init,double budget,double tmax,double phase){
        evaluate(init);
        Grid grid(init);
        for (auto& net:init.nets) grid.add(net.path);
        for (int j:init.missing) router.route(init,j,grid,0);
        evaluate(init);envelope=init.depths;bool unfinished=!init.missing.empty();cur=best=init;record(init);int cycle=-1,sinceValid=0;State recent=init;
        while(seconds()<budget && !(objective==Objective::Fit && feasible && (cutAxis<0||bestArea==0))){
            double now=seconds(),pos=fmod(now,phase)/phase;
            if(int(now/phase)!=cycle){
                cycle=int(now/phase);if(bestSky<1000000){
                    cur=recent=best;
                    if(objective==Objective::Rect)desiredWidth=*max_element(best.depths.begin(),best.depths.end())-1;
                }else if(intensive && cycle && !closest.body.empty() && ri(100)<85){
                    cur=closest;
                }sinceValid=0;
                focusing=false;
                if(bestSky<1000000&&ri(100)<72&&!movable(cur).empty()){
                    auto ids=movable(cur);auto v=cur.body[ids[ri(ids.size())]];
                    fx=v.x+v.w()/2;fy=v.y+v.h()/2;rx=4+ri(15);ry=4+ri(13);focusing=true;
                }
                rowPrice.assign(high-low,0.);
                if(cycle>0&&ri(3)!=0){
                    int a=ri(high-low),b=ri(high-low);if(a>b)swap(a,b);
                    double v=rnd()*.85-.22;
                    if(ri(3)==0){v=1.2+rnd()*2.5;if(ri(2))a=0;else b=high-low-1;}
                    for(int y=a;y<=b;y++)rowPrice[y]=v;
                }
                conflictWeight=10+rnd()*25;
                spillPrice=unfinished&&ri(4)!=0 ? .4+2.4*rnd() : ri(3)==0 ? rnd()*1.4 : 0.;
                gravity=ri(4)==0?.035+rnd()*.12:ri(2)?rnd()*.014:0.;
                trimAt=(bestSky<1000000?bestSky:cur.sky)/(high-low)-1+ri(5);
                trimPrice=ri(4)==0?1.2+rnd()*4:0.;
                weights.length=ri(2)?rnd()*.46:-rnd()*.43;weights.cross=ri(2)?rnd()*.12:-rnd()*.15;
                weights.miss=32+rnd()*45;weights.power=32+rnd()*45;
                if(objective==Objective::Fit){rowPrice.assign(high-low,0.);spillPrice=0;gravity=0;trimPrice=0;
                    weights.length=.18; weights.cross=.1;weights.miss=85;weights.power=64;}
                evaluate(cur);
                if(bestSky<1000000&&ri(100)<52){
                    int strength=4+ri(15);
                    for(int k=0;k<strength*7;k++){
                        State test=cur;if(!propose(test,tmax+2))continue;
                        if(test.missing.size()+test.unpowered.size()+test.conflicts<=3&&test.sky<=bestSky+45){
                            cur=move(test);record(cur);
                        }
                    }
                }
                cerr<<"phase "<<cycle<<" sec "<<int(now)<<" best "<<bestSky<<" valid "<<feasible<<" accepted "<<accepted<<" proposals "<<changes<<" steps "<<iter<<"\n";
            }
            double temp=intensive ? (cycle%3==0?24.:cycle%3==1?11.:36.)*pow(.09,pos) : tmax*pow(.025,pos);State s=cur;iter++;
            if(!propose(s,temp))continue;
            record(s);
            int ns=s.missing.size()+s.unpowered.size()+s.conflicts, nc=cur.missing.size()+cur.unpowered.size()+cur.conflicts;
            double delta=s.score-cur.score+min(intensive?8.:85.,sinceValid*.002)*(ns-nc);
            if(delta<=0 || rnd()<exp(-delta/temp)){
                cur=move(s);accepted++;
                if(changedFacility && ++facilityMoves==1)cerr<<"facility_moves 1\n";
                if(ns==0){if(sinceValid>100||ri(1100)==0)recent=cur;sinceValid=0;}
            }
            if(!cur.missing.empty()||!cur.unpowered.empty()||cur.conflicts)++sinceValid;
            if(sinceValid>150000&&bestSky<1000000){cur=recent;evaluate(cur);sinceValid=0;}
        }
        if(motion.enabled())cerr<<"facility_moves "<<facilityMoves<<"\n";
        cerr<<"ITERATIONS "<<iter<<" FEASIBLE "<<feasible<<"\n";
        if(bestSky==1000000){
            cerr<<"last state: "<<cur.missing.size()<<" unrouted, "<<cur.unpowered.size()<<" unpowered; "<<cur.conflicts<<" track conflicts; routes";
            for(int j:cur.missing)cerr<<" "<<j;
            cerr<<"\n";save(cur,prefix+".unresolved.state");
        }
    }
};
#ifndef ROUTE_GENERATOR
int main(int argc,char**argv){
#ifdef __linux__
    // A cancelled solver must not leave a router writing into its former work directory.
    if (const char* parent = std::getenv("ZMD_ROUTER_PARENT_PID")) {
        if (prctl(PR_SET_PDEATHSIG, SIGKILL) != 0 || getppid() != std::strtol(parent, nullptr, 10)) {
            return 1;
        }
    }
#endif
    if(argc<5){cerr<<"joint STATE OUTPUT_PREFIX SEED SECONDS [temperature] [restart seconds] [right pad]\n";return 2;}
    intensive=getenv("REAL_REPAIR")!=nullptr;
    bendPins=getenv("REAL_PIN_TURNS")!=nullptr;
    if(const char* dm=getenv("REAL_DIRECT_MODE")){
        string dms(dm);
        directMode=dms=="none"?0:(dms=="out_only"?1:2);
    }
    if(const char* bb=getenv("REAL_BOUNDARY_BRIDGE")){
        allowBoundaryBridge=string(bb)!="0";
    }
    ignorePower=getenv("REAL_IGNORE_POWER")!=nullptr;
    if(getenv("REAL_ERASE_AXIS")){cutAxis=stoi(getenv("REAL_ERASE_AXIS"));cutAt=stoi(getenv("REAL_ERASE_AT"));}
    State s;read_state(argv[1],s);auto seed=stoul(argv[3]);rng.seed(seed);
    string target=argc>9?argv[9]:"skyline";
    objective=target=="rect"?Objective::Rect:target=="fit"?Objective::Fit:Objective::Skyline;
    fixedInterfaces=any_of(s.body.begin(),s.body.end(),[](auto& b){return b.type>=4;});
    softRoutes=argc>8?stoi(argv[8])!=0:seed%3==0;cerr<<"temporary track conflicts "<<softRoutes<<"\n";int md=0;
    for(auto&b:s.body)if(b.type!=3)md=max(md,b.x2()+1);
    for(auto&n:s.nets)if(!n.path.empty())for(int i=1;i<=lastFormal(n);i++)md=max(md,xx(n.path[i])+1);
    int activePoles=0,sparePoles=0;
    for(auto&b:s.body){activePoles+=b.type==2;sparePoles+=b.type==3;}
    for(int i=sparePoles;i<max(2,activePoles/2+1);i++)s.body.push_back({3,1,low,2,2,0});
    fixedInterfaces=true;rightEdge=fixedInterfaces?xmax:min(xmax,md+(argc>7?stoi(argv[7]):5));
    for(auto&n:s.nets)if(n.b<0&&!n.path.empty()){
        while(xx(n.path.back())>rightEdge)n.path.pop_back();
        while(xx(n.path.back())<rightEdge)n.path.push_back(n.path.back()+1);
    }
    
    Search search;search.prefix=argv[2];search.run(s,stod(argv[4]),argc>5?stod(argv[5]):3,argc>6?stod(argv[6]):120);
}

#endif
