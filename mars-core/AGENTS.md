# mars-core 开发约束

MARS 内核负责主控、研究循环、模型访问、任务恢复、实验库、上下文、工具和 CLI。代码、数据、评测、检查和背景资料由项目文件夹提供，接口见 docs/项目接口.md。

## 硬约束
1. 不设代码行数上限(行数只作趋势统计)。Python 用 ruff format(行宽 120、保留引号风格)，一行一个语句。新增功能优先复用与删改被替换的实现。
2. 新模块必须对应一条验收用例（tests/ 中的单元测试或 live 检查），否则不加。
3. 生产指标来自实际项目命令，缺凭据、数据或服务时报错。自动化测试允许明确的模型和协议替身，评测与文件操作用真实临时项目验证，报告区分替身测试和实机验收。
4. 所有指标由项目的评测命令与检查脚本计算，模型只负责提出、解释和决策；门槛判定写在代码里（按研究约定），不交给模型。
5. 本仓不放任何领域代码、数据、背景资料或单位内部地址：它们属于项目文件夹（`.mars/project.yaml`、`.mars/pack/`、`context/`）。研究代码只读引用，在项目 workspace/ 下的本地副本和候选分支中运行。
6. 编码代理只取得本机网关临时令牌，操作受 PermissionPolicy 和平台系统沙箱限制。分析脚本只读 runs 数据，写本次任务产物目录。平台限制在部署文档与报告中说明。
7. 独立任务在 runs/jobs/<job_id>/ 保存步骤，研究用 checkpoint 恢复，已完成评测复用。通过 `mars jobs resume` 或 `mars research approve` 恢复。
8. 应用通过 mars.api 控制内核。API_VERSION 当前为 16，本阶段新增接口在报告登记，由集成统一升版。schema_version 2 和旧 runs 保持读取兼容，实验记录不可变。
9. 本阶段只修改工作区文件，提交由用户完成。报告、运行、缓存和临时产物保持忽略。

## 目录
- mars/project.py 项目声明解析与执行绑定；mars/workspace.py 基线副本、候选分支、范围检查、按项目命令评测（本地/远程）
- mars/llm.py 角色化模型访问（LiteLLM）；mars/gateway.py 本机网关；mars/codingagent.py CodingAgent 驱动
- mars/knowledge.py 知识库检索；mars/research.py 文献调研
- mars/step1.py 提方案；mars/step2.py 进化；mars/graph.py 编排（LangGraph）；mars/report.py 报告；mars/cli.py 命令行
- prompts/ 通用提示词（领域内容由项目 prompts 注入）；configs/ 模型与本机配置示例；examples/toy 最小示例项目
- mars/jobs.py、worker.py 后台任务；store.py 实验库；director.py 主控；context.py 上下文；tools.py 工具登记

## 验证

`cd mars-core && ../.venv/bin/python -m pytest -q` 使用仓库共用环境。沙箱权限失败保留原始错误并写明环境限制。
