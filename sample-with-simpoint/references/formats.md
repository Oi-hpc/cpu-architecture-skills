# 文件格式与计算契约

## 输入与输出

| 文件 | 约定 |
|---|---|
| BBV | UTF-8，可 gzip；T:ID:COUNT :ID:COUNT；COUNT 为正整数指令贡献。非 T 行作为元数据忽略并计数。 |
| simpoints.txt | 每行 interval_index cluster_label；均为非负整数，index 从 0 开始。 |
| weights.txt | 每行 weight cluster_label；必须提供完整阶段集合，正权重和在 1±1e-6 内。 |
| sampling-plan.json | 新运行用 `plan --workload workload.json` 生成 v2，固定单线程指令窗口。省略清单生成兼容旧 CSV 的 v1。 |
| measurements.csv | 原有的样本、配置、计数及验证字段。v2 另含 `plan_sha256,workload_sha256,start_inst`。 |
| summary.json | simpoint-summary-v1；完整 ROI 与覆盖部分分开输出。 |

按 label 对齐 points/weights，允许行序不同，拒绝重复 label、重复代表点、负/零/NaN 权重。权重和仅允许小于 1e-6 的文本舍入误差；输出 input_cluster_weight_sum 和 weight_roundoff_scale 记录显式舍入修正。该修正不用于弥补遗漏阶段。

## 窗口

令 ROI 起点为 R，窗口长度为 I，代表点编号为 k。测量区间为 [R+kI,R+(k+1)I)，预热起点为 max(E,R+kI−W)。E 是同一计数系下最早可恢复的位置，默认 0。若只有 ROI 入口快照，使用 `--earliest-restorable-inst R`。测量起点早于 E 的样本会报错。

计划包含 warmup_shortfall。warmup 可以早于 ROI；它仅为建立状态，不纳入 ROI 指标。实际后端必须按自己的事件接口处理 off-by-one，并用 marker 或计数验证。

BBV 的向量和与 I 不同仅作为警告，可能来自块级边界、计数定义或尾部。核实原因后才能执行；不要用向量和直接替换真实执行边界。对于显著不等长的实际窗口，应改用支持该契约的流程，本脚本不处理 variable-length weighting。

## 部分覆盖和尾部

--coverage 选择完整窗口聚类人口中的累计权重，默认 1。选择按权重降序进行，达到阈值时实际覆盖可能高于阈值。原始 cluster 权重不丢失。

ROI 长度为 qI+r 时，BBV 与官方聚类必须只覆盖 q 个完整区间。本脚本核对 T 行数为 q；但仍需用运行元数据确认它确实来自同一个 ROI。

- 默认 tail-policy=error：r>0 时拒绝，避免静默丢尾。
- separate：完整窗口簇权重乘 qI/(qI+r)，再增加 tail 窗口，权重 r/(qI+r)，尾部必须真实测量。
- omit：同样缩放前缀权重，明确报告尾部遗漏。不能把剩余结果当整个 ROI。
- ROI 不足一个完整窗口时直接详细仿真。

## 测量字段

填写工作负载清单中的 `command.argv`、`binary_sha256` 和 `input_files`。每个外部输入写成 `{"path":"corpus.txt","sha256":"<64位十六进制>"}`。程序自行生成数据时可用空列表，生成器的参数和种子记入清单。清单的线程数须为 1，ROI 的起点、指令数和计数口径须与运行一致。将这份文件原样随计划分发。

启动 runner 时记录计划文件字节的 SHA-256，核对实际 ELF、输入及参数后记录对应冻结清单文件字节的 SHA-256。测量边界记录后端实际观察的绝对退休指令位置。三个值分别写入 `plan_sha256,workload_sha256,start_inst`。从计划回填一个未观察的起点会掩盖定位偏差。更换机器时可原样复制计划；重新生成的计划须重新核对来源。旧版合成 CSV 仍用于回归原接口。

所有验证字段只能在检查真实运行后写 true。模板中默认 false，避免未验证结果被当作有效数据：

- valid：运行成功且功能输出正确。
- warmup_excluded：计数只属于测量窗口。
- alignment_verified：PC/marker/指令口径与计划匹配。
- state_verified：checkpoint 恢复、配置兼容及所选预热策略已核对。

states verified 不意味着与实机绝对一致。保留对应日志证据，不能仅为通过脚本修改标记。

严格使用计划中的 instructions 长度；不能将完整任务的累计计数填入。后端若一次指令事件跨越窗口边界，应修正采集方法而非任意修改计划长度。

## 汇总

CPI_i=cycles_i/instructions_i；完整覆盖时 CPI=sum(w_i*CPI_i)，IPC=1/CPI。脚本只做单线程单核心 CPI/IPC，时钟变化与多核吞吐需要额外口径。

部分覆盖 f=sum(w_i)<1 时：
- weighted_cpi_contribution=sum(w_i*CPI_i) 只是已代表部分对整体的贡献。
- represented_regions_cpi_estimate=contribution/f 是所覆盖部分的条件均值。
- full_roi_cpi_estimate、full_roi_ipc_estimate 与 full_roi_cycles_estimate 为 null。

不要把多个比率直接混用。例如 miss rate 应从估计 misses 与 accesses 的分子分母计算；bandwidth 应使用估计数据量与时间。需要新增指标时先明确抽样权重对应的总体与分母。

--reference-cpi 要求同一负载、ROI、模型配置及计数契约的全量对照。默认 --max-relative-error=0.05 是工程目标起点，不是理论保证。输入错误退出 1；对照误差超目标时仍写报告但退出 2；正常处理退出 0。不存在置信区间或未运行窗口的自动性能补齐。

## 配对比较

    python3 "$SKILL_DIR/scripts/simpoint_tools.py" compare \
      --plan "$OUT/sampling-plan.json" --baseline "$OUT/A.csv" --baseline-id A \
      --candidate "$OUT/B.csv" --candidate-id B --out "$OUT/paired.json"

两个配置使用同一 v2 计划、完整样本集合及同一计数口径，使用不同的配置摘要。周期降幅为 `100 × (1 − 加权CPI_B / 加权CPI_A)`，正值表示候选配置节省周期。不同频率下转换为目标时间后另算时间降幅。部分覆盖只输出已覆盖阶段的降幅。SimPoint 的代表点是聚类选择的，报告不为这个结果附加随机抽样区间。

若已有两种配置在同一 ROI 连续详细执行的 CPI，同时传 `--reference-baseline-cpi` 和 `--reference-candidate-cpi`。报告列出各配置的带符号抽样误差及预测降幅比连续对照高出多少个百分点。缺少全量对照时验证状态为 `no_full_roi_reference`；覆盖率是所代表的指令比例，精度需另行核验。

## 合成示例

assets/example.bb 含 10 个长度 100 的向量；example.simpoints 与 example.weights 模拟官方工具输出，不能用作真实 workload 测量。example.measurements.csv 中值也均为 synthetic。用它们可验证 helper 接口，不验证真实采样误差。

    python3 "$SKILL_DIR/scripts/simpoint_tools.py" plan \
      --bbv "$SKILL_DIR/assets/example.bb" \
      --simpoints "$SKILL_DIR/assets/example.simpoints" \
      --weights "$SKILL_DIR/assets/example.weights" \
      --interval 100 --roi-instructions 1000 --warmup 50 \
      --out "$OUT/example-plan.json"
    python3 "$SKILL_DIR/scripts/simpoint_tools.py" aggregate \
      --plan "$OUT/example-plan.json" \
      --measurements "$SKILL_DIR/assets/example.measurements.csv" \
      --config-id synthetic-example --out "$OUT/example-summary.json"
