# MARS 跑分

三组共用一份研究约定、基线、数据、可改文件、系统沙箱、编码代理和评测预算。

| 组 | 执行路径 |
| --- | --- |
| `single-coder` | 一个持续编码会话接收目标、门槛、评测命令与实测反馈，自行循环到预算耗尽 |
| `mars` | 原有完整研究图，含调研、提案、档案、上下文组装与经验提炼 |
| `mars-truncated` | 同一研究图，使用已有 24,000 字符历史截断对照 |

编码、范围回滚、项目检查、筛选、复验和三种子确认复用同一内核实现。各角色统一使用所选配置中的 coder 模型及请求参数，备用角色为空。项目扩展工具与 MCP 在全部组统一关闭，保留共用的代码与评测权限。每次运行使用独立项目副本和进程，原代码与数据只读引用。

单编码组的任务卡包含目标、指标定义、数据集和已解析的项目路径、可直接执行的检查命令、评测模板与可改配置键。任务卡保存在该次运行的 `runs/benchmark/single-coder/task.json`，共享评测器在每轮提交后返回实测反馈。

## 无外部模型的流程验收

在仓库根目录和已安装依赖的环境运行以下命令。

```sh
.venv/bin/python bench/run.py --dry-run --out /tmp/mars-bench
.venv/bin/python bench/run.py --dry-run --repeats 1 --repeat mars=2 --out /tmp/mars-bench-repeat
```

toy 会实际训练和评测。模型、文献源、编码 app-server 协议和系统沙箱使用仓库已有测试替身，连接只使用回环地址。`summary.md` 和 `summary.json` 标记 dry_run。自动化测试为 `mars-core/tests/test_benchmark.py`。

## 使用真实模型

```sh
.venv/bin/python bench/run.py \
  --project /path/to/project \
  --task /path/to/project/tasks/research.yaml \
  --models /path/to/local/models.yaml \
  --machine /path/to/local/machine.yaml \
  --evaluations 60 --repeats 3 \
  --out /path/to/benchmark-results
```

执行前显示共用条件并确认。`--yes` 表示启动已获授权。`--groups` 可选组，`--repeat GROUP=N` 为某组覆盖次数，缺省每组三次。使用一个新输出目录。每组审批方式统一设为 AI 接管，初始约定通过本次启动确认。统计的人工介入次数覆盖启动后的运行过程，当前自动协议为 0。

结果包含达标级别计数、主目标改进的中位数与最小 / 最大值、耗时、Token 和人工介入次数。主目标改进按指标方向计算基线与候选的差，跨数据集取均值，相对改进再除以基线绝对值。确认候选使用三种子中位数，其他候选使用复验测量。基线为零时相对改进为空。候选必须满足硬约束，选主目标改进最大的复验候选，达标级别由档案库保留。

每次的 `request.json`、`result.json`、`log.txt` 和独立项目文件夹可追溯条件与测量。`protocol_id` 校验三个组共用的配置。Token 未知时对应汇总保持空，并保留未知调用数。某次失败会进入 `error` 计数，程序返回非零，已经完成的汇总仍保留。

本分支只运行本地替身验收。真实模型研究效果与长时性能需在目标环境执行以上协议后比较。

## 主控研究过程问答

`director_questions.yaml` 包含 34 问，覆盖项目、实验、模型环境、研究阶段、中断、预算与无信息问题。对已有项目运行真实模型问答时，以下命令创建独立对话工作区，读取原研究并在结束后核对所读取产物的哈希。

```sh
.venv/bin/python bench/director_qa.py --project /path/to/project --run research-name \
  --models /path/to/local/models.yaml --out /path/to/new-qa-results
```

回答经真实模型按对应的原始记录判分，并检查内部标识泄漏。`result.json` 保存每问原文、回答、错误、判分理由、用时、答对率与 token 用量。判分模型属于辅助评估，典型错例仍需人工核对。`--ids` 可复验指定问题，`--resume` 可复用已建立的独立工作区。
