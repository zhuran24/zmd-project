"""按模拟器零步矩形、施工朝向和真实一级区界绘图。"""
from collections import Counter
from subprocess import check_output
from PIL import Image, ImageDraw, ImageFont
from common_u import read, SIM
import json

COLORS = {"精炼炉":"#f2ba78", "粉碎机":"#cbb4da", "研磨机":"#8ac5de",
          "种植机":"#98c899", "采种机":"#d3d58f", "供电桩":"#efcf63", "仓库取货口":"#9aa8b3",
          "传送带":"#d8e0e5", "桥接器":"#a8bbc6"}
DIR = {"上":(0,-1),"右":(1,0),"下":(0,1),"左":(-1,0)}


def draw_map(source, target, case, regions=()):
    q = read(source/"合同.json")
    q = q.get("q", q)
    x,y,w,h = q["框"]
    parts = read(source/"见证.json")["施工清单"]["施工"]
    sealed = next(f for f in (source/"封口.json",source/"sealed.json") if f.is_file())
    rows = json.loads(check_output([SIM,sealed,"--走","0"]))["摆件"][:len(parts)]
    if len(rows) != len(parts):
        raise ValueError("清单与零步图面不合")
    filename, index = check_output(
        ["fc-match","-f","%{file}\n%{index}","Noto Sans CJK SC:charset=4e00"],
        text=True).splitlines()
    heading, label = (ImageFont.truetype(filename,n,index=int(index or 0)) for n in (25,17))
    scale = 19 if max(w,h) <= 44 else 15
    margin, top = 22, 70
    image = Image.new("RGB",(max(w*scale+250,620),max(h*scale+100,380)),"white")
    d = ImageDraw.Draw(image)
    def pt(a,b):
        return round(margin+(a-x)*scale), round(top+(b-y)*scale)
    grid = (*pt(x,y),*pt(x+w,y+h))
    d.text((margin,18),f"{case}　{w}×{h}　模拟器零步施工图",font=heading,fill="#253849")
    d.rectangle(grid,fill="#f8faf9")
    for col in range(w+1):
        d.line([pt(x+col,y),pt(x+col,y+h)],fill="#e4e9e9")
    for row in range(h+1):
        d.line([pt(x,y+row),pt(x+w,y+row)],fill="#e4e9e9")
    counts = Counter()
    for obj,state in zip(parts,rows,strict=True):
        a,b,u,v = state["矩形"]
        kind = state["种类"]
        counts[kind] += 1
        l,t = pt(a,b)
        r,bt = pt(a+u,b+v)
        d.rectangle((l+1,t+1,r-1,bt-1),fill=COLORS.get(kind,"#a5c5bc"))
        cx,cy = pt(a+u/2,b+v/2)
        if kind == "桥接器":
            d.line((l+2,cy,r-2,cy),fill="#46606c",width=2)
            d.line((cx,t+2,cx,bt-2),fill="#46606c",width=2)
        elif kind=="传送带" or obj["种类"][0]=="制造":
            dx,dy = DIR[obj["种类"][-1]]
            if kind=="传送带":
                ix,iy = DIR[obj["种类"][1]]
                d.line([(cx+ix*7,cy+iy*7),(cx,cy),(cx+dx*6,cy+dy*6)],fill="#637985")
            d.polygon([(cx+6*dx,cy+6*dy),(cx-2*dy,cy+2*dx),(cx+2*dy,cy-2*dx)],fill="#3d5260")
    if "空地" in q:
        X,Y=q["空地"]
        l,t=pt(X,Y)
        r,bt=pt(X+6,Y+6)
        d.rectangle((l+1,t+1,r-1,bt-1),fill="#e8f5ec",outline="#437a54",width=2)
        d.text(((l+r)/2,(t+bt)/2),"预留 6×6",font=label,fill="#285738",anchor="mm")
    for X,Y,W,H in regions:
        d.rectangle((*pt(X,Y),*pt(X+W,Y+H)),outline="#356b91",width=2)
    d.rectangle(grid,outline="#334859",width=2)
    left = margin+w*scale+22
    d.text((left,top),f'制造机　{sum(q["规格"].values())} 台',font=label,fill="#253849")
    for j,(kind,n) in enumerate(sorted(counts.items())):
        ty=top+40+26*j
        d.rectangle((left,ty+6,left+12,ty+18),fill=COLORS.get(kind,"#a5c5bc"))
        d.text((left+20,ty),f"{kind}　{n}",font=label,fill="#334859")
    target.parent.mkdir(parents=True,exist_ok=True)
    image.save(target)
