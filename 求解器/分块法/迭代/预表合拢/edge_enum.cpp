// Exhaustive finite-domain specialization of free_edge_proof for the zero-load,
// no-obstacle, double-lane minimum-role table. The board is at most 70 x 70.
#include <algorithm>
#include <array>
#include <cstdint>
#include <cstdlib>
#include <vector>

namespace {
constexpr int pitch = 72;
constexpr int dx[] = {0,1,0,-1}, dy[] = {-1,0,1,0};
struct Body { int t,x,y,a,b; };
struct Board {
    int w,h,remaining[3],area,depth=0;
    std::array<unsigned char, pitch*pitch> occupied{};
    std::array<Body,6> placed{};
    std::array<int,6> chosen{}, output_cell{};
    std::uint64_t nodes=0;
    int cell(int x,int y) const { return (y+1)*pitch+x+1; }
    int landing(Body u,int side,int slot) const {
        int x=u.x, y=u.y;
        if(side==0 || side==2) { x+=slot; y+=side==0?-1:u.b; }
        else { x+=side==3?-1:u.a; y+=slot; }
        return cell(x,y);
    }
    bool inside(int c) const {
        int x=c%pitch-1,y=c/pitch-1;
        return x>=0 && y>=0 && x<w && y<h;
    }
    bool orientation(Body u,int d) const {
        return u.t!=2 || (u.a==6)==(d%2==0);
    }
    // A cell has at most two incident bodies along one axis. Two input lanes thus
    // suffice for all machines simultaneously once each has distinct local slots.
    bool ports(int i, bool witness) {
        if(i==depth) return true;
        Body u=placed[i];
        for(int d=0;d<4;++d) {
            if(!orientation(u,d)) continue;
            int span=d%2?u.b:u.a, inputs=0;
            for(int s=0;s<span;++s) {
                int c=landing(u,(d+2)%4,s);
                inputs+=inside(c)&&!occupied[c];
            }
            if(inputs < (u.t==2?2:1)) continue;
            for(int s=0;s<span;++s) {
                int c=landing(u,d,s);
                if(occupied[c]) continue;
                if(!witness) return true;
                bool distinct=true;
                for(int j=0;j<i;++j)
                    if(chosen[j]%2==d%2 && output_cell[j]==c) distinct=false;
                if(!distinct) continue;
                chosen[i]=d; output_cell[i]=c;
                if(ports(i+1,true)) return true;
            }
        }
        return false;
    }
    bool search(int start,int available) {
        ++nodes;
        if(!area) return ports(0,true);
        // available counts cells still eligible to be covered by a new body.
        for(int pos=start;pos<w*h && available>=area;++pos) {
            int x=pos%w,y=pos/w,c=cell(x,y);
            if(occupied[c]) continue;
            for(int t=2;t>=0;--t) if(remaining[t]) {
                for(int rot=0;rot<1+(t==2);++rot) {
                    int a=t==0?3:t==1?5:rot?4:6, b=t==0?3:t==1?5:rot?6:4;
                    if(x+a>w || y+b>h) continue;
                    bool free=true;
                    for(int j=0;j<b && free;++j) for(int k=0;k<a;++k)
                        if(occupied[c+j*pitch+k]) {free=false;break;}
                    if(!free) continue;
                    for(int j=0;j<b;++j) std::fill_n(&occupied[c+j*pitch],a,1);
                    placed[depth++]={t,x,y,a,b};
                    bool usable=true;
                    for(int j=0;j<depth && usable;++j) usable=ports(j,false);
                    --remaining[t]; area-=a*b;
                    if(usable && search(pos+1,available-a*b)) return true;
                    ++remaining[t]; area+=a*b; --depth;
                    for(int j=0;j<b;++j) std::fill_n(&occupied[c+j*pitch],a,0);
                }
            }
            --available;
        }
        return false;
    }
};
}
extern "C" int minimum_edges(int w,int h,int n0,int n1,int n2,int* poses,std::uint64_t* nodes) {
    Board board{w,h,{n0,n1,n2},9*n0+25*n1+24*n2};
    if ((n0 && (w<3 || h<3 || (w==3 && h==3))) ||
        (n1 && (w<5 || h<5 || (w==5 && h==5))) ||
        (n2 && !((w>=6 && h>=5)||(w>=5 && h>=6)))) return 0;
    bool ok=board.search(0,w*h);
    *nodes=board.nodes;
    if(ok) for(int i=0;i<board.depth;++i) {
        auto u=board.placed[i];
        int d=board.chosen[i], j=0, *p=poses+8*i;
        p[0]=u.t;p[1]=u.x;p[2]=u.y;p[3]=d;p[4]=-1;p[5]=-1;
        for(int s=0;s<(d%2?u.b:u.a);++s) {
            int c=board.landing(u,(d+2)%4,s);
            if(board.inside(c)&&!board.occupied[c]&&j<(u.t==2?2:1)) p[4+j++]=s;
            if(board.landing(u,d,s)==board.output_cell[i]) p[6]=s;
        }
    }
    return ok;
}
