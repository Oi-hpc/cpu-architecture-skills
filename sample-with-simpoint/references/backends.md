# Profiling 与模拟器适配

## 先做环境检查

读取当前项目已有配置和 AGENTS.md，定位运行命令与输入。检查工具 --version/--help、构建选项、ISA 和插件实际路径。先用小输入验证功能；大规模运行遵守用户已有预算。不要把本文件中的版本相关模板直接当作当前环境已验证命令。

在 workload.json 保存：工具版本/提交、binary/input SHA256、argv 数组、cwd、影响运行的环境变量、线程数、ROI/marker 定义、指令计数口径、采集完整性和随机种子。避免用未经引用的 shell 字符串拼接参数。

## QEMU TCG / ARM

官方文档列出 contrib/plugins/bbv.c，插件参数 interval 为指令区间，outfile 输出前缀，按 vCPU 附加 .N.bb：

    qemu-aarch64 -plugin /actual/path/libbbv.so,interval=10000000,outfile=profile ./actual-program

上述仅为模板；先确认插件与 QEMU 版本兼容、架构动态链接器及依赖可用。用户态执行不包含完整客体内核；全系统场景应检查当前版本的具体插件行为。

QEMU 的翻译块、指令计数和 gem5 的 retired 口径不能默认相等。保存可验证的 ROI、PC/出现次数或映射信息；在目标模拟器中验证采样点与指令长度。若出现多个 .N.bb，确认它们属于多线程还是多 vCPU；不能直接拼接作为全系统 BBV。

QEMU 的 BBV 输出不是内存快照，更不是跨模拟器通用 checkpoint。恢复仍须目标仿真器的功能执行、可验证的状态转换或其自身 checkpoint 机制。

来源：[QEMU TCG BBV 文档](https://www.qemu.org/docs/master/about/emulation.html#basic-block-vectors)。

## gem5

优先读取安装版本的 stdlib API、仓库示例和项目已能工作的配置：
- configs/example/gem5_library/checkpoints/simpoints-se-checkpoint.py
- configs/example/gem5_library/checkpoints/simpoints-se-restore.py
- gem5.utils.simpoint.SimPoint

这些示例展示由 SimPoint 与 warmup 长度决定 checkpoint 位置，以及恢复后更换部分组件。实际可替换性取决于当前配置与 checkpoint 内容，不保证任意 ISA、OS 或 cache 状态都可转换。

不要盲目复用旧文档中 configs/example/fs.py 的命令；先确认当前版本。采 BBV 与详细模拟采用不同 CPU 模型时，验证指令计数及采样位置。采用 O3 模型时优先提取对应核心的 committed instructions 和 cycles。区分 simulation ticks 与核心周期，读取 reset 后的测量统计区段。

来源：[官方 checkpoint 示例](https://github.com/gem5/gem5/blob/stable/configs/example/gem5_library/checkpoints/simpoints-se-checkpoint.py)、[SimPoint API](https://www.gem5.org/documentation/general_docs/stdlib_api/gem5.utils.simpoint.html)。

在 gem5 v26.0.0.0 的文件接口中，SimPoint 加载器依次各读一行，从两行各取第一列，随后按代表点排序。若聚类输出的两份文件行序不同，直接传入会静默配错权重。让 runner 消费本技能已按 cluster label 合并的 `plan.samples`。若后端必须读原格式文件，从同一个已配对的列表依次写出两份文件，并回读比对每个窗口的权重。该接口以 `interval_index × interval` 定位，非零 ROI 起点、截短预热及独立尾窗按计划的绝对边界安排。v26 的 BBV probe 在基本块结束时才输出越过阈值的向量，超出的指令数结转到下一窗。取 ROI 尾部的实际计数做核对。[版本固定的加载器](https://github.com/gem5/gem5/blob/v26.0.0.0/src/python/gem5/utils/simpoint.py) · [版本固定的 BBV probe](https://github.com/gem5/gem5/blob/v26.0.0.0/src/cpu/simple/probes/simpoint.cc)

## Valgrind exp-bbv

支持的安装可参考：

    valgrind --tool=exp-bbv --interval-size=10000000 --bb-out-file=profile.bb ./actual-program

确认当前架构和二进制指令集被支持，特别是 ISA 扩展。官方说明 BBV 文件非 T 行可包含元数据，T 行值是基本块执行次数乘块内指令数。不同工具可能产生不同块划分；x86 REP 等计数也须核实。

Valgrind 可为多个线程生成独立 BBV，但这不提供跨线程的一致采样执行方法。多线程应转向相应后端，而非自动独立抽点拼接。

来源：[Valgrind BBV manual](https://valgrind.org/docs/manual/bbv-manual.html)。

## 输入只有访存 trace

若 trace 无 PC/BBV 或重建程序状态的能力，不能宣称运行了经典 SimPoint。可设计访存特征的代表窗口，并显式命名为 memory-trace sampling；记录 trace 时间戳、请求依赖、闭环背压是否可反馈以及初始状态。需要正式 SimPoint 时补采 BBV。纯开放环 trace 的收益不能直接当成 CPU 端到端性能收益。
