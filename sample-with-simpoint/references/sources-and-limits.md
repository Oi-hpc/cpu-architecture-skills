# 方法依据与边界

以下均为方法原作者、论文或官方工具文档。遇到版本变化时，以用户本地实现和对应版本说明为准。通用内存系统适配建议需要在实际后端验证。

1. [UCSD SimPoint 项目](https://cseweb.ucsd.edu/~calder/simpoint/)：基于代码阶段的代表区间选择。
2. [SimPoint 官方 FAQ](https://cseweb.ucsd.edu/~calder/simpoint/software-FAQ.htm)：BBV、simpoints/weights 格式、从 0 开始的区间编号、聚类和计数对齐。
3. [Efficient Sampling Startup for SimPoint](https://cseweb.ucsd.edu/~calder/papers/IEEE-MICRO-SSI.pdf)：分别建立架构状态与微架构状态；说明 checkpoint、warmup 的作用。
4. [gem5 SimPoint checkpoint 示例](https://github.com/gem5/gem5/blob/stable/configs/example/gem5_library/checkpoints/simpoints-se-checkpoint.py)：具体后端的快照准备。
5. [Memory Access Vectors: Improving Sampling Fidelity for CPU Performance Simulations](https://arxiv.org/abs/2506.02344)：BBV 对部分间接访存行为的代表性不足，可结合访存特征检查。
6. [LoopPoint](https://looppoint.github.io/)：多线程采样需要处理并行行为和边界；不能把本 skill 的单线程 helper 当成通用多线程方案。
7. [QEMU TCG BBV](https://www.qemu.org/docs/master/about/emulation.html#basic-block-vectors) 与 [Valgrind exp-bbv](https://valgrind.org/docs/manual/bbv-manual.html)：实际 BBV 生成接口及不同线程/块划分/计数限制。

## 必须分开报告的误差

- 模型本身相对于目标硬件的偏差。
- 选点代表性与遗漏阶段导致的偏差。
- 状态恢复、warmup、跨工具边界对齐导致的偏差。
- 输入/线程调度、OS 干扰及重复运行波动。

全量详细仿真可用于校验采样流程，但不自动验证模型与实机一致。单个阶段代表点一般不能给出该阶段内部的统计方差；不要凭 SimPoint 权重编造置信区间。

## 内存系统与端到端评估

对内存敏感负载，保留详细模型中的流水线、队列、仲裁与背压逻辑，并检查状态初始化、访存局部性和并发度。只缩短执行范围不会自动保留低频场景；为罕见事件补充专项样本。模块级开放环 trace 的收益不能直接视为 CPU 端到端性能收益，后者需保留 CPU—内存系统的反馈。
