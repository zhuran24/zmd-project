import json
from pathlib import Path

def stock(s, id):
    for (u, slot), [(item, n)] in s["货"]:
        if u == id and slot == ["存货", 0]:
            return f"{item} {n}"
    return "空（0）"

def contents(row):
    return "、".join(row[2]) + f"（{row[3]}–{row[4]}）"

def table(cols, data):
    lines = [cols, ["---"]*len(cols), *data]
    return "\n".join("|" + "|".join(map(str, r)) + "|" for r in lines)

command = "cargo run --release --locked --offline && python3 report.py"
out = ["# 两套采种回流装置的实测读数",
"两套的平稳窗均为砂叶、荞花各 100 件。按下列施工次序，甲在三种堵法后均只剩一边持续出货，乙在三种堵法后均从放开的第二个 1600 步窗起恢复双线各 100 件。",
"## 测量口径",
"两套均从空快照经 Site::new、site.check_problem()、site.history 和 LegalBase::new 建成，另置无连接的协议核心以满足场地检查。Site 判定 C、PX、PY、BX、BY 全部有电。两个箱均在本单位移动组前检查传输（transfer_after = 0）。准入口不限速、不设累计上限，改设和离线的计数策略均取保留。PX、PY 各由两条同种种子专线供料；对两种种子分别核实过两个准入口在同一步各新收一粒。",
"全程用 LegalBase::step 和 snapshot。用 SetGate 设置放行物，用 Put 向 PX、PY 各放 40 粒种子。箱初始即为无线模式，堵塞时用 Storage(true) 和 Put 补满，各箱核实为 6 格各 50 件。放开用 Storage(false)。出货按整窗仓库差分，首窗包含被切回无线的每箱原存 300 件。存货只读机器的存货格，不含取货格、缓存或在途货。每个窗口自第一步末采到第 1600 步末。各堵塞试验均独立克隆平稳第 3200 步末态。",
"**停步条件有一处无法按字面达到。** 准入口即使空闲、无上限，拍也逐步按模 4 递增。双堵改用只去掉四个准入口的拍后，其余整张快照连续 400 次逐步相同；在终点也核对了完整快照与四步前完全相同。单堵按题给上限走满 6400 步，因为堵侧自身的两个准入口也一直走拍。堵住步数从切箱并填满后计，放开步数重新从 1 计。"]
cases=["二 · 双堵","三 · 只堵 BY","四 · 只堵 BX"]
for k in "甲乙":
    d=json.loads(Path(f"读数{k}.json").read_text())
    out += [f"## 装置{k}", ("两条回流带各 15 格，先接砂叶至 C 左边 (20,20)，再接荞花至 C 左边 (20,24)。" if k=="甲" else "两条回流带各 16 格。汇流器 M 的右出口先直贴 C 左边 (20,22)，再依次接上进口的砂叶带、下进口的荞花带。"),
    "### 一 · 平稳，第 1601–3200 步",table(["砂叶出货","荞花出货","C 步末存货（件数范围）"],[[*d["steady"][:2],contents(d["steady"])]]),
    "### 堵住期间与放开前一刻",table(["试验","堵住步数","期间砂叶出货","期间荞花出货","C 存货","PX 存货","PY 存货"], [[case,t["steps"],*t["jam_output"],*[stock(t["jam"],u) for u in [1,2,3]]] for case,t in zip(cases,d["tests"])]),
    "### 放开后的六个连续窗口",table(["试验","放开后步数","砂叶出货","荞花出货","C 步末出现的物品（最少–最多件）"],[[case,f"{i*1600+1}–{(i+1)*1600}",*w[:2],contents(w)] for case,t in zip(cases,d["tests"]) for i,w in enumerate(t["windows"])]),
    "### 放开第 9600 步末",table(["试验","C 存货","PX 存货","PY 存货"],[[case,*[stock(t["end"],u) for u in [1,2,3]]] for case,t in zip(cases,d["tests"])])]
    if k=="甲":
        out+=["双堵后和只堵 BY 后，砂叶回流带到第 9600 步末均为 15 格全满。C 唯一存货格一直有荞花，砂叶带末格等 C 腾出空格，PX 等 C 供砂叶种子。PY 仍能得到荞花种子并回流。双堵首窗的砂叶 416 件含箱内 300 件及放开后送入箱的 116 件，后五窗砂叶均为零。只堵 BX 后情况对称，C 始终存砂叶，15 格荞花回流带全满，PY 空等荞花种子。"]
    else:
        out+=["只堵 BY 的终点，M 内是砂叶，C 存荞花 1 件，取货格留有荞花种子 1 粒，缓存是已完成的砂叶种子 2 粒。PY 存货格与取货格都已满，荞花种子出口受阻，缓存的另一种种子等取货格腾空。只堵 BX 时两种物品对调。双堵时两台种植机的存货、取货格均满。开箱后，两路重新流动；三个试验的每个恢复窗都观察到了 C 存货格清空，以及分别装入两种草。"]
    out += [f"### 装置{k}摆件与施工顺序","坐标向右、下递增。传送带括号内依次为进口边和出口边；分流器标进口边，汇流器、准入口、机器和箱标出口边。",Path(f"摆件{k}.md").read_text().strip()]
out += ["## 复跑","Rust 程序为 src/main.rs，Cargo.toml 以路径依赖仓库里的 规则模拟器/。在本目录下运行，会更新两份读数 JSON、逐件摆件表和本报告。","\x60\x60\x60bash\n"+command+"\n\x60\x60\x60"]
Path("报告.md").write_text("\n\n".join(out)+"\n")
