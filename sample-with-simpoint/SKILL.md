---
name: sample-with-simpoint
description: 对 CPU/SoC 仿真负载执行 SimPoint 代表区间采样。用于从可执行程序、运行命令或已有 BBV 中提取执行阶段、调用官方 SimPoint 聚类、生成采样区间与 checkpoint/warmup 计划、汇总加权 CPI/IPC 并校验覆盖率。支持 ARM/aarch64、gem5、QEMU BBV 及已有采样结果。
---

# SimPoint 负载采样

把负载转换为可复现的代表区间及其权重，并在有可用后端时继续完成采样仿真与汇总。先检查现有输入和工具，复用已授权的执行环境；只询问无法从环境推断、且会改变实验含义的缺失信息。

## 1. 固定实验对象

在输出目录填写 [workload.template.json](assets/workload.template.json)，至少记录：

- 可执行文件、参数数组、工作目录、输入文件及哈希；固定随机种子。
- ISA、OS、线程数、线程绑定、运行库及 profiling/simulator 版本。
- ROI 起止及其定义，指令计数起点、用户态/内核态范围、是否包含启动与初始化。
- 指标与预算。默认评估单线程、单核心 ROI 的平均 CPI/IPC；把尾延迟、罕见事件及多线程性能单独设计。

依据已有产物选择入口：已有 BBV 则从第 3 步开始；已有官方 simpoints/weights 则从第 4 步开始；已有测量结果则核实对应计划后从第 6 步开始。

不要把不同二进制、输入、线程数或 ROI 的产物混用。用户仅给出抽象负载名时，先列出能执行的采集方案，再索取确实缺少的运行命令或产物。

## 2. 选择并验证 profiling 后端

先检查本地可执行文件、版本、帮助、构建配置和已有脚本，再阅读 [backends.md](references/backends.md) 中对应适配方式。

- **gem5**：有匹配 ISA 的构建与现成 workload 配置时，优先使用同一工具链采 BBV 和定位采样窗口。
- **QEMU TCG BBV**：ARM/aarch64 可考虑 contrib/plugins/bbv.c；确认插件已构建、程序及动态链接器能够运行。QEMU BBV 不包含 gem5 checkpoint。
- **Valgrind exp-bbv**：仅在当前平台确实支持此工具时使用；先做短试跑。
- **已有 BBV**：保留原始文件，检查来源、区间长度、线程划分及计数契约。

先用短试跑核对功能输出、执行路径和计数边界，再运行完整 ROI profiling。区分 guest 指令与 host 指令、retired 与 speculative 指令、ISA 指令与 micro-op。跨工具定位时核实 PC 与出现次数、ROI marker 或后端等价计数，不能只比较两个数值。

若后端缺失，生成具体依赖清单及待执行命令，标记 backend_unavailable；继续处理已有产物。不得声称已采到真实 BBV、已保存 checkpoint 或已测得性能。

## 3. 检查 BBV，再调用官方 SimPoint

令 SKILL_DIR 指向本 skill 实际目录，OUT 指向本次实验输出目录。辅助脚本仅依赖 Python 3 标准库。

    python3 "$SKILL_DIR/scripts/simpoint_tools.py" inspect-bbv \
      --bbv "$OUT/profile.bb.gz" --interval 10000000 \
      --out "$OUT/bbv-inspection.json"

使用连续 T 行作为 0-based 区间序号。每一项采用 :basic_block_id:instruction_contribution；忽略并计数非 T 元数据行。检查非空区间、重复维度、负数及格式错误。区间质量不符时核实采集器计数和基本块边界，不直接认定向量和就是精确 retired 指令数。

对**完整等长区间**运行已安装的官方 SimPoint；先核对当前版本帮助，保存命令、随机种子配置和日志。以下为官方 3.x 常见参数，压缩输入才加 -inputVectorsGzipped：

    simpoint -loadFVFile "$OUT/profile.bb.gz" -inputVectorsGzipped \
      -maxK 30 -saveSimpoints "$OUT/simpoints.txt" \
      -saveSimpointWeights "$OUT/weights.txt"

把 10000000 指令和 maxK=30 作为可调整的试验起点，不把它们称为通用最优值。对很短的 ROI 直接详细仿真可能更合适。缺少官方工具时明确缺失，不以简化 k-means 冒充 SimPoint。

若 ROI 最后不足一个窗口，先将该尾部从用于等长聚类的 BBV 中分离，记录其真实指令长度；第 4 步选择单独测量或显式遗漏。不要把尾部混入等权窗口后再机械套用本脚本。

## 4. 生成采样计划

    python3 "$SKILL_DIR/scripts/simpoint_tools.py" plan \
      --bbv "$OUT/profile.bb.gz" \
      --simpoints "$OUT/simpoints.txt" --weights "$OUT/weights.txt" \
      --interval 10000000 --roi-instructions 1000000000 \
      --roi-start 0 --warmup 1000000 --coverage 1 --workload "$OUT/workload.json" \
      --out "$OUT/sampling-plan.json"

读取 [formats.md](references/formats.md) 了解字段与限制。脚本按 cluster label 对齐两种官方输出，而非按行号。计划使用绝对指令计数的半开区间 [start_inst,end_inst)，并保存输入哈希、原始权重和数值舍入修正。

- 默认保留所有阶段，coverage=1 不表示“采样结果无误差”。
- 显式降低 coverage 时按原权重保留主要阶段，报告遗漏比例；不得把保留权重重新解释为整个 ROI。
- 尾部非空时默认报错；可用 --tail-policy separate 增加一个真实尾部测量窗口，或用 omit 报告其遗漏指令占比。
- 权重以**指令占比**计。对 variable-length、per-thread 或时间窗口不能直接使用此固定窗口脚本。
- warmup=1000000 仅为初始试验值。记录有效 warmup；早期窗口可能受到可恢复历史长度的限制。
- 若最早只能从 ROI 的入口快照恢复，将该入口的绝对指令位置传给 `--earliest-restorable-inst`。检查首个样本的实际可用预热长度。

核对窗口序号与后端位置，再在实验记录中标为已验证。脚本的 alignment_status 始终要求后端核实；它不证明跨工具定位正确。

## 5. 建立 checkpoint、预热并执行

按计划在 warmup 起点保存/恢复程序状态，执行 warmup，清零统计，再执行准确长度的测量窗口。把 warmup 与测量计数分开；保存各窗口退出状态、PC/marker、测量指令数及原始统计文件。

确认 checkpoint 保存内容及配置兼容性。仅含寄存器/内存的快照不自动提供 cache、TLB、分支预测器和预取器历史。使用独立仿真进程和输出目录并行执行窗口；不把原程序拆成互不相关的线程。

对主要阶段及内存敏感阶段比较至少两档 warmup，检查 CPI、miss、带宽等是否稳定。若误差来源仍不明，延长窗口或预热并记录代价。不要用固定 warmup 长度保证所有工作负载准确。

**同一代码的访存状态可能随时间变化。** 在有连续详细执行对照的短输入上，比较同一阶段早、中、晚窗口的 CPI、缓存缺失和预取流量。再把恢复执行与连续执行的同一窗口配对。前一种差异衡量阶段内部的变化，后一种差异检验状态重建。如果两者足以改变设计排序，保留早期或稀有窗口单测，或调整分层后用新输入复核。

**多线程目标**：保留同步、线程进度及共享状态；不能独立聚类每个线程后拼接。转向经过验证的 LoopPoint/多线程后端，或明确当前只分析单线程子任务。

## 6. 汇总与核验

把测量转换为 [measurement.template.csv](assets/measurement.template.csv) 的字段。每行对应一个计划 sample_id 和同一 config_id；只把确实通过功能、定位、统计边界与状态检查的测量标为有效。

新实验使用 `--workload` 冻结清单。runner 在启动时记录计划文件 SHA-256，核对实际 ELF 和输入摘要，并在预热结束时读取实际 `start_inst`。历史 v1 数据仍可单独汇总，报告会标为 `legacy_unbound`。详情见[测量字段](references/formats.md#测量字段)。

    python3 "$SKILL_DIR/scripts/simpoint_tools.py" aggregate \
      --plan "$OUT/sampling-plan.json" --measurements "$OUT/measurements.csv" \
      --config-id baseline --out "$OUT/summary.json"

使用 warmup reset 之后的 measured committed instructions 和对应核心 cycles；不能将 simTicks 直接当 cycles。脚本拒绝缺行、重复、额外窗口、混合配置、非有限值、非正周期数、测量长度不符、未排除 warmup 或未验证定位/状态的结果。

计算 sum(weight * cycles/instructions)；整体 IPC 使用整体 CPI 的倒数。不要算术平均窗口 IPC，也不要直接加权 miss rate 或 bandwidth 等比率。跨频率配置比较运行时间时还需时钟频率与相同工作量，不能只比较 CPI。

完整覆盖时可提供同一实验契约的全量详细仿真 CPI 作为 --reference-cpi，并用 --max-relative-error 判定目标是否满足。部分覆盖只报告覆盖部分估计及其贡献，不输出完整 ROI CPI。没有对照时明确“代表性误差尚未验证”；SimPoint 权重本身不提供置信区间。

分别报告 profiling、聚类、checkpoint、warmup、详细仿真耗时以及端到端耗时；不要把“减少的指令比例”当作实际加速比。比较多种设计时使用同一组代表点，并检查设计变化后访存行为和 warmup 代表性。

同一 ELF、输入和动态路径比较两种硬件配置时，用 `compare` 对同一计划的结果按窗口配对。分别计算抽样相对同配置连续详细仿真的误差、连续详细仿真相对实机的误差，以及两种方法预测的 A/B 降幅差（百分点）。换了程序实现时给每份 ELF 各建计划，校验相同输入的输出，用周期/token、时间/请求等相同工作量口径比较。命令见[配对比较](references/formats.md#配对比较)。

## 输出契约

交付 workload.json、BBV 检查报告、官方聚类产物、采样计划、实际执行命令/日志、原始测量与汇总。简要说明覆盖率、详细模拟指令比例、预热策略、是否有全量对照及误差、未执行步骤及原因。

阅读 [sources-and-limits.md](references/sources-and-limits.md) 追溯方法依据。assets/example.* 仅为格式与计算示例，必须标为 synthetic；不能当成真实负载实验结果。
