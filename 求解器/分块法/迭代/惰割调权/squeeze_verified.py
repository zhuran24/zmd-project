"""按一列收缩已验施工，复核实体及端口连接图。"""

from pathlib import Path
from tempfile import TemporaryDirectory
from common_u import read, output, step, SIDES, assemble, RUN, bounded
from physical_u import FAILED


def connections(parts, indices):
    contacts = {}
    for index, part in zip(indices, parts, strict=True):
        for p in part["端口"]:
            if p["接通"]:
                contacts[tuple(p["格"]), p["边"], p["出"]] = index
    result = []
    for (pos, side, out), name in contacts.items():
        d = SIDES.index(side)
        sink = contacts.get((step(pos, d), SIDES[(d + 2) % 4], False))
        if out and sink is not None:
            result.append((name, sink))
    return sorted(result)


def straight(q, seen, source, dest):
    data = read(source / "零步.json")["摆件"][: len(seen["施工清单"]["施工"])]
    pieces = seen["施工清单"]["施工"]
    links = connections(data, range(len(pieces)))
    X, Y, w, h = q["框"]
    target = dict(q, 框=[X, Y, w - 1, h])
    for col in range(X + 1, X + w - 1):
        gone = set()
        for index, part in enumerate(data):
            x, y, a, b = part["矩形"]
            if x <= col < x + a:
                sides = {p["边"] for p in part["端口"] if p["接通"]}
                if (
                    a != 1
                    or b != 1
                    or sides != {"左", "右"}
                    or pieces[index]["种类"][0] != "传送带"
                ):
                    break
                gone.add(index)
        else:
            expected = list(links)
            for name in gone:
                ins = [a for a, b in expected if b == name]
                outs = [b for a, b in expected if a == name]
                if len(ins) != 1 or len(outs) != 1:
                    break
                expected.remove((ins[0], name))
                expected.remove((name, outs[0]))
                expected.append((ins[0], outs[0]))
            else:

                def move(obj):
                    x, y = obj["位置"]
                    return dict(obj, 位置=[x - int(x > col), y])

                if any(p["位置"][0] == col for p in seen["实际格位"]):
                    continue
                kept = [i for i in range(len(pieces)) if i not in gone]
                witness = dict(
                    施工清单=dict(
                        seen["施工清单"],
                        施工=[move(pieces[i]) for i in kept],
                    ),
                    实际格位=[
                        dict(
                            move(p),
                            格=p["格"] - int(p["边"] in "上下" and p["位置"][0] > col),
                        )
                        for p in seen["实际格位"]
                    ],
                )
                with TemporaryDirectory(dir=RUN / "临时") as tmp:
                    tmp = Path(tmp)
                    try:
                        new = bounded(assemble.join, 4)(
                            target, [target], [witness], tmp
                        )
                    except FAILED:
                        continue
                    if connections(
                        read(tmp / "零步.json")["摆件"][: len(kept)], kept
                    ) != sorted(expected):
                        continue
                    output(tmp / "见证.json", new)
                    output(tmp / "合同.json", target)
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    tmp.rename(dest)
                    return target, new
    return None


def squeeze(q, seen, source, dest):
    """先删整列，再以逐件水平位移寻找可折曲的收缩线。"""
    result = straight(q, seen, source, dest)
    if result:
        return result
    from time import monotonic
    from common_u import cp, solve, OK, rect_cells
    from exterior import cap_faces
    from unittest.mock import patch
    parts = seen["施工清单"]["施工"]
    data = read(source/"零步.json")["摆件"][:len(parts)]
    indices = list(range(len(parts)))
    links = connections(data, indices)
    incoming, outgoing = {}, {}
    for a,b in links:
        incoming.setdefault(b,[]).append(a)
        outgoing.setdefault(a,[]).append(b)
    X,Y,W,H = q["框"]
    m = cp.CpModel()
    limit = min(4,W-1)
    reduction = m.new_int_var(1,limit,"可删列数")
    move = [m.new_int_var(0,limit,"左移") for _ in parts]
    for z in move:
        m.add(z <= reduction)
    drop = [m.new_bool_var("") for _ in parts]
    owner = {}
    for i,(piece,obj) in enumerate(zip(parts,data,strict=True)):
        x,y,w,h = obj["矩形"]
        for c in rect_cells(obj["矩形"]):
            owner[c]=i
        removable = (piece["种类"] in (["传送带","左","右"],["传送带","右","左"])
                     and len(incoming.get(i,()))==len(outgoing.get(i,()))==1)
        if not removable:
            m.add(drop[i]==0)
        if x==X or piece["种类"][0] in ("协议核心","仓库取货口"):
            m.add(move[i]==0)
        m.add(x-move[i] >= X).only_enforce_if(~drop[i])
        m.add(x+w-move[i] <= X+W-reduction).only_enforce_if(~drop[i])
    reserved = set(rect_cells([*q["空地"],6,6])) if "空地" in q else set()
    for row in range(Y,Y+H):
        prev = None
        for col in range(X,X+W):
            i=owner.get((col,row))
            if i is None:
                continue
            if prev is not None and prev[0] != i:
                j,prior=prev
                m.add(move[i]-move[j] <= col-prior-1+drop[i])
            prev=i,col
    for (x,y),i in owner.items():
        for offset in range(1,limit+1):
            if (x-offset,y) in reserved:
                m.add(move[i]!=offset).only_enforce_if(~drop[i])
    for p in seen["实际格位"]:
        i=owner[tuple(p["位置"])]
        m.add(drop[i]==0)
        if p["边"] in ("左","右"):
            m.add(move[i]==(reduction if p["边"]=="右" else 0))
        elif "格" in q["过界带"][p["线"]]:
            m.add(move[i]==0)
    for a,b in links:
        x,y,w,h=data[a]["矩形"]
        Xb,Yb,Wb,Hb=data[b]["矩形"]
        if x+w<=Xb:
            m.add(move[b]-move[a]==drop[b])
        elif Xb+Wb<=x:
            m.add(move[a]-move[b]==drop[a])
        else:
            m.add(move[a]==move[b])
    m.maximize((len(parts)+1)*reduction-sum(drop))
    target = dict(q,框=[X,Y,W-1,H])
    end = monotonic()+2.5
    import os
    for seed in range(10):
        solver,status=solve(m,min(end,monotonic()+0.45),317+seed,len(os.sched_getaffinity(0)))
        if status not in OK:
            break
        displacement=list(map(solver.value,move))
        removed=list(map(solver.value,drop))
        tier=1+seed%solver.value(reduction)
        shifts=[int(v>=tier) for v in displacement]
        gone={i for i,v in enumerate(removed) if v and displacement[i]==tier}
        kept=[i for i in indices if i not in gone]
        expected=[(a,b) for a,b in links if a not in gone and b not in gone]
        expected.extend((incoming[i][0],outgoing[i][0]) for i in gone)
        def slide(piece,i):
            x,y=piece["位置"]
            return dict(piece,位置=[x-shifts[i],y])
        pins=[]
        for r in seen["实际格位"]:
            i=owner[tuple(r["位置"])]
            pins.append(dict(slide(r,i),格=r["格"]-int(r["边"] in "上下")*shifts[i]))
        moved=dict(施工清单=dict(seen["施工清单"],施工=[slide(parts[i],i) for i in kept]),实际格位=pins)
        with TemporaryDirectory(dir=RUN/"临时") as tmp:
            stage=Path(tmp)/"验证"
            try:
                stage.mkdir()
                with patch.object(assemble, "mixed_fixture", cap_faces):
                    result=bounded(assemble.join,4)(target,[target],[moved],stage)
                output(stage/"见证.json",result)
                output(stage/"合同.json",target)
            except FAILED:
                result=None
            if result and connections(read(stage/"零步.json")["摆件"][:len(kept)],kept)==sorted(expected):
                dest.parent.mkdir(parents=True,exist_ok=True)
                stage.rename(dest)
                return target,result
        # Local enumeration of candidate transformations. No fact about a
        # contract or a placement is stored in any cut/avoid database.
        m.add_forbidden_assignments(move+drop,[displacement+removed])
    return None
