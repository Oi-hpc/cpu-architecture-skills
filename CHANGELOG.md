## v1.0.0

首次独立发布三个 CPU 测量与仿真采样 Skill，沿用原有目录名和脚本入口。

- `cpu-microarch-probe` 提供微架构对照实验、队列压力测量和单平台报告生成。已有画像可离线重建图表和数据来源清单。
- `sample-with-simpoint` 提供程序阶段抽样计划与加权 CPI 汇总。
- `sample-with-livesim` 提供分层检查点抽样和配对性能比较。

在仓库根目录执行 `python -B check.py` 可验证三个 Skill。用作 Git 子模块时将本仓库挂载到 `.agents/skills`，并固定到本次发布的提交。实机访问配置、平台测量记录、外部基准与仿真器由使用方另行提供。
