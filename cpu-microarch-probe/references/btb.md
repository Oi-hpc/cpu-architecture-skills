# 直接跳转的有效前端容量

在原生 AArch64 或 x86-64 Linux 上运行。扫描暖态下的一串无条件直接跳转，将 `--cpu` 换成目标物理核允许的逻辑 CPU，输出指定新目录。

```sh
python3 -B scripts/btb.py --cpu "$CPU" --out btb-run
```

每轮打乱活跃跳转数、间距、页内起点与顺序对照的执行次序。默认每串有 32～16,384 个站点，间距为 8、16、32 或 64 B，指令区从 4 KiB 对齐锚点后的 0 或 64 B 开始。每窗先热身 16 圈，再执行至少 262,144 次站点访问。相同数量的站点循环访问相同的字节跨度。直接跳转依次到达下一站，顺序对照执行整段 NOP。x86 使用 5 B 直接跳转、8 B NOP；AArch64 的跳转和 NOP 各 4 B。两组的退休指令数分别按各自的动态代码核验。

1. 读 `score.json` 中每种间距的 `curves`。有完整硬件周期时用周期/站点，其余情况整次扫描统一用 ns/站点。每个原始窗口记录动态圈数、工作量、PMU 的 enabled/running 时间；返回值校验实际圈数。两组的循环控制各自计入窗口。对照含更多 NOP，判读时比较各自随站点数变化的相对斜率。
2. `layout_edges` 标记直接跳转相邻点增加至少 15%、超出同布局顺序对照的增幅至少 10 个百分点、且延续到下一个尺寸的候选。至少 3 次重复中须有 80% 的配对轮次支持它。`same_span` 按相同代码跨度列出不同站点数和密度，可识别固定字节数上同时发生的退化。第二组热窗读取 Linux 通用 L1I 读缺失、ITLB 读缺失及全部分支误预测；平台语义需核对。若本机有文档化的等价原始事件，可通过 `--l1i-event 0x...`、`--itlb-event 0x...` 指定。先看运行覆盖率和 errno，未支持的事件保留 null。
3. 查看 `effective_capacity_candidates`。同一区间要在至少两种间距和两种起点重现，且两个取指相关事件均可测、未出现明显上升。所得单位是该负载的活跃跳转站点。对宽区间可用 `--sites` 在两端加密，并在其后保留至少一个大尺寸点。未检出稳定区间时，仍保留逐布局曲线。规律布局的响应还受取指行、预取、解码及地址映射影响，多个台阶均需其他证据归因。总项数、具体哪一级命中以及物理路数无法由这张表唯一确定；`physical_ways` 记录为 null。
4. `manifest.json` 保存输入、编译参数、源文件与 ELF 哈希。`score.json` 中每个函数的 `first_pc`、`end_pc`、站点数和间距定义本次运行的布局：第 i 个站点位于 `first_pc + i*stride`。驱动在计时前检查每个已链接跳转的指令和位移或顺序 NOP，以及首尾跨度。原始样本、指令源和 ELF 保存在同一目录。

对照布局的思想可参考[杰哥的 Apple M1 BTB 测量](https://jia.je/kb/hardware/cpu_microarchitecture.html#btb)。

## 用已知 BTB 配置检验实机曲线

在选择候选与判据时冻结输入、布局划分及其他 CPU 参数。对于提供所需接口的 AArch64 SE 模型，下面两步先生成能同时在实机和 gem5 上运行的同一份静态 ELF，再逐个测量已知配置。示例的小矩阵有 16 种布局与对照，每个候选各模拟 16 个 ROI。`M5OPS`、`GEM5`、`CONFIG` 和 `PROFILE` 分别指向 AArch64 m5ops 对象、仿真器、SE 配置脚本和冻结的 JSON 参数文件。示例适配器要求脚本接收 `--profile` 和客体命令行，使用 `system.detailed.branchPred.btb`，并包含唯一的 `root = Root(full_system=fs, system=system)` 初始化点。其他配置可以使用下文的曲线导入协议。

```sh
python3 -B scripts/btb.py --cpu "$CPU" --out btb-marked --m5ops "$M5OPS" --sites 64,256 --strides 8,32 --offsets 0,64 --trials 5 --target-sites 8192 --warm-laps 8
python3 -B scripts/btb_gem5.py --native btb-marked --gem5 "$GEM5" --config "$CONFIG" --profile "$PROFILE" --entries 128 --ways 1,4 --jobs 2 --out btb-models
```

生产器从每次 gem5 运行的 `config.ini` 检查实例化的 SimpleBTB 和索引策略的项数、路数，验证客体输出的实际首尾 PC、预热和测量圈数，按 workend 的 tick 提取 `system.detailed.numCycles`。保留每个窗口的配置、marker、统计与日志哈希。较小的已知容量能用少量布局核验“一路与四路是否可区分”。把候选容量改成实机感兴趣的范围时，扫描站点数也应覆盖相应范围的两侧。

其他仿真器或多级组织可以用相同的曲线协议导入。先生成模板，再分别用实际模拟结果填充候选。

```sh
python3 -B scripts/btb_candidates.py template --native btb-run --out empty-candidate.json
python3 -B scripts/btb_candidates.py compare --native btb-run --models model-a.json model-b.json --holdout-offsets 64 --out fit.json
python3 -B scripts/btb_candidates.py selftest
```

模板的 `schema` 为 `btb-model-curves-v1`。每个候选记录实际配置的 `model_id`、`btb_levels`（从前到后按层列出整项数 `entries` 和路数 `ways`）、仿真器哈希 `simulator_sha256`、排除候选 BTB 变更后的共同配置哈希 `fixed_config_sha256`，以及候选完整配置哈希 `config_sha256`。导出时从已运行的模型配置读取这些值并保留原件。每个 `rows` 项填写这一布局实际 ROI 的**总核周期** `roi_cycles`，评分程序按实际访问站点次数归一化；`unit` 固定为 `core cycles / visited site`。从运行记录核实模板里的同一 ELF 哈希、ISA、预热圈数、站点数、控制类型、间距、起始偏移、实际首尾 PC、跨度、计时圈数和访问次数。评分器逐项比对所有输入，拒绝缺行、重复控制、不同布局和混用纳秒。实机每窗的周期与退休指令均需全程计数。

默认最高代码偏移完整留出，其余偏移用于比较训练布局。训练及留出各自按硬件重复轮次分别计算直接跳转成本、顺序执行成本和两者比值的平均绝对百分比误差，三项等权。某候选必须在至少 80% 轮次上比每个竞争者好超过 3 个百分点，且三个分项的中位误差均在 20% 以内。只有同一个候选在训练与留出都满足此条件，结果才报告 `stable_best_in_supplied_family`。平局、绝对误差过大或留出翻转时保留多候选。`fit.json` 保留每组布局的分项误差、逐轮得分和配置标签。模型族内的最优配置可用于下轮架构探索；其他组织也可能产生相同曲线。自检含已知标签、完全相同的曲线、训练与留出排名相反，以及无效输入三类拒绝样例。
