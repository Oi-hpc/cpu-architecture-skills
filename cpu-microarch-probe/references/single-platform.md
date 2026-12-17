# 单平台 CPU 深度评测

在同一台机器上先建立可复测的单线程基线，再给同胞施加已知工作量。需要沿用 [Chips and Cheese 的 Olympus 评测](https://chipsandcheese.com/p/nvidias-olympus-core-pushing-server)时，依次组织总图、方向与目标预测、指令供给、重命名、后端、访存、缓存、应用和 SMT 得失。原文中的厂商披露和跨机型数据只作方法参考。先列覆盖与缺测，避免用其他工作负载补齐指定套件的分数。

## 标题、图注和正文

读者应当在没有项目背景、没有看过工作进度的情况下，读懂每一页。参考 Chips and Cheese 用硬件部件给章节命名，例如“分支预测”“取指”“重命名与分派”“后端执行引擎”“加载与存储”“缓存与内存”“同时多线程”。图题写清测量量和改变的条件，例如“跳转吞吐与代码大小”。长标题会挤压图例，导出前检查实际排版。

- 正文从具体的性能现象写起。交代运行了什么、改变了什么、哪些量保持不变，再用实测值解释可能的硬件原因。每页独立说明基准和单位。只在证据支持时给出硬件规模的估计。
- 第一次出现缩写时说明含义。把“同胞小循环”写成“同一物理核上的第二个线程执行整数加法循环”。区分每个线程和整个物理核、每次被测分支和每次误预测、每周期指令数和每周期运算数。图表与正文统一使用“周期”。脚本变量名、实验代号和日志留在复测说明里。
- 比较两篇报告时，分清新做的实验、同批数据的另一种分析、仅在其他项目中测过的内容。文中没有展示的对照只能说“该文未单列”，不要据此推断作者没有测过。重画横轴或改用另一个分母时标明复用了哪些结果。

## 已有数据优先离线重放

在含 `scripts` 的目录运行。报告使用 Python 3.10+ 标准库，生成自包含 HTML、独立 SVG、带单位的 points.csv 和含 SHA-256 的 data.json。输出使用新目录。不要从不可信来源加载脚本或运行二进制。

```sh
python3 -B scripts/uarch_report.py --profile core-profile --out figures
python3 -B scripts/uarch_report.py --input figures/data.json --out replay
python3 -B scripts/review_result.py paired-run --out panel-report
```

- 第一个命令读取 profile 和同目录探针文件。保留完整实验目录，尤其是 prf、strategy、queues 和 review 子目录。没有平台专用解释的探针保留在 data.json 的 probes 中。未观测项留空。不要把已有报告的硬件数值作为下一台机器的默认值。
- 第二个命令只重绘图，不重新判定原始样本。更改报告文字时先复核相应点、分母和单位。第三个命令对 review_probe 的目录或只含单批计划、原始记录、得分的 tgz 重判并校验结果。工作站上可用绝对路径指向脚本。
- 可选 `--pdf`、`--png` 使用 Node.js 的 playwright 和 Chromium 打印本地 HTML，不联网加载资源。已安装浏览器可通过环境变量 `CHROMIUM_PATH` 指定可执行文件。中文排版需微软雅黑或 Noto Sans CJK SC。打印检查标签边缘和页面溢出；另需看 PDF 实际渲染，特别检查图例、图注、中文以及颜色相同的曲线。
- 图上估算整数用 `~`，写作 `~N 项`。同时报告原始区间和换算方法。物理寄存器总数要说明假定的常驻映射、每条写消耗和回收条件。容量公式和 OS 报告冲突时两者并列，禁止把图框个数解释成物理端口数。

## 单核架构图

总图沿取指、重命名、重排序、寄存器、调度和执行展开，访存部分连到缓存和地址翻译。每个模块只给出名称、容量、位宽、相联度或单元数。用 `links` 连到对应证据页。拐点区间、指令名、测试布局、发射数、吞吐、带宽和延迟都放在证据页。无法判定容量时只保留功能名。

- `labels` 使用 `[值, 来源]`。系统枚举用 `os`，规格用 `spec`，容量判断用 `estimate`，自动加 `~`。待验证的外推再加 `？`。默认对单一候选窗口取区间中点并就近取整。寄存器需通过写入稀释对照，标为“项可分配”。若要报告总量，另写常驻映射、分配与回收假设，说明取整依据。系统容量与几何值冲突时，总图给几何候选，证据页列两者。
- `isa` 为 `aarch64` 或 `arm64` 且有 SVE 信息时，寄存器和执行通路各画一个框，框内按 NEON / SVE 排列。两侧文字分别使用各自的 `links` 跳到证据页。V 对应 Z 的低 128 位。两侧数值不能相加，合框也不能证明物理寄存器或执行单元完全共享。
- 寄存器框用 `labels.vec` 和 `labels.sve_rf` 分别表示 V 和 Z 容量。`labels.pred` 对应的 P 寄存器独立显示。有单独的 `labels.fp` 时，标量浮点寄存器也独立显示。自动画像从 `prf/manifest.json` 的 `sve_vl_bytes` 读取进程的向量长度。未知时省略 SVE 位宽。若执行测试选用了不同的向量长度，按该测试设置 `names.wide`。
- 仅在有独立证据时手工填写 `units` 的正整数。执行框使用 `units.vector` 和 `units.wide` 分别表示 NEON 和 SVE 的等效通路数。旧报告可沿用 `labels.wide`。某侧缺数时只显示名称和已知位宽，不能按另一侧的位宽比例推算。无 SVE 信息的 Arm 和 x86 沿用原有布局。
- `units.alu` 和 `units.agu` 同样需要独立证据。旧 `rates` 不参与绘图。检查多种链数、源寄存器组合、指令混发和单线程复测。记录目标指令分子、周期分母、各组中位数和最快可复现配置，不能拿单个测点取整推断物理端口数量。
- 检查正文和打印版的链接、文字边界、箭头终点和估算符号。用缺数据的画像确认不会显示其他机器的结论。

## 新机器采集

先用 `scripts/probe.py inventory` 和 Linux 拓扑核实 CPU、同胞、L3 掩码、页大小、允许 CPU 与 NUMA。按实际拓扑设置 `CPU`（测试核）、`PEER`（同物理核的另一个线程）、`CONTROL`（控制核）和 `NODE`（内存节点），控制核放在目标 L3 外且与目标同 NUMA 节点。内存同节点绑定。Windows 可做离线重绘，以下采集使用原生 Linux。

```sh
python3 -B scripts/profile.py --cpu "$CPU" --out baseline --report
nice -n 18 numactl -C "$CPU,$PEER,$CONTROL" -m "$NODE" python3 -B scripts/profile.py --cpu "$CPU" --strategies --queue-control "$CONTROL" --queue-node "$NODE" --review-peer "$PEER" --review-control "$CONTROL" --review-node "$NODE" --report --out deep
```

第二条是完整示例，要求带 SMT 的 AArch64、4 KiB 页、64 B 数据行、PMU 和可用的编译器。按需删除不适用的分组。没有大页条件给策略组加 `--base-only`。x86-64 可使用基础画像和 `--strategies`，AArch64 专用部分不替换为其他 ISA 的数据。要做完整偏移扫描再加 `--dense-forward`。指定的同胞用于并行测量，原有 `--peer` 针对核间交接，含义不同。

缺少分组时读 profile.json 的 pending、status、failures，策略的 progress.json 和各组的 score.json。脚本返回非零仍可能有可用结果。将不存在的配置标为缺测，保持原始输出，另开目录复测。部分组返回的 unavailable 或 sparse 表示证据不足，不用于精度结论。

## 只补 Olympus 对照

```sh
nice -n 18 numactl -C "$CPU,$PEER,$CONTROL" -m "$NODE" python3 -B scripts/review_probe.py --cpu "$CPU" --peer "$PEER" --control "$CONTROL" --node "$NODE" --trials 5 --attempts 30 --panels rename,frontend,memory --out paired-run
nice -n 18 numactl -C "$CPU,$PEER,$CONTROL" -m "$NODE" python3 -B scripts/review_probe.py --cpu "$CPU" --peer "$PEER" --control "$CONTROL" --node "$NODE" --trials 3 --attempts 30 --panels forward --dense --out forwarding
```

| 组 | 实验定义与判读 |
|---|---|
| frontend | 独立代码区，单线程、同胞依赖加法、两线程同测。固定 16 B 直接跳转，另以 8 B 条件跳转比较总跳和每八轮一轮不跳，后者多执行 NOP。4–4096 KiB 代码扫描计已执行 NOP 字节，不给物理取指宽度或包含错误路径的预测请求数。 |
| rename | 对比依赖 MOV、独立 MOV 和依赖 ADD。若依赖 MOV 更快，进一步检验消除和旁路。只有两端做等价工作时才报告整核吞吐。 |
| memory | 随机单环每行一个触点，链长取完整圈并检查终点，另测顺序成对 NEON 加载。区分有效读字节、缓存回填和链路流量。不要混用不同流量的延迟与吞吐估算在途量。 |
| forward | 8 B 与 16 B 各一矩阵。相对 64 B 对齐起点改变写偏移和读偏移，默认抽样，`--dense` 扫每个字节。两图同色阶。主对角线同址，近邻部分覆盖，远处没有读后写递推依赖。 |
| 应用 | 只有使用对应版本、输入、编译参数并验证输出后才能填 SPEC 栏。分开记录单副本、两副本各自速率、共同时间段与总吞吐。事件不支持或测试读零时先做正对照。不能把 stall cycles、slots、指令和微操作任意凑成百分比堆叠。 |

每种线程组合单独建基线。脚本核对同胞与 L3、NUMA、抢占与缺页、PMU 时间、指令数、同胞活动和频率变化。采样前检查被测主核是否空闲，运行中监控抢占。第二线程重新打开 PMU 组时清零上一次组的时间基准。要求每线程 running 等于 enabled，且正值不超过本线程墙钟时长。两线程窗口交集须至少覆盖并集的 90%。整核吞吐用两边完成的同类工作量之和除以时间并集，单独给各自速率。两个线程的周期不能相加充当整核周期。估计 SMT 收益时保持同样的工作单位与时间边界。

## 深入验证与跨平台对照

按[执行、排队与翻译的鉴别实验](pressure-controls.md)补测 ports、gradient、队列顺序和页间距。后台链数要配实际吞吐，在线状态的三段对照要配同一可执行文件的哈希。总图保留容量与个数，吞吐曲线留在正文。

依据公开图表补充对照时，优先取原始数据。只有图片时，标定横纵坐标、线性或对数变换、像素边界和图例，再提取稀疏读点。区分人工判读、颜色匹配与本机采样，保留来源和像素灵敏度，避免把读图误差画成测量置信区间。原图为多平台时才加入本机曲线，明确页大小、分支间距、指令宽度和每线程或整核的分母。保留各自实测范围，遮挡无法判读时留空。图表和截图放在项目报告目录。

## 图表接口

`scripts/uarch_report.py` 的 render 接收 version=1、platform、context、pages 和 sources。用 page、curve、series、bar、matrix 组装。每页放一或两幅关联图，按共同分母选择坐标范围，解释观察、可能机制和反例。line 点为 [x,y] 或 [x,中位数,最小值,最大值]，缺测 y 为 null 并断线。heat 用显式行列，dense 保留逐字节坐标，surface 使用递增的正数对数坐标并跳过缺角网格。table 记录离散区间。architecture 用 labels 指明 [显示文本,来源]，来源为 os、measure、estimate、open。links 只能指向已存在的页面。不要在模板中固化特定机器的拐点。
