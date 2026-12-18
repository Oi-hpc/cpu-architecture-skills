---
name: cpu-microarch-probe
description: 用原生微基准和 PMU 逆向 x86 或 Arm 的执行吞吐、分支、重命名、乱序窗口、缓存与地址翻译。支持单平台 CPU 深度评测、架构图与离线报告，AArch64 同核双线程和转发矩阵，以及 gem5 约束和 SoC 共享资源的对照实验。
---

# CPU 与 SoC 微架构实测

做单平台评测、架构图或复用旧数据时，先看[单平台采集、图表与完整性检查](references/single-platform.md)。有 `profile.json` 时可在工作站直接运行 `python -B scripts/uarch_report.py --profile 画像目录 --out 新报告目录`。已有数据先复算再决定补测项。架构图的估算值用 `~`，保留测量区间和换算假设。

在支持 SVE 的 Arm 核上，[单核架构图](references/single-platform.md#单核架构图)将 NEON / SVE 的寄存器容量放在同一框，执行通路数放在另一框。两种位宽的估值分别标注、分别链接到证据，不能相加。谓词寄存器单列。

先分清是给已知设计测参数，还是要在几种设计之间作判断。测参数时，选一个能把资源从够用推到不足的软件变量。判别设计时，先写出各候选在同一组对照下会给出什么不同结果。如果所有候选都符合观测，继续寻找能区分它们的条件。如果全都不符，重新检查实验假设和遗漏的机制。[杰哥《CPU 微架构逆向方法学》](https://jia.je/hardware/2024/12/27/cpu-uarch-reverse-engineering-methodology/)

设计探针时写清目标部件、待测硬件量、施压代码、预计触发瓶颈的条件、软件变量与硬件量的换算关系，以及可观察的周期或 PMU 指标。例如逐渐增加两条独立慢加载之间的填充指令，看两次加载何时失去重叠。这个间隔能估计有效乱序窗口。要归为 ROB 容量，还需核实微操作拆分并改变填充类型，检查寄存器和调度队列是否先满。用最终 ELF 的反汇编检查编译和链接结果，涉及内存映射时核对实际页面。区分芯片文档、OS 报告、直接测量、模型推断和未知项，保留核型、固件与 SMT 条件。

AArch64 上进一步判别执行资源、浮点排队、混合写入、同核竞争和页间距效应，见[执行、排队与翻译的鉴别实验](references/pressure-controls.md)。

## 在目标机开始

在目标机的可写实验目录运行探针。可以用安装目录中 `scripts/probe.py` 的绝对路径，也可以把整个 `scripts/` 复制到实验目录。远程工作沿用该机器已有的连接方式。下例采用复制后的相对路径，JSON 留在实验目录。Windows 通常用 `python` 代替 `python3`。

```sh
python3 -B scripts/probe.py inventory --out host.json
python3 -B scripts/probe.py cache --sizes-kib 32,512,8192 --out cache.json
```

先读 `host.json` 中的 ISA、允许的 CPU、核型、SMT 兄弟、缓存共享掩码和 NUMA。选择一个空闲物理核并记录内存放置，设定下文示例中的环境变量。用 `CPU` 指定测试核，`NODE` 指定它所属的内存节点。按实验需要选用 `CONTROL`（另一末级缓存域的控制核）、`PEER`（同一物理核的第二个硬件线程）和 `CPUS`（逗号分隔的核列表）。异构平台按核型单独测。绑定、PMU、页大小、虚拟化或翻译执行的判别方法见[平台说明](references/platforms.md)。没有编译器时仍可交付发现的拓扑和待测项。

## 按问题选实验

在 AArch64 上估计调度、加载和存储窗口时，先读[队列压力与指令重排对照](references/queue-pressure.md)。在空闲物理核和跨 LLC 控制核上运行 `numactl -C "$CPU,$CONTROL" -m "$NODE" python3 -B scripts/queues.py --cpu "$CPU" --control "$CONTROL" --out pressure`，或给完整画像加 `--queue-control "$CONTROL"`。核号和内存节点按拓扑替换。先检查随机链终点、指令数、有效配对和额外补填，再对照等待操作放在前后两种安排，报告可复现的区间。并行随机链只用于估计可利用的并行度。

在原生 AArch64 或 x86-64 Linux 上，`python3 -B scripts/profile.py --cpu "$CPU" --out core-profile` 可以一次采集拓扑、寄存器写入窗口、缓存依赖延迟、分支、嵌套返回、存储转发和标量 FMA。输出使用新目录。`profile.json` 汇总有单位的实测结果及不可用项。只研究寄存器时运行 `python3 -B scripts/prf.py --cpu "$CPU" --out prf-run`，会自动加入本机支持的指令、半数 NOP 和混合目的类型。输出中各字段和复核方法见[寄存器重命名容量](references/register-capacity.md)。

| 想知道什么 | 随附入口 | 最有辨识度的对照 |
| --- | --- | --- |
| L1D 到内存的有效访问代价 | `cache --sizes-kib ...` | 每个尺寸随机单环、每次加载依赖上次结果。围绕容量密集采样，再分别改变页大小和独立链数 |
| 存储结果供给下一条加载的代价 | `forward --cpu N` | 同址、完全包含、部分重叠、行内不对齐、跨行和无重叠九种布局，保持写入数据的递推相同 |
| 同一条融合乘加的操作数旁路 | `fma --cpu N` | 标量 FP64，上一条结果分别回到加数或乘数。比较经过数值校验的两条循环依赖 |
| 有效乱序窗口与重命名压力 | `window --sizes-kib ... --gaps ...` | 两条独立加载链，改变每个间隔的填充数。交叉比较 NOP 与写 GPR、小热集与经验证的慢工作集 |
| 条件分支对方向顺序的敏感性 | `branch` | 同一段代码、相同方向计数，比较分组和打散输入的成本及误预测事件 |
| 嵌套返回的有效深度 | `returns --depths 4,8,16,24,32,48,64` | 同一深度的嵌套调用与平坦调用有相同数量的内部调用和加法，比较单位调用成本曲线 |
| SMT、共享缓存域、NUMA 与插槽之间的交接 | `handoff --cpu A --peer B` | 按真实共享掩码选核对。对一条共享缓存行计量半往返，两端各自核实绑核 |

将表内的大写 CPU 编号和省略的数列换成实测平台的值。`window` 的容量按**每条链**填写，两条链的总工作集为其两倍。默认尺寸适合试运行。用 `cache` 或目标机 PMU 证实工作集足够慢之后，再解释窗口拐点。前端取指与 BTB 容量、ROB/PRF 的鉴别、指令延迟与吞吐、访存并发和页表实验的实施方法见[实验与判读](references/experiments.md)。

## 扩展微架构探针

在原生 Linux 上执行 `python3 -B scripts/profile.py --extended --cpu "$CPU" --out extended-profile` 可以同时运行下列测量及原有单核画像。保留作业允许的多个 CPU 供核间矩阵选择。只关心某一项时使用对应脚本，均接受 `--cpu N --out 新目录`。

| 要检验的指标 | 入口及判读 |
|---|---|
| 直接跳转有效容量、间距与前端瓶颈 | [btb.py 的数量、间距与顺序执行对照](references/btb.md) |
| AArch64 的 ITLB 组数与路数、BTB 地址冲突、方向历史和多分支关联 | [frontend_sweep.py 的页映射、固定 PC 和布局对照](references/frontend-sweep.md) |
| 分支历史的有效距离、哪些填充影响后续预测 | [history.py 的同址分支对照](references/branch-history-layout.md) |
| 返回预测深度 | [ras.py 的指令和栈访存匹配、自动加密及事件要求](references/ras.md) |
| ROB 在不同指令组成与排列下的有效窗口 | [rob.py 的同组成对照与已知 gem5 配置验证](references/rob.md) |
| 代码布局对预测的影响、模型能否预测变化方向 | [history.py 配对布局与 history_compare.py 模型验收](references/branch-history-layout.md) |
| 核间交接延迟矩阵 | [handoff_matrix.py 的拓扑选点、双向测量和计时边界](references/handoff-matrix.md) |

## 方向模式、间接目标与地址翻译

复测 Chips and Cheese 条件分支曲面或判断训练、代码位置与输入排列的影响时，先读[原版 BranchHistoryTest 和同地址计数对照](references/branchhist.md)。用 `scripts/export_branchhist.ps1` 导出完整 AArch64 测试，`scripts/branchhist.py` 复核原版输出、采集和重算配对计数。跨架构的快速扫描使用下面的入口。

在 AArch64 或 x86-64 原生 Linux 上，先选空闲核，执行 `python3 -B scripts/strategy.py --cpu "$CPU" --out strategy-run --trials 7 --require-pmu`。五组实验依次测方向学习、间接跳转、页布局、前端取指和嵌套调用。要纳入单核画像，可给 `profile.py` 加 `--strategies`。未核实 2 MiB THP 可加 `--base-only`。4 KiB 基页或 64 B 行不满足时跳过翻译组，保留失败原因和其他已完成的组。

用 `--tests tlb --pte-groups` 单独比较拆分后的 4 KiB 页在不同权限分组和对齐下的表现。校准前阅读[对照设计、复核命令和判读边界](references/strategies.md)，尤其注意全窗口误预测的分母、THP 核验及同 L3 活动。先查 `summary.json` 的缺测，再看各组 `score.json` 中的配对差和原始计数。

## 用对照排除错误解释

先看[机制判别实验与适用条件](references/contrasts.md)。Linux 上用 `python3 -B scripts/contrast.py --cpu "$CPU" --control "$CONTROL" --panels walk,early,late --out compare` 检查并行访问、翻译和分支恢复。核号按实际拓扑替换。按需加 `split`、`write`、`probe`、`distance`、`fixed`、`cache` 或 `mix`。其中 `cache` 的几何和计数器有专门要求，`mix` 限 AArch64。多核用 `contrast_load.py`，只在有空闲物理核时单独运行。

先验收工作量、输出、干扰和正负对照，再读 `contrasts.json`。分开记录“某种机制解释了事件变化”和“改动改善了其他负载的周期”。若两者相反，保留实验，继续查上下游时序。

## 从一个核扩展到 SoC

双核先选两个物理核。`python3 -B scripts/probe.py sharing --cpu A --peer B` 比较同一计数器、同行不同计数器与各占一行；`python3 -B scripts/probe.py batch --cpu B --peer A --lines 1,4,16,64` 在 B 核计时首次读。交换 A/B 复测。详细的计时边界，以及同域多核、跨 NUMA 的实验设计见[双核与多核验收](references/soc-characterization.md#双核与多核验收)。

查核间交接、跨节点访问或设备吞吐时，分别记录发起请求的核、数据实际驻留的位置和后台流量。随附的 `handoff` 和 `cache` 提供单行交接与依赖读基线。核对与内存节点的交叉实验、缓存行读写前史、互连和内存控制器计数、DMA、频率域，以及 TLB 和压缩的专项对照，见 [SoC 共享资源的测量与建模](references/soc-characterization.md)。文中列出可选用的外部工具和需要按平台构造的实验。

## 读数与交付

如果多个机制都能解释一个误差，先找出能让它们给出不同预测的输入。修改模型时，用同一热段的计数核对规则在哪里生效，再用冻结配置检验新输入。预取、执行端口和访存的对照方法见[用对照实验检验候选机制](references/model-calibration.md#用对照实验检验候选机制)。

遇到执行单元数、发射宽度、SIMD 或访存建模任务，先查该核的厂商资料与编译器调度定义。再用按操作数区分的依赖链、不同指令比例的资源竞争、存储转发矩阵和带负载延迟做交叉验证。数据预取可用逐圈预热、访问模式与消费速度对照检验，见[预取的性能表征](references/model-calibration.md#识别数据预取对性能的影响)。参数的出处、具体实验与统计口径见[面向性能模型的校准方法](references/model-calibration.md)。

要估计向量计算宽度、每拍可并发的读写数，或解释某个真实程序的 gem5 周期误差，可按[向量与 L1 读写对照](references/experiments.md#向量计算与-l1-读写吞吐)和[从应用热点归因到单项修正](references/model-calibration.md#从应用热点归因到单项修正)为目标 ISA、PMU 和程序选择指令、事件及热段。

- 工具以相同种子配对各变体，每轮打乱条件顺序。`samples` 是按执行顺序保存的原始记录，`cases` 解释每个编号，`summary` 给出每单位工作的中位数和范围。各模式的分母写在 `unit`，窗口实验的一个单位含两条加载及两段填充。
- 使用 `--trials` 增加重复，`--steps` 拉长计时窗口，`--save-binary` 留下本次确切的可执行文件。内存实验中 `measured_laps_per_stream` 给出计时区实际覆盖的环数。短试跑不足一圈时，用完整一圈及加倍步数复核关键拐点。Linux 仅在整个本线程用户态 PMU 事件组完整运行时给出硬件周期。分支与返回实验附带可用的分支计数。Windows、macOS 和 PMU 受限环境仍可比较稳态纳秒数。空计数保留为未知。
- 找到候选拐点后，在前后加密取点，换种子或同类物理核复测，检查反汇编、指令数、频率、共用资源和另一种解释。若控制组同样变慢，或差值落在重复波动内，报告可观测范围和下一项区分实验。
- 交付时给出机器及执行条件、原始记录、关键曲线、指标单位和置信边界。例如“在此填充与负载下，可重叠窗口约落在两次采样间隔之间”，并说明哪些物理表项数仍待确定。用于 gem5 时，先拟合微基准曲线，冻结配置，再用未参与调参的程序检验周期误差和优化加速比。

本技能整理了原文关于改变指令序列、比较性能拐点和核间交接的实验思路。文中 Intel、Apple 和开源处理器的案例可用于提出候选解释。各目标平台独立建立其测量记录。[《CPU 微架构分析》](https://jia.je/kb/hardware/cpu_microarchitecture.html)
