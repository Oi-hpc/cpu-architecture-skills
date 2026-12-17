# 执行、排队与翻译的鉴别实验

下列入口适用于原生 Linux AArch64、4 KiB 基页、64 B 缓存行。需用户态 PMU、GCC、Python 3.10+ 和 numactl。仅谓词组合要求 SVE。先确认系统拓扑、在线状态、内存余量和空闲情况。设置 CPU 为被测核，PEER 为同核的另一个硬件线程，CTL 为同一 NUMA 节点上其他末级缓存域的控制核，NODE 为内存节点。进入 scripts 目录，使用新的输出目录名。连续重跑需另取目录，保留失败记录。

## 哪些运算能重叠

```sh
numactl --physcpubind="$CTL,$CPU,$PEER" --membind="$NODE" python3 review_probe.py \
    --cpu "$CPU" --peer "$PEER" --control "$CTL" --node "$NODE" \
    --panels ports,gradient --trials 5 --attempts 20 --out mixes
```

[混合发生器](../scripts/issue_mix.py)在固定长度循环内均匀分布两类指令。ports 的 x 是第二类占比的分子，分母为 12。对角端点给出纯指令吞吐。比例 p 下的简单独立上限是 min(A/(1−p), B/p, 前端上限)，A、B 取对应端点峰值。共用同一服务资源时可对照 1/((1−p)/A+p/B)。两种都偏离时，检查依赖距离、指令拆分、寄存器读口和分派瓶颈。不能根据一对混发就指认端口编号或调度队列个数。跳转到下一条指令仅约束该布局。

gradient 固定前台，给后台不同数量的独立加法或向量乘加链。按 name、peer、chains 联合取点。front 与 peer_rate 是各自线程每周期的有效操作数，均保留中位数和极值。比较同类和异类指令，再交换 CPU 和 PEER 复测。链数是实验输入，后台真正完成的工作可能随前台而变。若曲线非单调，先改变指令布局和起始相位，再判断固定划分、动态共享或限额机制。

若管理员已安排单独的 CPU 在线状态对照，可在每段稳定期运行[只读状态观察器](../scripts/sibling_state.py)。只使用本机自己生成、可信的 mixes 工作者。前后各一次 online，中间一次 offline。三次保持前台、控制核、内存节点、工作者哈希相同，保存完整在线列表。脚本不改变系统配置。兄弟线程空闲、操作系统下线和固件禁用 SMT 是三个实验条件。

```sh
numactl --physcpubind="$CTL,$CPU" --membind="$NODE" python3 sibling_state.py \
    --base mixes --state "$STATE" --out "$PHASE"
```

## 同样的等待指令为什么会测出两个窗口

```sh
numactl --physcpubind="$CTL,$CPU" --membind="$NODE" python3 queues.py \
    --cpu "$CPU" --control "$CTL" --node "$NODE" --no-mlp --trials 5 --out order \
    --variants fp_64_head,fp_64_even,fp_64_tail,fp_80_head,fp_80_even,fp_80_tail,fp_96_head,fp_96_even,fp_96_tail,fp_104_head,fp_104_even,fp_104_tail,fadd_wait
numactl --physcpubind="$CTL,$CPU" --membind="$NODE" python3 queues.py \
    --cpu "$CPU" --control "$CTL" --node "$NODE" --no-mlp --trials 5 --out writes \
    --variants nop,gpr,vec,flags,xc,xv,pred,xvp,xvpc,vxpc,xvpc_pad
```

[双链发生器](../scripts/queues_asm.py)的 fp_N_* 固定 N 次标量 FADD。gap 指其中依赖第一条慢加载的条数。head 放开头、tail 放末尾、even 均匀穿插，三组动态指令组成相同。保持总数低于独立写入窗口，加入全等待和短工作集对照，改变总数并加密拐点。若顺序能移动边界，可以排查前级排队或队头阻塞。两个边界之差还包含分派和排空速度，不能据此给 NSQ 定深度。

写入组合用 x、v、p、c 和 n 表示通用、向量、谓词、标志和 NOP。没有 SVE 时删掉 pred 和含 p 的组合。按 MIXES 的完整周期和余数换算每类目的写入次数。xvpc 与 vxpc 每 9 条写入数相同，xvpc_pad 在每 9 次写入间加 3 条 NOP。若只按写入次数对齐而按填充指令数无法对齐，支持目的资源受限。若不同混合比例的总写入边界也在移动，单一的全局回收上限不足以解释全部数据。目的资源还可能受单类空闲表限制。

使用 --gaps 指定包含零的加密网格，在每个预计边界后至少保留两点，再用另一颗物理核和另一组 --seed 验证。用 queues_score.py 重算冷热配对。检查最小有效轮数、相对零点增幅、扣除热链之后的增幅与局部台阶是否一致。缺点不填零。

## 地址翻译的页间距与代码页干扰

```sh
numactl --physcpubind="$CTL,$CPU" --membind="$NODE" python3 page_pairs.py \
    --cpu "$CPU" --control "$CTL" --node "$NODE" --out pages
```

[驱动](../scripts/page_pairs.py)和[工作者](../scripts/page_pairs.c)使用一个 256 MiB 数据区与 64 MiB 代码区。另起新目录，分别加 --zoom 复核临界区、加 --huge 验证 2 MiB 页。后者需内核允许透明大页，覆盖不足时停止。代码先写 RET，清指令缓存后切换为只读可执行。若系统策略限制动态代码则跳过。脚本不修改系统级大页设置。

- 每页取一行并轮换行内所在的页偏移。保持实际触碰页数，比较 2 的幂和相邻奇数页间距。若倍增间距使遍历拐点连续减半，奇数间距又恢复，可检验页号低位参与选组的假设。一级命中会掩盖下级冲突。改变虚拟基址、页内偏移和映射方式后再判断相联度。
- 仅在相同模式间比较周期。compact 和 spread 每次都有一次间接调用、返回和一次追链，前者反复调用一个地址，后者每页一个目标。对照数据侧遍历与指令侧回填是否同步改变。额外的 BTB、指令缓存和推测取指压力仍会影响解释。
- 核对 PMU 事件、整圈终点、smaps、线程抢占、同胞和末级缓存域活动。拒绝计数器复用窗口。将结果按完成迭代归一化，回填与遍历可能包含推测和重试，不能强行串成命中概率。若 PMU 无法同时开启全部事件，另行分组重测并核对周期基线。
