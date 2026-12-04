---
name: sample-with-livesim
description: 对 CPU/SoC 负载执行 LiveSim 式 checkpoint 采样，建立候选窗口、冻结校准分层、生成可复现随机抽样计划，适配仿真器恢复与预热，汇总固定预算的 CPI/IPC 及统计不确定性。在用户要求 LiveSim、LiveSimpoint、checkpoint sampling、分层采样、快速微架构参数扫描或仿真负载缩减时使用。支持已有 checkpoint 清单和仿真结果，也可为内网环境生成本地执行流程。
---

# LiveSim 式负载采样

把负载转换为可复用的 checkpoint 候选库和固定预算的分层随机样本。使用真实仿真器执行窗口，用辅助脚本管理选择与统计。

把本技能称为 **LiveSim-inspired 工作流**：脚本没有实现论文的 ESESC、内存 fork checkpoint 或 LiveCache。仅有技能、BBV 或地址 trace，不代表已有可恢复 checkpoint。发现用户的“LiveSimpoint”实际指 SimPoint 聚类代表点时，使用 `sample-with-simpoint`；此处需要的是各层的候选总体，不能把每层唯一的代表点当成随机样本库。

## 1. 建立任务边界

先检查现有目录、命令、清单、日志和工具 `--help`，再询问阻塞执行的最少信息。记录：

- 负载命令、参数、输入、工作目录、相关环境变量、二进制和输入摘要；固定 workload fingerprint。
- 目标 ISA、操作系统、线程数、ROI、计数器语义、目标指标、预算和仿真器版本。
- checkpoint 格式、恢复支持、CPU/cache/内存配置兼容范围、预热方法。
- 区分目标机、运行仿真器的宿主机和 agent 所在机器；不得在错误 ISA 上尝试运行目标二进制。

参考 [任务模板](assets/workload-task.example.json)，把未知值标为 `null`，不要填成已验证事实。默认只使用现有权限和资源；资源预算不明时先做小规模可完成试运行。

内网场景生成本地运行命令和最小统计格式，让用户回传脱敏清单、日志和计数；无需传出内部仓库、二进制、输入或 checkpoint。没有后端时完成方案和适配接口，明确“未执行真实仿真”，不要制造结果。

## 2. 建立候选总体并冻结分层

阅读 [数据与后端契约](references/data-and-adapter.md)。按以下顺序处理：

1. 明确 ROI 和连续执行窗口。辅助脚本只接受**等动态指令长度、互不重叠**的窗口；使用 0-based 半开区间 `[start_inst, start_inst + length)`。
2. 选择完整 ROI 分区，或在较长 ROI 中系统布置候选 checkpoint。对后者记录间隔、起始位置、遗漏区间和构造原因；系统抽点也可能与程序周期混叠。
3. 先完成校准，再冻结分层。使用基准配置的性能特征或已验证的代码/访存特征；记录特征、聚类版本及边界。不得查看目标配置结果后重分层并沿用原统计解释。
4. 生成 `frame.json`，列出**每一个候选 checkpoint**。各层权重按候选数计算；脚本拒绝混入其他权重口径。
5. 把 workload、ROI、checkpoint 格式和分层一起冻结。修改这些内容后重新生成计划。

完整分区无遗漏时可估计所声明 ROI 的均值。稀疏候选库默认只估计**候选库均值**；其区间不自动覆盖未采样代码，更不能覆盖 ROI 之外的启动阶段。部分尾窗口应独立处理或明确缩小 ROI，不能伪装成完整等长窗口。

## 3. 固定预算后抽样

以技能目录作为当前目录，或把脚本和资产替换为实际绝对路径：

```bash
python3 scripts/livesim_tools.py plan \
  --frame frame.json --per-stratum 30 --seed 20261204 \
  --config-id '<目标配置摘要>' --bind-results --batch-size 8 --out plan.json
```

`--per-stratum` 在小层中自动取全体；也可用 `--allocation allocation.json` 给出各层固定样本数。脚本在每层内做有种子的无放回随机抽样，保留顺序、批次、frame 摘要及 plan 摘要。

依据独立校准或预算选择样本数，**在目标结果产生前确定总预算**。普通 95% 区间不能一边反复查看、一边以区间够窄作为停止规则。本工具不实现顺序有效置信序列；如需真正按误差停机，另行实现并验证合适的统计设计。

## 4. 执行 checkpoint、预热与测量

按 [后端契约](references/data-and-adapter.md) 接入现有 gem5、ESESC 或内部仿真器，先试跑一个窗口并核对计数。查实际版本的恢复接口，不直接复制过期命令。

对每个选中窗口执行：恢复可兼容状态 → 运行预热 → 核对起点 → 重置统计 → 完整测量指定指令数 → 导出一行结果。控制并行数量、内存占用、日志和超时；失败样本按原 ID 重试，不能用更快完成的样本替换。

- 区分架构状态与微架构状态；明确 cache、TLB、预测器、预取器和 DRAM 状态如何恢复或建立。
- 在少数代表窗口上比较更长预热，检查目标指标的稳定性。没有通过检查时，把结果标为存在初始化偏差。
- 先选覆盖启动、过渡和稳态的短输入，在同一配置比较每个选定窗口的连续执行与 checkpoint 恢复结果。改变预取、缓存或预测器后再做一遍；相同的快照和相同的预热长度在两个配置上可能留下不同的偏差。
- 对多线程、多核或设备交互，确认 checkpoint 包含一致的全系统状态及同步语义；不能独立抽取各线程片段后拼成整机样本。必要时转向专门的多线程方法。
- 比较不同配置时可复用同一候选库和选中 ID，但重新验证状态兼容性；微架构专属 checkpoint 未必可跨配置恢复。

## 5. 汇总固定样本并校验

```bash
python3 scripts/livesim_tools.py report \
  --frame frame.json --plan plan.json --results results.csv --out report.json
```

按 [统计说明](references/statistics.md) 解释输出：

- 保留每层总体数、样本数、权重、均值、样本方差和有限总体修正。
- 用指令权重合成 CPI，再取倒数得到 IPC；不可算术平均各样本 IPC。
- 任何缺失或失败样本都产生 `incomplete`，只报告进度，不给易受完成时间影响的总体估计。
- 完整固定预算可产生均值；少样本、观测零方差或其他条件不足时，区间明确不可用。
- 区间只描述给定候选总体的抽样误差。另行检查预热、仿真模型、候选覆盖、数据特征及多线程运行变化造成的偏差。

用短 ROI 的全窗口结果做对照，检查误差及配置优劣排序；预算只允许部分验证时，列出已验证的范围。对尾延迟、低频异常阶段与极端背压单独保留压力场景，勿从平均 CPI 区间推导它们准确。

同一程序和输入下比较两个硬件设计时，事先固定同一候选库、分层和抽中窗口，分别用 `--bind-results` 为 A、B 生成计划。使用 [compare 命令](references/statistics.md#同窗口硬件设计比较)报告周期降幅以及同一窗口 CPI 差的抽样区间。把抽样相对连续详细仿真的误差、连续仿真相对实机的误差、A/B 降幅差（百分点）分别记录。若修改软件改变了指令流，按相同业务输入与输出对齐工作量，分别建库，以周期/token 或时间/请求比较两版软件。

## 6. 交付与状态

交付任务记录、候选 frame、冻结 plan、实际后端命令、测量 CSV、report、配置/版本摘要和未完成事项。清楚区分“方案完成”“候选库完成”“已仿真”“已校验”，保留原始权重和失败记录。

提供可复用的下一次运行命令。说明当前哪些输出来自合成例子，哪些来自用户真实负载；不要把本工具的合成测试当成硬件精度验证。

## 小型可执行示例

以下只验证选择、字段对齐和统计，**不执行任何模拟器**。示例含两个层、八个假 checkpoint；取全体可与手算结果比对。

```bash
python3 scripts/livesim_tools.py plan \
  --frame assets/frame.synthetic.json --per-stratum 4 --seed 7 \
  --config-id synthetic-config-v1 --out /tmp/livesim-demo-plan.json
python3 scripts/livesim_tools.py report \
  --frame assets/frame.synthetic.json --plan /tmp/livesim-demo-plan.json \
  --results assets/results.synthetic.csv --out /tmp/livesim-demo-report.json
```

算法与资料出处见 [参考资料](references/sources.md)。
