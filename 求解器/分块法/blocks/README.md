# 分块求解器

给定整厂或一块地，先读原题，再在同一棵搜索树中轮试直摆、分块和合拢。当前整厂任务采用 219 台单线规格，在 70×70 内留出至少 6×6 空地。电池和胶囊在线产量以及停收后恢复都要过关。开局可以直接给存货。离线测试用 `--check-offline` 另开。

## 先跑一次

在仓库根目录执行。以下三题分别检验直摆、更多机器的直摆，以及切成两块后重用一份图。它们的过界带由外界供货或收货，验收范围是子题静态布局。

```bash
run=求解器/分块法/blocks/运行
# 需要预先编译并打印工具路径时才执行 "$run" --prepare
"$run" --case 18 --workers 4 --direct-first 24 --budget 16
"$run" --case 24 --workers 4 --direct-first 24 --budget 16
"$run" --case 44 --width 28 --height 36 --workers 4 --direct-first 24 \
  --root-k 2 --repeat --direct-s 5 --budget 16
```

`--repeat` 加一份整套复制的试案。几何、配方、固定墙口与外口必须容许分成相同的几份。每份都按实际位置重验，失败后保留普通切分机会。这个选项默认关闭。把它打开跑通 44 台，只说明这条构造路径能成功。

**219 台还没有通过整厂验收的 6×6 留空图。** 下面的 45 秒命令用于观察搜索，实测为 `UNKNOWN`。重验命令可用于上面三道已出图的子题。

```bash
"$run" --case 219 --empty-rect 6,6 --root-k 6 --workers 4 --seed 35090 --budget 45
"$run" --recheck "$run_folder"
```

`run_folder` 填第一次命令打印的 `run` 路径。只有交出可行图的目录可以重验。`UNKNOWN` 是未定。先检查报告里的终止原因，再读事件。写出了分法、某一块通过、整厂通过是三个不同结果。

## 环境和落盘

- 已实测 Linux、Python 3.14、OR-Tools 9.15.6755 和 10.0.0rc1、NumPy 2.5、pytest 9。完整编译还使用 C++20、Rust 2024、Cargo 和仓库的 `工具/限内存`。本机须能使用 `systemd-run --user`。使用已有机器上的 Python 环境即可。
- 当前用户环境是自编的 OR-Tools `10.0.0rc1+zmd.5780.5781` 与 protobuf 7.37.1。它在官方 rc1 上只补了上游主线的两处修复，[#5781](https://github.com/google/or-tools/pull/5781) 和 [#5780](https://github.com/google/or-tools/issues/5780)，都是把有解的模型报成无解。`ortools.__version__` 只显示 `10.0.0`，精确版本用 `python3 -m pip show ortools protobuf` 查看。9.15 对照使用 protobuf 6.33.6。官方版也能跑，下面的复查能拦下大多数误报，但拦不全。换版本后先跑一次验收。
- 一次求解只有在首次选用原生直摆且仍有剩余时间时，才检查或编译 C++ 布线器。同一棵树共用这次准备。物料筛查已经否决或图库已交图时，无须准备布线器。首次准备和等待编译锁的时间记在 `events.jsonl` 对应的 `direct` 完成事件的 `prepare_s`，单次直摆和总搜索时限都不扣这一段。冷启动实际等待时间还要加上它。
- 原生布线器按源码、编译器命令及选项区分产物，首次使用时持锁编译并原子发布。可用 `CXX` 指定编译器，`LOWER_BUILD_DIR` 指定仓外构建目录。原生准备锁最多等待 185 秒，拿锁后编译命令另有 180 秒上限。等待超时按构建环境错误上报，求解命令会在运行目录写入 `error.json`，状态为 `CRASH_ERROR`。最初的 `ready` 事件只表示搜索开始。
- Rust 构建按锁文件离线执行。新机器如无本地依赖缓存，先在允许联网的环境中为 `规则模拟器/Cargo.toml` 和 `工具/公共驱动/Cargo.toml` 各做一次 `cargo fetch --locked --manifest-path 文件名`。`--prepare` 在搜索前编译或核对工具，打印绝对路径。可指定 `CARGO_TARGET_DIR`、`LOWER_BUILD_DIR`、`BLOCKS_BUILD_DIR`。仓内只留源码和测试样本。
- 包装脚本默认沿用 `工具/限内存` 的进程组上限，可在命令前加 `MEM=8G` 或其他可用值。`--workers` 是每次求解可用的线程预算，`--leaf-workers` 可另设更低的直摆上限。
- 每次运行在 `~/zmd-work/runs/blocks/` 下新建目录，或指定 `--run-dir`。默认从空库开始。只有显式提供 `--store 仓外目录` 时才与其他本机进程共享 SQLite 割和图库。缓存不能恢复尚未结束的整棵树。不同运行有各自的时间预算、事件和成绩。
- 本包不创建、接管或停止云实例。独立工作进程可用相同输入和不同种子。共享库只用于同一台机器上的本地文件系统，不把 SQLite 当作跨主机的租约服务。

## 一次迭代怎样走

1. [contract.py](contract.py) 定义原题、实体、口和结果，都是值对象。[codec.py](codec.py) 负责中文 JSON 的读写。[validate.py](validate.py) 处理无效输入，不能把写错字段当成一道无解题。
2. [engine.py](engine.py) 从 `solve → visit → screen` 开始。先查原题收支、已核的图和能证否的条件。然后 `_explore` 在仍有机会的尝试间轮换。运行时限、台数预算和尝试先后由 [policy.py](policy.py) 指定。
3. 要切时，[upper](upper/__init__.py) 在同一模型里选择整组框、机器分配、设施与有向物流。默认求满足，未加入手工打分、网格热启动或均分要求。[partition.py](partition.py) 将分配变成子题，并按父题重新核对。每次真实过缝都有一对同号口。
4. 要直摆时，[lower](lower/solve.py) 提供逐格解和先摆后连。[native](native/__init__.py) 将原题转换成局部坐标，在独立进程里[建网](native/network.py)、[初摆](native/placement.py)，经[状态文件](native/protocol.py)调用包内 [C++ 布线器](native/router.cpp)。只有一张候选通过 [verify](verify/check.py) 才能交图。未找到图与严格证否分开。
5. 每张分法先筛一遍孩子，再做较贵的求解。一份子题被证否，只结束需要该子题的这张分法。有新图时，[cache.py](cache.py) 先查能否让本批兄弟直接复用。平移、改号之后仍按目标题验收。
6. [seam.py](seam.py) 协调完整口位组合，[power.py](power.py) 统一选择桩。已定口与试探定口取交。临时失败只能否决本次试探，不能删掉父题。合图由 [verify/combine.py](verify/combine.py) 逐格反查真实过缝，再验父题。合并验证未完成时保留原图。
7. [verify/factory.py](verify/factory.py) 对整厂执行真实模拟器、单品驱动和双品联合探针。单品通过不能替代双品同时交付。采样不代替所有可能的建造、调试与后续运行证明。

## 怎样读返回值

| 入口 | 通过 | 明确否决 | 没有结论 |
| --- | --- | --- | --- |
| `engine.solve`、`lower.solve` | `FEASIBLE`，附图 | `INFEASIBLE`，附理由与适用条件 | `UNKNOWN`，看时间、任务数和终止原因 |
| `verify.verdict` | `VALID` | `INVALID`，图或标注不合法 | `UNDECIDED`，未完成静态校验 |
| `verify.factory` | `PASSED` | `FAILED`，这张图未过 | `UNDECIDED`，动态证据不足 |

`verify.check` 与 `verdict` 使用同一套验收逻辑。成功返回 `VALID`，否决抛 `ValueError`，未定抛 `VerifyUndecidedError`。离线检查关闭时 `offline_status` 为 `NOT_CHECKED`。开启后若首测未入环，驱动没有执行重建，这一项为 `UNDECIDED`。

OR-Tools 偶尔把有解的模型报成无解。所有求解都走 [cpsat.py](cpsat.py)，判了无解要换一条路线复查，两次一致才采信，复查没算完按未定处理。时限、线程数和 `--plan-work` 由两次求解共用。复查找到了解会直接使用，同时报警并把模型存进 `~/zmd-work/runs/cpsat-误报无解/`。原生构造在子进程里跑，那里的报警不会显示出来，有没有误报过以这个目录为准。复查也可能跟着误报。在官方 rc1 上测过 892 道自造的误报题，默认的单线程拦下 869 道，`--workers 2` 全部拦下。

只有当前条件上的收支矛盾、已证必要条件不成立、逐格模型完整排除，以及范围覆盖当前条件的已复核证明，才能给出 `INFEASIBLE`。定口、试桩等临时条件随结果返回。一种选址被否决仍可重选。原生搜索失败、分法枚举结束、单次拼接冲突、动态未通过都不能据此宣布整题无解。

## 修改一种想法时先找这里

| 想改变的决定 | 修改位置 | 应保留的性质 |
| --- | --- | --- |
| 分几块、什么时候再做、要不要设台数 C | `policy.Search` | 临时搜法用尽不排除父题 |
| 哪些设施由这层决定 | `upper/choices.py`、`upper/facilities.py` | 上级固定的条件不得改，整块可移空地与跨块截片分开 |
| 接收端进核心或专箱 | `upper/storage.py` | 同一成品的总量守恒，允许分汇后的新带速 |
| 框、邻接、每次过缝和带速 | `upper/geometry.py`、`upper/materials.py`、`upper/rates.py` | 同向独占，双向分开，无净额消环 |
| 某类必要条件和它到底用到哪些量 | `relax.py`、`cuts.py` | 放宽后须重证，未知不能入库 |
| 哪项接缝决策可以重做 | `seam.repairs` | 旧题不变，派生题保留具体附加条件 |
| 图面、供电、接口与实际运行 | `verify/` | 逐个从实物重建，整厂另验运行 |
| 直摆的选路与证明权限 | `policy.Search.use_router`、`lower/solve.py`、`lower/verdict.py` | 构造器不得签发无解证明 |

### 入口与实现文件

- [__main__.py](__main__.py) 读命令、保存结果、重验摘要和图。[paths.py](paths.py) 管理源码以外的输出路径。
- [cases.py](cases.py) 构造四道题。[catalog.py](catalog.py) 读取配方、设备尺寸与速率单位。[flow.py](flow.py) 计算每种货的供需差。
- [cpsat.py](cpsat.py) 是调用 CP-SAT 的唯一入口，负责复查无解结论。
- [policy.py](policy.py) 选择本层块数、台数上限和尝试顺序。[upper/decode.py](upper/decode.py) 从一个完整赋值还原分法。[replay.py](replay.py) 复原已记录分法、给子图封口、复核历史合同。
- [lower/necessary.py](lower/necessary.py) 检查面积、留空、固定物和口位等必要条件。[lower/shared.py](lower/shared.py) 共用设施、桩和边口变量，组装候选。
- [lower/exact_cpsat.py](lower/exact_cpsat.py) 联合选择摆件和逐格流量。[lower/placement.py](lower/placement.py) 枚举中大块的刚体摆位。[lower/router.py](lower/router.py) 在给定摆位上找路线。[lower/verdict.py](lower/verdict.py) 核候选、检查证明范围并给出三态结果。
- [native/adapter.py](native/adapter.py) 转换全局坐标、局部口位和布线结果。[native/worker.py](native/worker.py) 在单独进程里执行一次建网、初摆与布线。
- [verify/geometry.py](verify/geometry.py) 展开摆件和物理端口。[verify/check.py](verify/check.py) 核实占格、供电、设施和边口，组织后续检查。
- [verify/opening.py](verify/opening.py) 依次应用开局指令。[verify/channels.py](verify/channels.py) 建有向通道、查闭环、逐格核接线标注。[verify/conservation.py](verify/conservation.py) 核物料守恒。专箱能否把成品送出去取决于箱口紧邻的物理通道，远处的过滤只影响整条路线的流量。
- [joint-probe.rs](../../../工具/公共驱动/src/bin/joint-probe.rs) 在同一座厂中检查两种成品同时交付、分别停收和同时停收后的恢复。

字段规则集中在 [validate.py](validate.py)，供电相交与可放桩坐标集中在 [contract.py](contract.py)。

### 研究选项

- `--counts 2,3` 决定每层轮试的块数，`--root-k` 只覆盖根。默认不设台数上限。`--caps 24,8` 为前两层设单块制造机上限，后继层不延用最后一个数字。`--split-machines` 额外要求至少两个子块分到制造任务。这会漏掉纯运输邻区，须在实验记录中注明。
- `--encoding totals` 先定每条有向邻接上每种货的条数与总量。每条允许 1 到 20 个速率单位，n 条能实现的总量恰为 n 到 20n。在给定总量下按需枚举所有非降速率组，旧分组未完的选择仍可再试。`--encoding lanes` 直接为各带速建数量变量。`--limited-rates` 是另外一项实验，收窄非成品带速目录。速率单位以规格表为准，20 对应每 tick 一件。
- `--constructor auto` 中小题按 `lower.prefers_exact` 判断是否先走逐格，较大题可以走原生找图与 Python 路线。`--constructor python` 不启用原生路径。`--constructor native` 仍对原生不能忠实表达的题回退。种子决定尝试顺序，不改变验收标准。
- `--direct-first 16` 只决定直摆和再切的先后。`--plan-s`、`--direct-s`、`--join-s` 限制各次尝试。`--plan-work` 另限 CP-SAT 确定性工作量，`--task-limit` 方便截短一次试验。时限不保证操作系统启动、进程回收和落盘都能在同一时刻结束。
- `--contract 文件.json` 接收一份具体子题。已有核心位置、出矿轴和留空位置分别用 `--move-core`、`--turn-core`、`--move-reserve` 明确开放。跨块截片不能独立挪。`--fixed-children` 可关闭把本区选址权继续交给孩子。

## 读一份结果

`request.json` 保留原始条件与选择，`events.jsonl` 按 `path` 和 `task` 串起同一轮的开始与完成。每条 `proposal` 可用 `blocks.replay.replay_plan` 单独复原。兄弟早停分已开始和未开始。切换分法后不能把不同分法的成功区相加。

`report.json` 的 `status` 是本题结论。只有有图时才会写 `resolved.json`、`layout.json` 和 `manifest.json`。整厂通过后另有 `verification.json`。重验检查文件和摘要是否配套，并读原题重验图及成绩。摘要可以发现混用记录，不能独立证明时间测量真实。

长期库只接收有定义且复验成功的装箱投影，按相同尺寸、机身形状、禁占格和截面要求的蕴含关系复用。逐格层的原题证否仅在本次运行内按完整契约重用。旧版割库不会自动混入。新题、旧图与试探约束的区别见 [测试](tests/test_cache.py)。

## 合图、存货与边口

- [verify.combine](verify/combine.py) 导入子图前检查每张图的字段类型，合成后按父题验图。正常拼接入口 [seam.combine](seam.py) 还会先对每一张子图按各自的合同验收。
- 专箱允许预装其他货种。检查外泄时，首个物理通道既要挡住专箱约定的成品，也要挡住所有实际预装货种。例如电池箱预装了胶囊，紧贴出口的准入口放行胶囊时，静态验图不通过。把过滤移到第二格也无法挡住货物先上带。开局存货容量和机型规则见 [catalog.py](catalog.py)。
- 过界带端点由 `contract.pin_name` 生成，读图和接线用 `contract.parse_pin_name` 解析。只接受 `pin:0`、`pin:20` 这样的名称，拒绝 `pin:020`、带空格和带正负号的别名。缓存平移按同一规则改号。

## 已知待办

- **219 台仍未出图。** 尚未取得同时满足 6×6 留空、双品产量和停收后恢复的整厂图。子题验收通过和整厂未定分开记录。
- **整理合同与读写接口的依赖。** `contract.py` 的便利方法在调用时导入 `codec.py`、`validate.py`，这两个模块又要引用合同类型。模块初始化时没有互相等待，后续可把读写和派生入口移到调用侧，消除这组双向依赖。
- **评估布线代价。** [lower/router.py](lower/router.py) 的转弯额外代价 0.2 和拥塞惩罚是搜索偏好，尚未在整厂上比较其收益。它们只影响路线尝试顺序，没有无解证明权限。

## 回归

在[仓库根目录](../../../pytest.ini)和[分块法目录](../pytest.ini)直接运行 pytest，默认范围都是本包的 `blocks/tests` 常规用例。其他旧目录的测试可以显式指定路径运行。以下示例在仓库根目录执行。

```bash
pytest -q
pytest -q -m smoke
```

第一条 pytest 命令检查合同、分块、回割、调度、缓存、合图与验收。它不启动外部求解进程，也不编译原生程序。第二条只跑冒烟测试，包含真实进程、并发提交、原生编译、误报无解检查和 19×10、14×14 大块走线，需要前述构建环境。测试把构建和运行文件放在临时目录。两组一起跑可用 `pytest -q -m "smoke or not smoke"`。

[误报无解检查](tests/test_false_infeasible.py) 先跑几道题，记下求解器实际用到的有解模型和解，再固定一部分解重新求解。解还在，判无解就是误报。它不看模型怎么写，改了建模方法也跟着测。新增的模块如果会求解却没被这些题跑到，检查会失败，需要在 `run_cases` 里补一道能跑到它的题。

交付前从仓库根目录执行 [验收](验收)。它先用独立配置显式收集每个测试文件，按 `smoke` 标记划分，再逐名核对仓库根目录、分块法目录和 blocks 目录的常规组与冒烟组。漏收、多收或重复都会报错并停止。

正式执行时，两组都要按独立名单逐项核对实际调用和通过结果。一项测试可能有多份子测报告，仍只计一次调用。只收集、跳过、重复执行、缺少通过报告均无法通过正式验收。只想检查收集时，显式运行 `求解器/分块法/blocks/验收 --collect-only`。

```bash
求解器/分块法/blocks/验收
```

另有历史合同回放，可用已有正例集合和实际跑出的新库执行。

```bash
求解器/分块法/blocks/运行 replay "$positive_json" --book "$store/search.db"
```

回放检查合同读写、收支、截面、装箱与有效割命中，对正例组里的任何未定、未重证或误拒返回非零。开局、行为与交付目标仍需整厂验收。真实驱动报告见 [验收样本](tests/evidence/README.md)。
