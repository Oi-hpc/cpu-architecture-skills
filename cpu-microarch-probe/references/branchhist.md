# 条件分支的模式学习和代码布局

要对照 [Chips and Cheese 的评测](https://chipsandcheese.com/p/nvidias-olympus-core-pushing-server)，把原版计时程序与独立的硬件计数实验分开。公开的 [BranchHistoryTest](https://github.com/ChipsandCheese/Microbenchmarks/blob/8e6c6bf09de5415bbaf8fa941375e05e5718e249/AsmGen/tests/BranchHistoryTest.cs) 有 10 种静态分支数和 30 种单分支周期。原作者文章没有给出精确的构建标识或统一的退化阈值。说明实际复跑的版本。

## 先保留原版计时

在 Windows 的 PowerShell 7 下，检查上游源码后运行导出器。它会通过 Add-Type 编译指定提交的 C# 源码，只注册这一项测试，调用原类的 AArch64 汇编发生器、C 驱动与公共初始化，保留全网格。使用全新输出目录，随源码保留上游许可证。

```powershell
git clone https://github.com/ChipsandCheese/Microbenchmarks.git bench
git -C bench checkout --detach 8e6c6bf09de5415bbaf8fa941375e05e5718e249
pwsh -NoProfile -File scripts/export_branchhist.ps1 -Repo bench -Out pinned
```

将 pinned 和本技能的 scripts 放到 AArch64 Linux 主机。先用 inventory 选择空闲物理核、同一 NUMA 的内存和另一个末级缓存域中的控制核。在本地实验目录使用同一个锁文件串行执行有重叠核号的测试，直到进程退出。锁只能协调使用该锁的进程，仍需独立检查其他负载。保存原版标准输出、调度记录、编译命令、ELF 和反汇编。

```sh
gcc -O2 -no-pie -Wl,-z,noexecstack -o branchhist pinned/branchhist.c pinned/branchhist.s
objdump -d branchhist > stock.disasm
flock "core-$CPU.lock" numactl -C "$CPU,$CONTROL" -m "$NODE" nice -n 18 \
  python3 -B scripts/branchhist_stock.py --cpu "$CPU" --control "$CONTROL" --trials 3
python3 -B scripts/branchhist.py read stock0.log stock1.log stock2.log > timing.csv
```

检查原始日志旁的 JSONL 调度记录。连续两条记录之间的同胞运行时间增量和本进程排队时间增量除以墙钟间隔，可发现长期干扰。该窗口含数据构造，不能证明计时段绝无抢占。调度记录缺失、进程异常退出或干扰超出预设界限时保留记录，换空闲核或时段重测。

先核对逐点读数和末尾两张表，再在同一轮内用随机耗时减去全零耗时，按轮取中位数和范围。保留负差。上游对每条分支独立生成随机位，保持该序列反复播放，按时间播种。全零使 CBNZ 始终不跳。每种输入运行八千万次目标分支，实际重复圈数随分支数和序列长度变化。横轴使用原始档位，包括 24567，等距绘制时注明是分类轴。若显示拐点，声明阈值、相邻支持点和前一个采样位置，换一个阈值检查结果是否改变。

## 再把三个原因拆开

以下入口需要可访问的 Linux PMU、原生 AArch64、GNU 工具链和 Python 3.10+。在确认可用的事件中检查 BR_RETIRED 和 BR_MIS_PRED_RETIRED。没有这些事件时只使用原版计时或[跨架构方向实验](strategies.md)。不要填补计数。先从一小组开始，使用独立输出目录。

```sh
flock "core-$CPU.lock" numactl -C "$CPU,$CONTROL" -m "$NODE" nice -n 18 \
  python3 -B scripts/branchhist.py probe --asm pinned/branchhist.s --stock-elf ./branchhist \
  --cpu "$CPU" --control "$CONTROL" --out probe --sites 1,2,4,256,512 \
  --totals 4096,6144,8192,12288,16384,24576,32768,49152 --train 4,16,64,256,1024 --trials 5
python3 -B scripts/branchhist.py summarize probe > summary.json
```

1. **学习时间**。总长度等于静态分支数乘以每条序列长度。保持每轮输入指纹、分支 PC 和正式工作量一致，只改变开始计时前播放的整圈数。每点至少计量 262,144 次目标分支并向上取整圈。短序列在延长训练后恢复，说明早期退化包含学习时间。仍未恢复的部分要再做布局、种子和独立核对照。
2. **循环与对照组**。保留原版热循环的随机位和全零模式。另用严格平衡的打乱与分组输入，把相同跳转方向喂给原版和紧凑字节循环。后者使用相反条件的分支，故反转输入位。比较单位分支时间、退休误预测和指令数。两种循环的寻址、数据宽度和间距都会变化，差额是组合效应。
3. **代码位置**。使用 `--stock-elf` 将热循环链接到原进程的虚拟地址，逐条核对从入口到返回的 PC 和编码。省略时只保证使用同一导出的汇编，不能宣称同地址。比较页对齐、另一个页内偏移 16 B 的入口和 32 B 间距。间距变体在两个方向都执行额外 NOP，主要看误预测。移动整个循环也会移动回跳，先报告布局敏感性，避免由此推断具体哪个索引位起作用。

要单独交换分支地址与输入的对应关系，用新输出目录加 `--order-only --sites 2,4,256,512 --train 1024`。对每一对种子交换各数组的内容，保持分支代码、读取地址顺序和整体方向分布。检查分配前指纹相同、分配后指纹确实改变。这项实验也改变了全局结果顺序。

## 验收与报告

- 记录 manifest.json 中的实际 PC、种子、计数器和哈希。samples.jsonl 包括被剔除的窗口。复算检查工作量、目标分支和回跳总数、执行指令范围、返回值、输入指纹、硬件计数有效时间、缺页、迁移、抢占和调度噪声。summary.json 中每个值数组按试次排列。必须在同一试次内配对。
- 默认将包含预热在内的同胞调度时间限制在计量时长的 0.5% 内。长预热使该条件过严时，单个 SMT 同胞可在新批次使用 `--final-guard`。它在最后四圈之前读取调度状态，要求这四圈和计量窗内同胞无调度，整个过程的同胞占比不超过 0.5%。一次额外读取会打断训练，因此两种采样方式单独报告。共享末级缓存的其他线程也单独检查。
- 总误预测数含控制和调用路径。以目标分支执行次数为分母时明确标为“退休误预测 / 被测分支”。额外耗时、误预测密度、单次恢复代价、全局历史长度和物理预测表项数不能相互直接换算。
- 以原版耗时曲面展示完整覆盖，再配合固定分支数的训练曲线和固定训练圈数的地址对照。外部作者只报告近似范围时，引用其解释，保留本机独立标尺，避免计算容量倍数。
