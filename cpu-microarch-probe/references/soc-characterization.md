# SoC 共享资源的测量与建模

一个核变慢时，先列出请求从核经过哪些共享资源才能取得数据。选择一个能改变其中一段路径、又能保持业务工作量的对照。下列方法用于 x86 和 Arm。表中的工具来自上游项目或厂商，当前技能自带的入口见 [SKILL.md](../SKILL.md)。

## 核间通信、共享缓存和片上互连

| 对照 | 做法 | 可估计的量 |
| --- | --- | --- |
| 请求核 × 内存节点 | 每个 NUMA 节点选物理核，独立绑定线程和内存，首次触页后用 `/proc/<pid>/numa_maps` 核实驻留。用超出 LLC 的依赖读测每个源节点到各目标节点，并保留相反方向。另测每个源核读取其本地小热集作对照 | 各方向到内存的空载时延。按实测区别同域、同插槽跨域和跨插槽访问 |
| 缓存行此前由谁读写 | 固定数据页驻留节点与接收核，比较接收核自己预读、两核均预读、另一核最后写入三组。用独立的控制行同步，准备一批数据行后计时接收核的首次读。写者移近、移远各做一轮。测写所有权转移时另做交替写入 | 读共享数据、读取另一个核最近写过的数据、反复转移写权限的有效成本。缓存状态标签需额外事件或实现文档确认 |
| 两组流量会在哪里竞争 | 先测 A、B 各自独跑，再同跑。A 用固定的依赖链，B 用不重叠缓冲区。把 B 从同 LLC 移到异 LLC，或仅改变 B 的内存节点。再把 B 的工作集从可驻留 LLC 换成超出 LLC，并匹配实到流量 | 哪些放置会干扰 A，干扰随共享缓存压力或外部流量怎样变化。若两种放置到达的带宽范围不重叠，单列该条件 |

Linux 的共享掩码、NUMA 距离和 PCI 设备的近邻关系可用于选取测点。记录实际页归属、线程迁移、SMT 兄弟活动和同步方式。技能的 `handoff` 返回单行往返的一半，含轮询与同步。要讨论方向不对称，用有方向的首次读或请求方本地计时。单靠核间时延分组仍有多种物理连线、跳数和目录协议能解释。[Linux NUMA 策略](https://docs.kernel.org/admin-guide/mm/numa_memory_policy.html) · [Arm ASCT 的核间及 NUMA 实验](https://github.com/arm/asct/blob/main/docs/memory.md) · [原子操作与缓存行状态的实测研究](https://htor.inf.ethz.ch/publications/img/atomic-bench.pdf)

**两核读共享数据。** 在一个核独读的基线上，再比较两核读同一数组和各读一份数组，分别选同 LLC 与不同 LLC 的核对。分别做每核工作集相同和两核合计的唯一缓存行数相同的对照，固定页放置，保留私有缓存之外的测点。这样可以分开检查共享访问、总容量压力与后台读带宽。Chips and Cheese 在网卡上的 24 核鲲鹏 920 子系统观察到同一数组被第二个核读取时 L3 延迟曲线改变。其他型号应重新检验这种行为。[鲲鹏 920 原始实测](https://chipsandcheese.com/p/huaweis-kunpeng-920-and-taishan-v110)

**同一核对的地址差异。** 固定核对、内存节点和交接操作，让同一批自有缓存行逐条重复接受测量，随机轮换测量次序。分别报告同一行的重复波动和不同地址的中位数分布。地址间差异稳定超过同址噪声时，再检查缓存行的初始状态以及可获得的归属代理计数。读对端最后写过的数据和两端反复写交接应分别计时。这在 Ice Lake-SP 上有实证，其他平台的归属机制仍需本机证据。[Jacen Li 的多地址核间测量](https://jacen.li/writings/core-to-core-is-not-core-to-core/)

## 双核与多核验收

**1. 写共享与伪共享。** 用 `python3 -B scripts/probe.py sharing --cpu A --peer B --steps 262144 --trials 7 --out sharing.json`。两个线程都执行相同次数的 relaxed 原子加，依次比较同一计数器、同行不同计数器、各占一行。后两组直接回答字段分行的收益。每线程独立计时，查看每轮 `overlap_ns` 相对两线程窗口的比例；若重叠很短，增加步数并复测。总吞吐为两线程的操作总数除以联合窗口，单核吞吐各用 steps 除以自身窗口。固定内存归属，并核验行宽、两个物理核及频率。保存二进制检查 AArch64 LSE、独占加载/存储重试循环或 x86 原子指令，以及可能的运行库分派。[原子操作实测方法](https://htor.inf.ethz.ch/publications/img/atomic-bench.pdf)

**2. 批量核间交付。** 用 `python3 -B scripts/probe.py batch --cpu B --peer A --lines 1,4,16,64,256 --steps 1024 --out batch-ab.json`，交换核号另存一份。B 首次触页，两线程重复使用同一批行。每轮 A 写每行一个 64 位字，发布在独立控制行，B 收到通知后在本核计时读取，校验和后用另一行确认。另测 A 预读、B 自己预读、只交换控制信号和读时钟三种条件。前 16 轮预热。主指标是每批接收端扫描时间；`exchange_ns / units` 是含准备、通知、读、校验和确认的平均迭代时间。比较计时器空窗，并保留原始值。随批量画 ns/批与行/秒；有效载荷是每行 8 B，实际互连字节量需要事件佐证。A 预读组允许两核在预热后同时驻留。指定内存绑定后再交换核号有助于分离方向与页归属。

**3. 一个共享末级缓存域内的核数扩展（实验设计）。** 按拓扑选择 1、2、4、8 个物理核，受实际域大小限制。让各核读不重叠区域，先固定每核工作集，再固定合计工作集，两组都记录是否越过私有缓存或 LLC 容量。固定页归属，同步起跑，按共同稳态窗口报告总带宽、每核带宽、实际频率和 DRAM 流量。另固定一核跑随机依赖链，将其他核从同域移到异域，按相同实到带宽比较探测核 ns/加载。可用未参与拟合的核数或放置检验预测。吞吐拐点可约束共享带宽，具体瓶颈还要结合各级缺失与互连事件。[多核带宽实测](https://chipsandcheese.com/p/a-peek-at-sapphire-rapids) · [鲲鹏 920 对照](https://chipsandcheese.com/p/huaweis-kunpeng-920-and-taishan-v110)

**4. 页归属与最后写者交叉（实验设计）。** 固定请求核，各选一名同域和跨域写者，均与请求核分离。让两名写者分别准备位于本地、远端节点的数据，共四格。每格用同样大小的一批行、同步和首次读窗口；预先放置页并核实实际驻留。翻转请求方向重测，增加超 LLC 的随机读作为访问内存的参考。记录每格的接收延迟、目标内存控制器读事务，以及可用的一致性响应事件。若只能测时间，报告页位置、写者位置和两者交互对延迟的影响。需要额外证据才能确定数据路径及目录结构。[Arm ASCT](https://github.com/arm/asct/blob/main/docs/memory.md)

共享副本数对写入可见时间的影响留作进阶项，先标定读者确认与屏障随参与核数增加的成本。

## 内存控制器与满载时延

已有的[依赖链加背景流量实验](model-calibration.md#负载下的访存延迟)可扩成一组曲线。分别选本地内存、同插槽其他域和跨插槽内存。对每条路径逐步增加读流、写流、混合流强度，绘制横轴为**实到带宽**、纵轴为**探测核每次依赖加载的纳秒数**的曲线。保持探测链、页大小和访问局部性相同。在读写比例或速率间留出未参与拟合的条件。在重复测量中看到带宽趋平且延迟上升，可给出该流量模式下开始排队的带宽范围。若只有带宽趋平，改变流量源数量或每个源的请求并发度，检查是否受注入端限制。

- x86 可参考 Intel MLC 的延迟、带宽矩阵。跨 ISA 可参考 Mess 的读写比例扫描。鲲鹏 KMLT 可独立指定 CPU 和内存节点，控制读、写、混合及注入间隔。华为列明它支持部分 920 新型号和 950 服务器，先核对工具和本机支持情况。[Intel MLC](https://www.intel.com/content/www/us/en/developer/articles/tool/intelr-memory-latency-checker.html) · [Mess 研究](https://arxiv.org/abs/2405.10170) · [Mess 维护版本](https://github.com/bsc-mem/Mess) · [鲲鹏 KMLT 文档](https://www.hikunpeng.com/document/detail/zh/kunpengdevps/profiler/diagnosis/KunpengDevKitCli_0157.html)
- 分开记录程序处理的字节、末级缓存缺失、控制器读写事务，以及事件定义能换算出的实际传输字节。普通写可能引起写分配和回写。相同的程序读写比例在控制器侧可能产生不同的读写比例。计数单位未核实时保留事务数和时间。要探索 DRAM 调度，在超出 LLC 的工作集上固定请求并发度和读写比例，分别改变地址局部性、把读写成批或交错发出。若能取得控制器的行命中和读写切换事件，可结合延迟差检验候选调度策略。

## 用核外性能计数器定位经过的部件

在目标机查 `/sys/bus/event_source/devices/`，记录候选实例的 `events`、`format`、`cpumask` 和可用过滤条件。HiSilicon 的 L3C、归属代理 HHA、内存控制器 DDRC，以及部分平台的 NoC 事件可作为查找入口。Arm CMN 驱动还支持按节点类型汇总或按节点 ID 筛选。以本机驱动枚举的实例和支持的过滤器选择测点，各代芯片的编号与事件含义要分别核对。HiSilicon 的 `cpumask` 指示从哪个 CPU 打开计数器，请求来源由事件本身及来源过滤器决定。[Linux HiSilicon uncore PMU](https://docs.kernel.org/admin-guide/perf/hisi-pmu.html) · [Arm CMN PMU](https://docs.kernel.org/admin-guide/perf/arm-cmn.html)

用同一阶段边界记录目标节点 DDR 读写、可用的探测/响应或链路流量，以及程序完成的操作数。取邻近空载窗估计背景，保留重复波动和事件实际计数时间。分母明确到每操作、每秒或每事务。同一笔流量经过多个端口，逐端口的计数各自保留。若换内存节点使目标控制器计数随之移动，且核间交接对照只增加一致性流量，就获得了两种流量走不同路径的证据。只有端点周期时，交付端到端代价与候选解释。

## TLB 与数据压缩的鉴别

- **地址翻译。** 比较占用相同数量缓存行的两条随机链。一条每页只取一行，另一条在换页前遍历页内多行。扫描活跃页数，分别验证基础页和大页的实际映射，同时记录数据缓存缺失、可用的 TLB refill 和页表遍历事件。不同页大小、指令与数据翻译分开报告。`lmbench tlb` 适合找最先显现的 TLB 容量拐点。进一步推断层数、并行页表遍历或组相联结构需要能使候选结构产生不同结果的额外实验。[lmbench 方法](https://raw.githubusercontent.com/intel/lmbench/master/doc/tlb.8)
- **数据压缩。** 固定自己的缓冲区、地址顺序、指令和页放置，在原处依次填满全零、重复非零字、小范围差值和伪随机数据。预先写实全部页面，将生成数据移出计时区，访问索引放在独立数组。分别扫过 LLC 容量附近和远大于 LLC 的工作集，同时观测容量拐点、单位工作 LLC 缺失、应用有效带宽和可核实计量位置的外部流量。只有下游带宽改变时，缓存驻留容量仍未确定。可用公开的 BDI、FPC 算法离线预测候选模式，再以新的混合数据检验。若候选算法预测相同，只报告对内容的敏感性。支持压缩分配的 NVIDIA GPU 可用官方 CUDA 样例做已知机制的对照。[BDI 原论文](https://www.cs.utoronto.ca/~pekhimenko/Papers/pact12_pekhimenko.pdf) · [FPC 原论文](https://pages.cs.wisc.edu/~alaa/papers/tr1500_frequent_pattern_compression.pdf) · [CUDA 压缩内存样例](https://github.com/NVIDIA/cuda-samples/tree/master/cpp/3_CUDA_Features/cudaCompressibleMemory)

## PCIe、DMA 与设备端计算

| 想拆开的时间 | 实验和读数 |
| --- | --- |
| DMA 映射与实际搬运 | 分别计时映射/解除映射，以及复用已映射缓冲区时从提交到完成的时间。Linux `dma_map_benchmark` 可作前者的参照。做后者时固定源、目的 NUMA，扫块大小、批量与并发请求数，验证完成数和内容。小块单请求近似给出固定开销，大块稳态给出有效吞吐。[内核映射基准源码](https://raw.githubusercontent.com/torvalds/linux/master/kernel/dma/map_benchmark.c) · [DPDK DMA 性能工具](https://doc.dpdk.org/guides-24.03/tools/dmaperf.html) |
| 主机与 PCIe 端点 | 核实端点和上游桥的归属，然后分别测主机到设备、设备到主机和双向并发，保留协商链路宽度、速率及实际完成的字节。用对应根端口或端点计数验证流量经过 PCIe。片上内存到内存 DMA 的结果仅覆盖该复制路径。Linux 的 HiSilicon PCIe PMU 文档以 Hip09 为例，移植先检查本机导出的事件和过滤范围。[hwloc 设备近邻关系](https://www.open-mpi.org/projects/hwloc/doc/v2.11.2/a00348.php) · [HiSilicon PCIe PMU](https://docs.kernel.org/admin-guide/perf/hisi-pcie-pmu.html) |
| 加速器计算与访存 | 有可用 GPU/NPU 时，先测数据驻留设备内存的内核，再加入实际输入输出传输。改变算术强度、工作集和批量，按相同字节口径画 Roofline。记录主机提交、设备执行、复制与完成时间，异步重叠的阶段按时间线解释。可以约束特定精度下的持续算力、各层有效带宽和启动开销。对共享系统内存的设备，还可比较 CPU 与设备各自独跑和同跑时的吞吐及控制器流量。[Berkeley Lab ERT](https://amcr.lbl.gov/departments/computer-science-department/ppan/roofline-performance-model/empirical-roofline-tool-ert/) · [CUDA 传输与计时方法](https://docs.nvidia.com/cuda/cuda-c-best-practices-guide/index.html) |

## 频率域、功耗与真实负载

固定前台工作和核位置，让另一物理核在相同或不同的 CPUFreq 策略域施加相同后台工作。比较热稳态的前台工作量/秒、每单位工作周期、实际频率与温度。Linux 的 `related_cpus` 给出策略覆盖的 CPU，`scaling_cur_freq` 的含义随驱动变化，可能只是最近请求的频率。若有匹配的能量计数域，记录 `energy_uj` 的区间差、回绕范围与工作量。测得的是该域的能耗。两核同降频还可能来自共同的封装功耗或温度限制，物理时钟树需独立证据。[Linux CPUFreq](https://docs.kernel.org/admin-guide/pm/cpufreq.html) · [Linux Powercap](https://docs.kernel.org/power/powercap/powercap.html)

回到业务时，按处理阶段对齐同窗数据。设备提交到完成、线程就绪到上核、真正执行的 CPU 周期可分别计量。支持 Arm SPE 的机器可用访问指令样本核对慢加载所在的代码和可解码的数据来源，保留采样条件与比例。块均值的波动与单请求尾时延分别报告。[Linux 跟踪事件](https://docs.kernel.org/trace/events.html) · [Linux perf 的 Arm SPE 说明](https://raw.githubusercontent.com/torvalds/linux/v6.12/tools/perf/Documentation/perf-arm-spe.txt)

## 把结果送回 gem5

先保留现有模型的对照。端点时延与带宽曲线能约束给定平台的有效路径成本。探索读写调度或 DRAM 组织时，可用 `MemCtrl` 和 DRAM 时序模型，让候选模型预测未拟合的读写比例和放置。探索两核共享与片上网络时，可先用现有经典缓存层次做基线，按问题引入 Ruby 的一致性控制器和 Garnet 的链路、路由器与争用。需要隔离核发出请求的速度与内存响应时，可在 gem5 使用 `PyTrafficGen` 施加已知流量，随后再用同一段应用热循环端到端复核。把留出条件的实测范围、模拟值及误差与拟合点分列。多个结构都通过时保留候选范围。[gem5 内存控制器](https://raw.githubusercontent.com/gem5/gem5/stable/src/mem/MemCtrl.py) · [gem5 Ruby](https://www.gem5.org/documentation/general_docs/ruby/) · [gem5 Garnet](https://www.gem5.org/documentation/general_docs/ruby/garnet-2/) · [使用流量生成器校验 gem5 内存组件](https://arch.cs.ucdavis.edu/assets/papers/validating_gem5_memory.pdf)
