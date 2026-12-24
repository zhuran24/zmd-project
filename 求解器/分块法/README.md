# 分块法

当前求解器在 [blocks](blocks/README.md)。研究目标是在 70×70 内安排 219 台制造机，至少留出一块 6×6 空地，并通过电池与胶囊同时交付及停收恢复验收。整厂达标图仍未找到。

## 运行与验收

在本目录执行。首次构建需要的工具和依赖见 [环境说明](blocks/README.md#环境和落盘)。

```bash
./blocks/运行 --case 18 --workers 4 --direct-first 24 --budget 20
./blocks/验收
```

日常回归用 `pytest -q`，只跑冒烟用 `pytest -q -m smoke`。交付验收先核对三个入口的测试名，再分别确认常规组、冒烟组中每个用例都执行且通过。只核对收集用 `./blocks/验收 --collect-only`。

## 目录与依赖

- [blocks/](blocks/README.md) 负责契约、分块、逐格求解、合图、回割和验收。运行输出和共享库存放在仓库外。
- [规格清单/规格表.json](规格清单/规格表.json) 提供机器、配方与速率。该目录还保留生成逻辑网和独立核对用的程序。
- [参照图/](参照图/) 保存电池线和胶囊线的输入清单及标注，供切题和真实驱动回放。
- [下层/](下层/) 里的建网、初摆、匹配与 C++ 布线程序由 `blocks/native` 调用。它们只提出候选图。保留旧题面校验、从参照图切题的 [切块](下层/切块) 和兼容命令所需文件。
- [精确块/](精确块/) 保留旧格式单题求解入口的依赖。当前分块求解调用 `blocks/lower`，旧命令产生的无解记录不进入新库。
- 仓库根目录的 [规则模拟器](../../规则模拟器/)、[公共驱动](../../工具/公共驱动/) 和 [限内存](../../工具/限内存) 用于运行与复核。

## 兼容入口

以下命令在本目录执行。每次使用新的仓外目录，防止混用旧输出。

```bash
mkdir -p "$HOME/zmd-work/runs"
out=$(mktemp -d "$HOME/zmd-work/runs/legacy-XXXXXXXX")
./blocks/运行 --prepare > "$out/tools.json"
export ENDFIELD_SIM=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["endfield-sim"])' "$out/tools.json")
export LOWER_RUN_DIR="$out/lower" EXACT_RUN="$out/exact"
./下层/摆块 下层/例题/半载研磨.json "$out/half.json" --seconds 10 --seed 17
./下层/摆块 下层/测试/缩框.json "$out/narrow.json" --seconds 10 --seed 17
./精确块/求解 下层/测试/半圈砂叶.json "$out/plain" --seconds 30 --workers 4
./精确块/求解 下层/测试/半圈砂叶.json "$out/order" --seconds 30 --workers 4 --order
```

半载研磨应摆通，缩框应返回宽割。半圈砂叶两种模式都应摆出并通过静态检查。这些只检验旧入口能否正常工作。

## 历史版本

清理前的完整开发快照保存在本地标签 `pre-cleanup-20261224`。原分块说明、旧求解器与历代实验材料可以用以下命令从快照查阅。

```bash
git show pre-cleanup-20261224:求解器/分块法/README.md
git show pre-cleanup-20261224:求解器/分块法/重写/solver.py
```
