# 在新平台选择测量路径

## Linux 上的 x86 与 Arm

`inventory` 枚举 `sched_getaffinity` 允许的 CPU，读取 sysfs 的核/缓存共享范围和 NUMA 距离。报告的共享掩码可能包含当前作业不可用的 CPU。总容量需按实例去重。先看核型、插槽、NUMA、SMT 和当前负载，选同类核做重复。混合核机器上分别报告各核型，记录 SMT 兄弟占用。虚拟机单列 vCPU 拓扑、steal time 和虚拟化 PMU 可用性。

```sh
lscpu
cat /proc/self/status | grep -E '^(Cpus_allowed_list|Mems_allowed_list)'
perf list
```

若需要复现内存归属，记录 first-touch 和当前内存策略。可用已有的 `numactl --membind=N` 包住探针进程。CPU affinity 与内存归属是两项独立条件。平台 NUMA 距离是相对值。核心频率要在测试窗口内观测，记录频率策略、后台竞争和温度异常。

Linux 探针用 `perf_event_open` 只计量自身线程的用户态热循环。计数从启动计时前到结束计时后，含两次读钟的少量开销。把步数翻倍可检查其比重。分支组在系统支持时还读取通用 branches/branch-misses，事件实际含义应查目标 PMU。完整覆盖时才报告 `cycles` 和 `instructions`。计数为 `null` 时查看 `pmu_errno`、enabled/running 和实际事件支持。交接实验只计墙钟时间。需要额外事件时从本机列举的别名、事件源和相应型号手册选择，使用相同统计边界并检查运行比例。整个进程的 `perf stat` 含分配、构造和预热，不能直接填作热循环计数。[Linux perf_event_open](https://man7.org/linux/man-pages/man2/perf_event_open.2.html) · [Linux Arm64 PMU](https://docs.kernel.org/arch/arm64/perf.html)

## Windows

清单使用 `GetLogicalProcessorInformationEx` 获取 core、efficiency class、物理包、NUMA 和缓存共享关系。探针 CPU ID 编码为 `64 × processor group + 组内编号`，绑核使用 `SetThreadGroupAffinity`。多组机器可能拿不到完整的作业允许掩码，应在所属作业的有效 CPU 集中选核并核实实际绑定。用原生 64 位解释器和编译器调查 64 位系统，以免 WOW64 的亲和掩码视图不完整。清单和样本分别记录系统、进程及探针的 ISA。[Windows processor groups](https://learn.microsoft.com/en-us/windows/win32/procthread/processor-groups)

可用 MinGW GCC 或 GNU 模式的 Clang。设置 `--cxx` 为编译器路径即可。MSVC 开发命令行的 `cl` 支持随附的缓存与交接探针。时间字段使用稳态计时器，Windows QPC 的频率是计时时基。如果需要硬件周期，选用本机已具备的 ETW/PMC 或厂商性能工具，在同一测量区间计数并记录权限与事件定义。[Windows 高分辨率计时](https://learn.microsoft.com/en-us/windows/win32/sysinfo/acquiring-high-resolution-time-stamps)

## macOS 与其他环境

macOS 可通过 `hw.perflevel*`、`hw.cachelinesize`、`hw.pagesize` 等可用的 sysctl 建立清单，并检查 `sysctl.proc_translated` 和二进制架构。Mach affinity tag 表示调度提示，不能据此认定线程一直处在指定物理核。单线程先省略 `--cpu`，保留未固定位置的标记。需要区分 P/E 核时，用平台可用的调度轨迹或 Instruments 数据佐证。未验证两端实际位置时不标注核间拓扑类别。可用权限下优先报告 ns/操作。无法固定归属时不要混合据此推断两类核的参数。[Apple Thread Affinity API](https://developer.apple.com/library/archive/releasenotes/Performance/RN-AffinityAPI/)

其他 OS 或受限容器先记录能获得的系统、ISA 与计时能力。没有 Python 时，可利用平台原生工具按实验说明手工实施。没有可用原生编译器时，从同 ABI 工具链交叉构建并在目标 CPU 上执行。记录仿真、翻译执行或 guest 调度对结论适用范围的影响。随附驱动的已实跑组合为 Windows x86-64 与 Linux AArch64，其余组合应在目标机先做小样本检查。

## 指令与单位

- **x86。** 记录厂商、family/model/stepping、微码和核型。可用相应型号文档、CPUID 与 OS 缓存信息交叉核对。`RDTSC/RDTSCP` 读的是 TSC，恒定 TSC 不代表当前核心频率。遇到指令融合、零习语消除、寄存器移动消除、µop 缓存或向量频率变化时，保留另一种序列作对照。
- **Arm。** 记录实现者、part、variant、revision、指令状态和运行进程可用的扩展。Linux 若暴露 MIDR 可按所测逻辑 CPU 读取。SVE 基准要记录进程实际 VL。通用虚拟计时器 `CNTVCT_EL0` 的 tick 与核周期口径不同。Armv7 的 Thumb 和 AArch64 在代码尺寸、计数器及 ABI 上可能不同。
- 对 `window`、`branch`、`returns` 保留本次二进制，用 `objdump -d -C`、`llvm-objdump -d --demangle` 或 `otool -tvV` 检查真实指令、依赖和调用结构。无法建立 PMU 事件等价性时，用可重复的时间/工作量报告行为，并把尚缺的证据写入结论。
