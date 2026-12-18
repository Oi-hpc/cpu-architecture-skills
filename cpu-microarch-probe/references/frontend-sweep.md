# 指令翻译、分支目标和方向历史的分离测量

[frontend_sweep.py](../scripts/frontend_sweep.py) 与 [frontend_sweep.c](../scripts/frontend_sweep.c) 适用于 Linux AArch64。先用 [通用策略测试](strategies.md) 选定待解释的异常。x86-64 可从 [跳转容量](btb.md) 和 [分支历史](branch-history-layout.md) 开始，不能照搬这里的机器码或事件编号。

## 运行与复核

使用空闲的物理核。控制进程放在同一 NUMA 节点、另一共享缓存域。准备 Python 3.11+、GCC、objdump、taskset、numactl。需要 4 KiB 基页、64 B 行、用户态 perf 计数和允许先写后执行的匿名映射。大页对照还要求 2 MiB THP。条件不满足时记录缺项，不改全机配置。最大的大页测试需要约 514 MiB 连续虚拟空间与对应的物理内存。

在 skill 目录设置环境变量 `NODE`、`CPU`、`CONTROL` 和新的实验路径 `OUT`。以下各条可单独执行，每个结果目录只写一次。

```bash
probe_frontend() {
    name=$1
    shift
    numactl --physcpubind="$CPU,$CONTROL" --membind="$NODE" \
      python3 -B scripts/frontend_sweep.py --cpu "$CPU" --control "$CONTROL" \
      --node "$NODE" --trials 5 --out "$OUT/$name" "$@"
}
probe_frontend base --panel itlb
probe_frontend huge --panel itlb --huge
probe_frontend jumps --panel btb
probe_frontend branches --panel history
python3 -B scripts/frontend_sweep.py --replay "$OUT/branches"
```

按所见转折区间选 `--axis` 的整数点。下表中的面板名可直接用作 `--panel` 的值。用 `--seed` 换输入、重排顺序，再换物理核复查关键点。读图前先核实 plan.json 的任务、PMU、二进制和源码摘要，maps 的 NUMA 归属，base 的代码基址和 call_pc 的实际调用循环地址。asm 记录静态程序；动态指令由 C 中的编码函数与任务元组重建。

| 目标 | 首测 | 加密与对照 |
|---|---|---|
| L1 ITLB 容量 | `itlb` 及同偏移 `itlb --huge` | `pages` 改变页间距，`sets --axis ...` 改变目标页数 |
| 大页的独立覆盖 | `large --huge` 每个大页一个目标 | `thp --huge --axis ...` 对拐点逐页扫描 |
| ITLB 有效相联度 | `conflict --stride-pages S --axis ...` | 改 `--loop-pages` 移动调用循环，记录实际页号余数 |
| 快速目标覆盖与更大循环 | `btb` | `targets --huge --axis ...` 选跳转数，`packing --huge --axis ...` 保持每 48 B 内四个跳转，跳转数须是 4 的倍数 |
| 目标冲突 | `layout --huge` | `aliases --huge` 把回跳放进最后一个目标，比较对齐与轮换偏移 |
| 方向历史的有效距离 | `history` | `gaps --axis ...` 逐条扫填充数量，`alignment --axis ...` 复核全部行内布局 |
| 多分支关联 | `direction` | `context` 比较两个随机源、单源和等长 NOP 占位 |

## 怎样判读

### ITLB

固定访问 512 条不同代码行，将它们分散在不同数量的页上。jump512 用直接跳转，不读地址表。calls512 从紧凑的地址表取出函数指针并执行一次 RET。另用 calls 每页一个目标检查访问密度。访问顺序按轮次随机化，大小页测试用同一种子。核查 smaps 的 AnonHugePages 是否覆盖完整代码映射或为零。基页转大页对照保持虚拟偏移不变。另测大量不同大页，避免把单一大页内的零回填解释为大页表项数。

同时观察每目标的 L1I_TLB_REFILL、ITLB_WALK 和 L1I_CACHE_REFILL。直接跳转和调用都在同一页数附近增加回填，且同偏移的大页对照没有对应台阶，才支持一级翻译压力。容量与页表遍历分开报告。曲线斜率会随每页目标数改变。

若相邻页间距为 s 页，简单低位索引模型能访问的组数为 S / gcd(S, s)。比较二次幂与相邻奇数，筛出候选周期 S。将目标间隔固定为 S 页，逐个移动起点。若每组能容纳 W 个翻译，调用循环恰好占用同组时，W 个目标就可能出现回填。把调用循环移到另一页，检查最早冲突的位置是否跟随它。还要比较 W−1 和 W+1，并覆盖全部余数。只有这些预测均成立才报告估计组数与路数。若异常点不跟随，保留有效容量，进一步查页大小混用、代码布局和索引函数。

```bash
# S 是候选页周期，W 是候选路数。测试前设置两个变量。
for shift in 0 1 3; do
    probe_frontend "sets-$shift" --panel conflict --stride-pages "$S" \
      --loop-pages "$shift" --axis "$((W-1))" "$W" "$((W+1))"
done
```

### BTB

观察每个目标的周期、代码跨度、L1I 回填、翻译和误预测。ordered 和 shuffled 分别顺序、乱序访问同一组静态分支。linear 连续执行相同跨度的 NOP，分母是等宽代码块数，换算到单条 NOP 时再除以每块指令数。回跳开销计入周期。若最初的退化更接近固定代码跨度，先报快速覆盖字节数。若大循环的转折只见于部分间距，注明间距与顺序。固定跨度和站点数时，可在每个 48 B 块中改变四个站点的位置，检查对低地址位的敏感性。

稀疏等距站点也容易触发 L1I 组冲突。只在 L1I 和 ITLB 回填都很少的区间，比较相同排列下的固定与轮换行偏移。两个结果只能约束快速命中的有效目标数量。直接跳转变慢时，退休误预测事件未必同步增长。物理层级、表项数和索引仍需其他证据。

### Direction Predictor

分支 A 从平衡的随机位取方向。目标分支 C 或者复制 A，或者使用独立位。两者之间固定 512 个双指令槽，用 NOP 填满空位。分别插入 B +8、始终跳的 CBZ、始终不跳的 CBNZ 或跳到下一指令的 B +4。四种情况下 A 和 C 的 PC 保持不变。跳过 NOP 会改变执行指令数，只在同一填充条件内比较。另用两条源分支 A、B，令 C 复制其中一个或取 XOR。用两个 NOP 替换 B 可以把额外分支和目标 PC 的变化分开。

按同一输入种子、间距和相同布局配对。paired.json 中的 avoided_per_input 为独立输入组减相关输入组的退休误预测次数，再除以输入数。先做同轮相减，再取中位数和最小、最大值。记录全部布局的曲线和超过预先选定阈值的比例，检查中途消失、又恢复的相关性。受益程度受历史、布局冲突、训练和多分支干扰影响。该量覆盖整个循环，无法单独给出方向预测器算法、表容量或物理历史位数。

## 原始数据

raw.jsonl 保留重试与无效样本。计数窗口在两遍预热后打开。事件组包含 cycles、INST_RETIRED、BR_MIS_PRED_RETIRED、L1I_CACHE_REFILL、L1I_TLB_REFILL 和 ITLB_WALK。除 cycles 外由本机 PMU 事件目录解析。无权限、缺少事件、不能同时调度或页覆盖不足时停止。检查 CPU、退休指令残差、缺页、上下文切换、相邻线程和共享缓存域调度时间以及可用的频率快照。调度统计无法排除所有短时干扰。

score.json 按每次目标访问或每个方向输入归一化，顺序为中位数、最小值、最大值。每轮都会使用同一种子生成各对照的输入，试验间顺序随机。不要把重复这个序列的最大可学周期当作历史长度。打包时只发布方法、程序和合成单元测试，原始样本、二进制和机器信息留在实验归档。
