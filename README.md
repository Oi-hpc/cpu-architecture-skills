# CPU Architecture Skills

用微基准测量 Arm 和 x86 处理器的行为，用代表性程序片段检验模拟器的预测。三个 Skill 可以分别使用。通用测量方法、报告生成器和采样工具在这个仓库维护，具体机器的测量结果、模型参数和回归用例由使用方管理。

| 任务 | 入口 | 可以得到什么 |
| --- | --- | --- |
| 测量一台 CPU | [cpu-microarch-probe](cpu-microarch-probe/SKILL.md) | 拓扑、吞吐、分支、乱序窗口和存储层次的测量，以及带来源和单位的单平台报告 |
| 找到能代表程序不同阶段的片段 | [sample-with-simpoint](sample-with-simpoint/SKILL.md) | 检查基本块向量，按阶段权重生成抽样计划，汇总 CPI |
| 比较两个硬件配置 | [sample-with-livesim](sample-with-livesim/SKILL.md) | 分层选取可恢复的检查点，配对比较两种配置下的周期和不确定性 |

## 在新项目中使用

仓库根目录直接包含三个 Skill。下列命令适用于尚未使用 `.agents/skills` 的 Git 项目。将 `SKILLS_URL` 设为本仓库的 Git 克隆地址。

```bash
git submodule add "$SKILLS_URL" .agents/skills
git -C .agents/skills switch --detach v1.1.0
git add .gitmodules .agents/skills
python -B .agents/skills/check.py
```

已有本地 Skill 的项目可以单独克隆本仓库，将所需的目录链接到项目的 Skill 目录。保留现有的本机配置。项目应提交经验证的子模块版本，复现测量时用 `git submodule update --init --recursive` 恢复该版本。

## 离线验证

在本仓库根目录用 Python 3.10 或更高版本运行。验证只依赖标准库，检查三份入口、文档中的相对链接、命令行帮助与各自的单元测试。采样测试使用仓内的合成样本。

```bash
python -B check.py
```

已有 `profile.json` 的画像目录可以直接生成离线报告。输出包括自包含的 HTML、SVG 图、数据表和来源哈希。实测环境、额外的 PDF 导出依赖和证据要求见[单平台评测方法](cpu-microarch-probe/references/single-platform.md)。

```bash
python -B cpu-microarch-probe/scripts/uarch_report.py --profile /path/to/profile --out out/review
```

## 使用范围和外部依赖

- 实机测量按各项实验准备 Linux、编译器、绑核工具和硬件计数器。各架构支持的实验不同，先检查[平台条件](cpu-microarch-probe/references/platforms.md)。记录无法测量的项目及原因。
- 队列实验默认使用自带发生器。可选的 `--asmgen` 对照需要使用方另外准备 [Chips and Cheese](https://github.com/ChipsandCheese/Microbenchmarks/tree/8e6c6bf09de5415bbaf8fa941375e05e5718e249) 和 [clamchowder](https://github.com/clamchowder/Microbenchmarks/tree/83c4938c531c2e121729dee9271693a936cd810d) 的固定版本导出。上游源码、导出汇编和项目专用导出脚本均未随本仓库分发。
- 采样工具负责计划和统计。收集轨迹、聚类、恢复检查点和执行详细仿真需要使用方提供后端。参见 [SimPoint 的后端要求](sample-with-simpoint/references/backends.md)和 [LiveSim 的数据约定](sample-with-livesim/references/data-and-adapter.md)。
- 只提交通用脚本、文档、测试和合成样本。机器访问配置、凭据、实测数据与具体芯片的参数留在各自的受控环境中。使用外部工具时遵守各自的许可。

## 维护与升级

从这个仓库的开发分支修改 Skill，在独立克隆中通过 `python -B check.py` 后发布版本。使用方切换到新标签，复算已有数据并核对结果，再单独提交子模块指针。回退时恢复使用方原来的指针并执行 `git submodule update --init --recursive`。

## 分发与数据隔离

实验目录放在仓库外。三个 Skill 共用的发行包只包含源码、说明、图标、模板与合成样本。图表测试使用虚构数值。采样目录的 `example.measurements.csv` 和 `results.synthetic.csv` 可用于手算核对。

在独立 Git 克隆中执行 `python -B package.py dist/skills.zip`，从当前提交生成不含提交历史的压缩包。脚本检查文件类型和样本摘要。如果需要更换样本，先核对生成过程、字段和来源，再更新摘要。发布前还要人工检查说明、注释和示例代码是否包含环境标识、输入内容或真实测量结果。

运行时生成的日志和报告可能包含模型名、文件路径、命令行与实测值。将它们留在各自的实验目录中。对外讲解实验方法时，优先使用可重建的合成数据，并明确标出示意用途。
