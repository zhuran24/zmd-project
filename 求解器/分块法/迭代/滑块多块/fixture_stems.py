"""在叶框外用互不重叠的引线绕开真实借桩，再接零步试箱。"""
import networkx as nx
from fixture_retry import joint_anchors
from common_u import SIDES, rect_cells, edge, FixtureFailure
from common import direction


def seal_around_poles(q, pins, direct, poles=()):
    frame=q["框"]
    occupied={c for x,y in poles for c in rect_cells((x,y,2,2))}
    pieces=[dict(种类=["供电桩"],位置=list(p),名=f"邻桩{p[0]},{p[1]}") for p in poles]
    all_paths={}
    for d,side in enumerate(SIDES):
        rows=[dict(p,货="零步试箱",速=20) for p in pins if p["边"]==side]
        if not rows:
            continue
        ax=d%2
        depth=(frame[1],70-frame[0]-frame[2],70-frame[1]-frame[3],frame[0])[d]
        sign=-1 if side in ("上","左") else 1
        start=edge(frame,side,0)
        def point(t,n):
            c=list(start)
            c[ax]=t
            c[1-ax]+=sign*n
            return tuple(c)
        for margin in (0,4,9):
            lo=max(0,frame[ax]-margin)
            hi=min(70,frame[ax]+frame[ax+2]+margin)
            # Start the ordinary test manifold past every obstacle in its strip.
            extent=max([2]+[sign*(c[1-ax]-start[1-ax])+1 for c in occupied if lo<=c[ax]<hi])
            if extent+4>depth:
                continue
            g=nx.DiGraph()
            def arc(a,b,weight=0):
                g.add_edge(a,b,capacity=1,weight=weight)
            for n in range(1,extent+1):
                for t in range(lo,hi):
                    if point(t,n) in occupied:
                        continue
                    u=t,n
                    arc((u,0),(u,1))
                    if n==extent:
                        arc((u,1),"out")
                    for v in ((t,n+1),(t+1,n),(t-1,n)):
                        if lo<=v[0]<hi and v[1]<=extent and point(*v) not in occupied:
                            arc((u,1),(v,0),1+2*(v[0]!=t))
            for r in rows:
                t=r["位置"][ax]
                if point(t,1) not in occupied:
                    arc("in",((t,1),0))
            g.add_node("in",demand=-len(rows))
            g.add_node("out",demand=len(rows))
            try:
                flow=nx.min_cost_flow(g)
            except nx.NetworkXUnfeasible:
                continue
            stems={}
            shifted=[]
            f=list(frame)
            f[ax],f[ax+2]=lo,hi-lo
            f[1-ax]+=sign*extent
            for r in rows:
                u=((r["位置"][ax],1),0)
                path=[tuple(r["位置"])]
                while u!="out":
                    if u[1]==0:
                        path.append(point(*u[0]))
                    u=next(v for v,amount in flow[u].items() if amount)
                stems[r["线"]]=path
                shifted.append(dict(r,位置=list(path[-1]),格=path[-1][ax]-lo))
            box=joint_anchors(f,side,shifted)
            if not box:
                continue
            caps,tails=box
            new=list(caps)
            paths={}
            for r in rows:
                lane=r["线"]
                path=stems[lane]+tails[lane][1:]
                for idx in range(1,len(stems[lane])):
                    pos=path[idx]
                    inc,out=direction(pos,path[idx-1]),direction(pos,path[idx+1])
                    if r["向"]=="进":
                        inc,out=out,inc
                    new.append(dict(种类=["传送带",SIDES[inc],SIDES[out]],位置=list(pos)))
                paths[lane]=path
            used=set()
            for item in new:
                size=3 if item["种类"][0]=="协议储存箱" else 1
                cells=set(rect_cells((*item["位置"],size,size)))
                if cells & (occupied|used):
                    break
                used.update(cells)
            else:
                occupied.update(used)
                pieces.extend(new)
                all_paths.update(paths)
                break
        else:
            raise FixtureFailure(f"{side}侧缺少互不重叠的试箱引线")
    return pieces,all_paths
