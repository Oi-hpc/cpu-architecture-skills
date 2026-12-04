# 数据格式与仿真器适配

## 候选清单

完整可解析示例见 `assets/frame.synthetic.json`。复制示例作为格式参考时，替换所有 synthetic 字段，不要把假路径作为 checkpoint。

| 字段 | 约束 |
|---|---|
| `schema` | `livesim-frame-v1` |
| `workload_fingerprint` | 稳定字符串；真实任务使用二进制、输入摘要、参数、关键环境、ROI与线程设置的组合摘要 |
| `isa`, `threads`, `checkpoint_schema` | 描述实际目标及 checkpoint 格式/版本 |
| `roi.start_inst`, `roi.end_inst` | 0-based 半开区间；记录 `roi.counter` 的真实计数语义 |
| `measurement_instructions` | 所有窗口测量的动态指令数，正整数 |
| `frame.scope` | `complete_roi_partition` 或 `checkpoint_pool` |
| `frame.construction` | 实际候选库生成方法、抽点间隔和边界等说明 |
| `frame.weight_basis` | 当前仅支持 `candidate_counts` |
| `frame.weight_source` | 冻结清单和分层来源，避免来源不明的权重 |
| `frame.coverage_of_roi` | 窗口指令总量 / ROI 指令总量；脚本会核算 |
| `state_contract` | 明确架构状态、微架构状态及配置兼容范围 |
| `strata` | 每层 `id` 和 `weight`；权重必须等于该层候选数占比 |
| `candidates` | 列出每个窗口的 `checkpoint_id,stratum,start_inst,checkpoint_start_inst,checkpoint_path` |

checkpoint 恢复位置可以早于 ROI 起点以支持预热，但测量窗口必须位于 ROI 内。脚本计算 `warmup_instructions=start_inst−checkpoint_start_inst`；它检查区间算术，不验证真实快照是否匹配位置，也不证明预热充分。

对多线程，简单的单一指令计数不一定代表稳定的工作进度。先验证后端的计数、同步和 checkpoint 一致性；没有对应支持时，不生成“已可用”的多线程抽样结论。

## Plan 与 runner

`plan` 含配置 ID、frame 摘要、随机种子、各层样本数、样本列表和顺序/批次。`plan_sha256` 检测文件修改，`frame_sha256` 防止不小心换库。保留完整文件用于复现。

技能中的 Python 工具不会启动模拟器，也不会创建 checkpoint。由 agent 根据已安装后端版本生成最小适配脚本，输入一个 plan sample 和目标配置，输出一条结果及该任务日志。使用 argv 列表执行命令，不用拼接任意 shell 字符串。每个任务使用独立输出目录。

适配器必须：

1. 验证 workload 指纹、checkpoint 格式、目标 ISA、系统状态以及配置兼容性。
2. 恢复 `checkpoint_path`，核对实际恢复的指令位置。
3. 运行预热至 `start_inst`。处理后端在指令边界、CPU 切换或 drain 时产生的额外执行；实际边界不匹配时报告错误。
4. 清零测量统计，准确执行 `measurement_instructions`，再提取目标 CPU 的 cycles 和指令数。
5. 写出下列 CSV 字段。不能把宿主耗时当 target cycles，也不能混入 warmup 周期。

```csv
checkpoint_id,stratum,config_id,workload_fingerprint,start_inst,instructions,cycles,warmup_excluded,status
```

`status` 取 `ok`、`failed` 或 `incompatible`。有效行中计数必须为整数、`instructions` 与窗口长度完全相同、`warmup_excluded` 为 `true` 或 `1`。失败行可留空计数，但仍保留 checkpoint、stratum、配置、负载指纹及预定起点。脚本拒绝未计划的 ID、重复行、错配置/负载和不一致的测量长度。

新实验建计划时加 `--bind-results`。在上表追加 `plan_sha256` 列，runner 在启动时从实际使用的计划读取内嵌的 `plan_sha256` 字段。该值覆盖候选库、具体选点和配置。对真实 checkpoint，在候选条目附加 `checkpoint_sha256`（多文件快照可使用文件清单的摘要），在恢复时核对内容；frame 摘要能识别清单变更，存储路径相同处的文件变更需要 runner 检查。成功行的 `start_inst` 来自实际测量边界。旧计划和示例 CSV 仍支持单配置 `report`。

retry 使用同一 ID；结果表只保留最终一次尝试，单独日志保留历次尝试。一次报告只含一组配置结果。不得因任务慢、失败或不兼容而换掉该样本；修复后端或明确报告未完成。

## 后端选择

优先复用用户现有 gem5、ESESC 或内部 CA runner。检查其版本、例子和 `--help` 后再生成命令。gem5 官方 checkpoint 示例可提供接口参考，但不保证自定义设备或所有微架构状态都已序列化。

只拿到 BBV 时，先执行 profiling/校准，或借用 SimPoint 方法建立分层；仍需要 backend 真正建立可恢复状态。只有访存 trace 时，明确切换为模块 trace replay 研究，保留 prefix、地址/数据及模块状态，并重新定义采样目标。不要称其为完整 CPU checkpoint 仿真。
