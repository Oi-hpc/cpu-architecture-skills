# 分支与地址翻译的配对实验

先用下面的实验定位**行为发生变化的条件**，再选择进入模型的机制。单一拐点不能给出预测表位数、BTB 路数、TLB 物理项数或 RAS 的真实深度。已有的 [history.py](branch-history-layout.md) 测相关性可以隔多远，[btb.py](btb.md) 和 [ras.py](ras.md) 可用于加密和交叉检查。

## 准备和运行

要求原生 AArch64 或 x86-64 Linux、Python 3.10 及以上、C 编译器、GNU 风格汇编和 `nm`。按 `inventory`、SMT 和共享缓存掩码选择测试核 `CPU`、控制核 `CONTROL` 及内存节点 `NODE`。通过启动器把内存绑定到同一 NUMA 节点。进程只申请自己的匿名内存，脚本不修改系统 THP、性能计数器权限和频率配置。

```sh
python3 -B scripts/probe.py inventory --out host.json
numactl -C "$CONTROL,$CPU" -m "$NODE" nice -n 19 python3 -B scripts/strategy.py --cpu "$CPU" --controller-cpu "$CONTROL" --out run --trials 7 --require-pmu
python3 -B scripts/strategy_score.py run/indirect
```

- 选择一个未使用的输出目录。`--tests direction,indirect,tlb,fetch,ras` 默认全开。`--sites` 同时影响方向、间接和取指，指定自定义网格时建议一次只跑一组。`--work` 是最少有效工作量，按完整周期或完整链向上取整。默认先跑两次完整窗口再计数。每轮换种子，随机排列各配置，配对时核对种子、工作量与目标序列。
- `--controller-cpu` 把 Python 控制进程放在另一颗核。`--quiet-l3` 要求同 L3 的其他逻辑 CPU 在采样前后的 `/proc/schedstat` 中没有可见运行时间，控制进程要在域外。这个窗口还覆盖输入准备及预热。调度统计有更新粒度，不能排除所有中断。没有严格模式时仍排除可观测到的 SMT 同胞活动，其他核的时间保存在 `shared_ns`。缺少计数时记录 null，不能当成零。若重试耗尽，另选空闲核和新目录重跑。
- PMU 只算用户态，组内事件必须同时调度。默认允许输出缺失计数和纳秒，正式校准加 `--require-pmu`，并检查 `manifest.json` 的实际事件。Arm 从本机 sysfs 获取事件。其他平台的通用分支和 dTLB 事件可能有不同定义，不能替代逐级回填或页表遍历。PMU 窗口包含调用和计时边界，先用短长两种工作量核对固定开销。在有 `BR_RETIRED` 的平台可附加 `--max-branch-overhead 100`，这个阈值需依据本机计时外壳测定。该选项检查方向、间接和返回链的退休分支总数。
- 每组保留 `probe`、`kernel.S`、`strategy_table.h`、`manifest.json`、`samples.jsonl` 和 `score.json`。记录哈希、链接地址、预热、CPU、频率和失败原因。用 `objdump -d` 复查实际指令和布局。原始行仍保留换出、缺页、频率变化超过 2% 等重新采样的原因。回放只读数据，检查 ELF、代码、序列和配对。根目录的 `summary.json` 汇总五组结果。`unavailable` 非零时查看缺测配置。
- `medians` 为每单位工作量的中位数。`pairs` 先按轮做差再取中位数，`support` 是与中位差同号的轮数。方向和间接每次目标分支算一个单位，取指按站点、返回按调用、翻译按加载。**每个目标对应的全窗口退休误预测可以超过一次**，其中还包含提示和循环分支。禁止把它写成单个分支的错误概率。

## 1. 方向学习

要与 Chips and Cheese 的方向预测图比较时，另跑[原版计时和同地址配对实验](branchhist.md)。本节的短扫描使用不同循环、训练预算和对照序列。固定总工作量会让长序列重复次数更少，先控制预热圈数并检查最终分支地址，再解释退化位置。

```sh
python3 -B scripts/strategy.py --cpu "$CPU" --tests direction --out dir-a --trials 7 --require-pmu
python3 -B scripts/strategy.py --cpu "$CPU" --tests direction --out dir-b --trials 7 --require-pmu --branch-offset 16 --seed 101
```

同一静态站点数内使用同一个函数和分支 PC。`shuffle` 给每站点独立、严格平衡、循环播放的随机序列。`blocks` 将相同数量的 0 和 1 各放一段，`phase` 为所有站点同相隔轮翻转，`alternate` 让相邻站点反相隔轮翻转。`zero` 是全零基线，它与其余组的动态加法数不同。每站点在计数期间重复 `work / (sites × period)` 次，至少四次，另有预热。检查临界点对 `--warm`、`--work`、偏移和种子的敏感性。

默认以 `shuffle − blocks` 每目标多 0.10 次误预测、至少 80% 配对同号，且连续两个扫描点满足为退化判据。报告前一点与首个持续越线点。老数据缺 `blocks` 时标出 `pattern`，它使用反相交替参照，不能混入正式的阈值比较。对照 `sites × period` 是否相对稳定，同时排除指令供给受限、训练不足和循环分支自身误预测。

## 2. 间接跳转

```sh
python3 -B scripts/strategy.py --cpu "$CPU" --tests indirect --sites 1,4,16 --targets 2,4,8,16 --out hints --trials 7 --require-pmu
python3 -B scripts/strategy.py --cpu "$CPU" --tests indirect --cycle-only --sites 1,4,16 --targets 32,36,38,40,42,44,48,56,60,61,62,63,64,65 --out targets --trials 7 --require-pmu
```

`fixed`、`cycle`、`random` 都不执行提示分支，分别选固定、轮转和平衡打散的目标。轮转加密允许非二次幂，周期为两轮。比较 `cycle − fixed`，使用方向学习的持续越线判据。改变目标数量还改变代码占用和下一站点位置，检查 I-cache、不同布局和相邻奇偶点。

`linked` 让前面的条件分支编码目标的低位，最多四位。`unrelated` 用独立打散的同分布提示。两者共享间接跳转 PC、目标顺序和动态有效工作。`fixed_linked` 和 `fixed_unrelated` 保留各自提示流，把实际跳转都固定到目标零。先查 `hint_control` 的提示自身差异，再看 `hints` 的相关性收益，最后查 `net_linked` 相对无提示版本是否真的节省周期。无提示版本在提示位置填 NOP，使用另一份函数。超过 16 个目标时提示只能提供部分信息。自动摘要列出比无关提示每目标少至少 0.10 次误预测且至少 80% 同号的目标数，周期收益另查。不能仅从全窗口事件推断专用间接预测器采用了哪张历史表。

## 3. 翻译与页分组

```sh
python3 -B scripts/strategy.py --cpu "$CPU" --tests tlb --pages 112,128,129,144,256,512,528,2048,2064,2112,2304 --out pages --trials 7 --require-pmu
python3 -B scripts/strategy.py --cpu "$CPU" --tests tlb --pte-groups --pages 128,144,160,192,224,256 --out permissions --trials 7 --require-pmu
```

仅支持 4 KiB 基页和 64 B 数据缓存行。默认核对 2 MiB PMD 大小，缺少条件时用 `--base-only`。普通映射禁止 THP。大页组要求整个独立 VMA 的 `AnonHugePages` 等于其大小。拆分组从核实过的大页区域开始，对每个 2 MiB 块中的一页暂时收窄权限、恢复，再核实大页计数为零。计时后复查。申请失败会标记缺测，不能把普通页填成大页结果。

- 随机单环指针链，每 16 条加载一次回环，最终指针必须回到起点。`compact` 紧排同样数量的行，`dense` 每页一行，`stride4` 每四页一行。页内偏移按不同缓存行轮换。`column` 与 `groups` 在每 16 页中选四个分散页或连续页，每 16 个节点平衡低位页号，节点数为 16 的倍数时解释最稳妥。`huge` 与 `split` 提供对应映射对照。
- `--pte-groups` 独立运行。针对同一个拆分后的私有区域，交替设置可读和可读写的页面，每段为 1、2、4、8、16、32 页。`shift4_1` 等将边界提前 1、2、3 页，`shift8_2` 检查部分对齐。工作段只有读操作，权限调整在预热之前，恢复在计时之后。选页数为两倍段长的整数倍来匹配权限比例。核对同轮地址序列摘要和逻辑顺序。该实验不读物理页号，不能保证拆分后物理页从未迁移，也不能区分 OS 页表属性与硬件实现。
- 分开记录每加载的周期、L1D 回填、一级和二级翻译回填、DTLB 遍历。摘要用回填或遍历至少 0.10 次且连续两个点越线定位变化，另查初次偏离零的位置。二级命中的加载路径额外代价应选择数据缓存回填稳定、页表遍历很少的区间。用全系统仿真对照页表行为。

## 4. 取指和返回

```sh
python3 -B scripts/strategy.py --cpu "$CPU" --tests fetch --strides 8,16,32,64 --offsets 0,64 --work 65536 --out fetch --trials 7 --require-pmu
python3 -B scripts/strategy.py --cpu "$CPU" --tests ras --depths 1,16,17,18,19,20,21,22,23,24,32 --call-strides 16,64,128 --out ras --trials 7 --require-pmu
```

`jump`、`cond`、`mix` 分别是直接跳转、恒跳的条件分支和两者交替。`linear` 顺序执行相同字节数的 NOP，动态指令数不同，不能直接用它做减法。链接后检查实际跨度与页内偏移。固定站点数看间距，再固定字节数看分支密度。按布局记录每站点周期达到最小规模 1.5 倍、I-cache 回填达到 0.10 次的两个独立区间。两者都要连续两点满足。

`flat` 与 `nested` 匹配调用、返回和栈操作次数，栈深、栈地址、控制流和返回地址分布随布局变化。用 `(nested − flat) × depth` 得到整条调用链额外的退休误预测。至少 0.5 次、至少 80% 配对同号、连续两点满足才记为有效转折。出现单点异常要在前后加密并移动布局。若有返回专属事件，用它复核。

所有判据都是为比较重复曲线选定的操作定义。空区间表示证据或量程不足，不能填成零。每次改变判据都要保留原曲线，禁止把单次结果写死成另一个平台的规格。

方法参考 [Chester Lam 的生成器](https://github.com/clamchowder/Microbenchmarks/tree/83c4938c531c2e121729dee9271693a936cd810d/AsmGen/tests)和[地址翻译与延迟测量](https://github.com/clamchowder/Microbenchmarks/tree/83c4938c531c2e121729dee9271693a936cd810d/MemoryLatency)。以上探针按配对、生成、校验和留存要求独立实现。
