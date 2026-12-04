# 一手资料与实现边界

以下资料支撑方法；运行时以本地工具版本和能力为准。不要复制论文宣称的加速比作为当前任务结果。

- **LiveSim: Going Live with Microarchitecture Simulation**, HPCA 2016：<https://masc.soe.ucsc.edu/docs/hpca16.pdf>。参考其预先 setup/calibration、checkpoint 分层、并行采样、LiveSample/LiveCI 和 LiveCache 思路。本技能提供计划/统计辅助，不复现原论文的完整仿真后端和提前停机算法。
- **Simulation Sampling with Livepoints**, ISPASS 2006：<https://users.ece.cmu.edu/~jhoe/distribution/2006/ispass06.pdf>。参考精简状态、checkpoint 启动和抽样组织；Livepoints 与 LiveSim 是不同工作。
- **Efficient Sampling Startup for SimPoint**：<https://cseweb.ucsd.edu/~calder/papers/IEEE-MICRO-SSI.pdf>。区分程序起始状态与微架构预热状态。
- **gem5 官方 SimPoint checkpoint 示例**：<https://github.com/gem5/gem5/blob/stable/configs/example/gem5_library/checkpoints/simpoints-se-checkpoint.py>。核对当前分支的创建/恢复接口；示例不等同于任何自定义模型均可保存完整状态。
- **LoopPoint**, HPCA 2022：<https://looppoint.github.io/>。多线程采样涉及并行工作量、同步及 checkpoint 边界，不能机械套用单线程指令窗口。
- **Memory Access Vectors: Improving Sampling Fidelity for CPU Performance Simulations**, 2025：<https://arxiv.org/abs/2506.02344>。代码特征未必充分代表访存行为；内存子系统研究应另检查相关特征。

本脚本采用等窗口有限总体的标准分层无放回均值与方差公式，输出固定预算的正态近似区间。它刻意不把 LiveSim 原文的启发式校准、实时停止和泛化能力完整照搬成统计承诺。详见 `statistics.md`。
