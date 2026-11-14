# MARS

[English](README.en.md)

MARS 是项目级自主研究工作台。给出目标、硬约束和预算后，它调研、提方案、修改候选代码、执行项目评测、比较实测结果并保存经验。每个项目用自己的代码、数据和评测脚本，运行记录、原始序列、图表和报告保存在项目文件夹。

## 仓库

| 目录 | 内容 |
| --- | --- |
| `mars-core` | 内核、`mars` CLI、模型访问、后台任务、实验库 |
| `mars-app` | FastAPI 服务与 React 工作台，内核接口版本 8 |
| `mars-deploy` | Windows x64 / Linux 离线安装、模型与沙箱检查、更新包构建 |
| `bench` | 单编码智能体、完整 MARS、关闭上下文组装器三组对照 |

## 本机运行

需要 Python 3.11+ 与 Git。源码安装使用同一个虚拟环境，前端构建产物已随仓库提供。ZCode 与系统沙箱用于修改候选代码。模型连接在本机配置。

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -e './mars-core[dev]' -e ./mars-app
.venv/bin/python -m uvicorn mars_app.main:app --app-dir mars-app/server --host 127.0.0.1 --port 8020
```

浏览器打开 `http://127.0.0.1:8020`。Windows 源码环境将解释器路径换成 `.venv\Scripts\python.exe`。离线安装使用部署文档中的入口。

模型设置可在工作台的设置中编辑，或复制 `mars-core/configs/models.example.yaml` 到本机文件并设置 `MARS_MODELS_CONFIG`。Key 使用环境变量或本机 env 文件。`stream: auto` 根据体检档案选择通道，协议失败时切换一次。重试时间窗默认 30 分钟，耗尽后任务进入等待模型，恢复后继续。`judge` 可单独指定评审模型。

## 六页工作台

概览展示目标进度、折中前沿、运行任务与待处理事项。研究页包含研究约定、候选谱系和审批。实验页汇集 research、verify、batch、hpo 和外部导入的数据。图表与报告页提供交互图、结构图及 Markdown / Word / PPT / Excel 导出。资料页管理实验经验、项目资料与 Skill。设置页配置项目、模型、原始数据上限和启动时自动恢复。

底部指令栏接受目标或操作指令，返回可编辑研究约定、任务确认卡、图表或引用实验的回答。消耗评测算力的操作经确认卡启动。分析脚本保存在任务的产物目录，图片与数据可在任务或资料页打开。派生列显示为 `derived.<name>`，可继续画图与导出。

研究约定包括指标或检查字段的方向、期望值、可接受值、硬约束、时长 / 评测次数 / Token 预算。未指定可接受值时按基线到期望的 80% 生成草稿。审批方式为关键节点审批、逐步审批、AI 接管。运行中可批注、暂停家族、指定父候选、追加方案、调整预算或停止。

任务由独立 worker 执行。关闭网页后任务继续，worker 中断后保留已完成步骤。概览页可恢复，启动时自动恢复默认关闭。五种状态为运行中、等待模型、等你确认、已中断可继续、完成，结果级别为达到期望、落在可接受范围、未达到。

## 接入自己的代码仓

新建项目并选择代码仓后，概览展示就绪清单。点击「智能接入」，核对生成的目标、指标、可改文件、领域说明、数据集和评测脚本，确认后试跑小预算基线。当前步骤、模型输出和产物可以在活动流中展开。任务中断后从原任务继续，评测错误可以请求修复一轮再确认。

资料页可以添加文档、表格、图片和笔记，预览、改名、附说明或取消纳入。仓库内的 README 和 AGENTS.md 自动识别。模型档案支持图像输入时向相关模型发送图片，其他调用使用文件名与说明。

资料页的「数据集」支持多文件或通配规则批量登记、自由标签与统一配置。大文件保留原位置。大量数据集通过搜索、标签、全选和已选计数管理，任务文件可写 `datasets: ["tag:批次一"]`。

研究详情和指令记录共用活动流。可以在研究页面直接问「它现在在干什么」「目前调研了哪些内容」「为什么选这个方向」，主控按需查阅该研究的过程记录。没有产出的阶段显示未开始。

## 从干净检出运行 toy

以下步骤仅需本机 Python 与 Git，评测直接读取示例数据。先完成上面的依赖安装。在仓库根目录执行，目标目录应尚不存在。

```sh
cp -R mars-core/examples/toy /tmp/mars-toy
.venv/bin/mars --project /tmp/mars-toy project prepare --json
.venv/bin/mars --project /tmp/mars-toy project inspect --json
.venv/bin/python -c 'from mars import api; p="/tmp/mars-toy"; b=api.baseline_dir(project_root=p); print(api.evaluate(b,"clean",40,1,baseline=True,details=True,project_root=p))'
```

评测返回实测指标、实验 id 与产物目录。`runs/evaluations/<id>/data/` 包含 `training.csv` 和 `manifest.json`。在工作台打开 `/tmp/mars-toy` 可查看这些实验和曲线。自主研究还需填写模型连接、安装编码代理并完成系统沙箱检查。

安装并配置模型后，先运行 `mars --project /tmp/mars-toy doctor`（机器可读输出加 `--json`）。设置页的「安装自检」使用相同检查和结果：Python/依赖、各模型角色连接与档案、编码代理启动、系统沙箱、代码版本、数据和一步评测冒烟。

无 Git 版本的来源代码由「新建/打开」或 `project prepare` 在项目的 `workspace/initial-source` 建立初始副本与版本，原来源文件夹保持只读。`research start` 也会自动准备。

任务仅有五种状态：运行中、等待模型、等你确认、已中断可继续、完成。异常、配置或上下文错误均为「已中断可继续」并带原因；修好条件后用 `mars jobs resume <id> --yes` 或界面「继续」恢复同一任务，跳过已完成子步骤。旧版 `completed + error` 读取时按可继续处理中断。仅正常结束为 `completed`。

`research start --auto-approve` 优先于任务文件，运行快照保存 `approval_mode: ai`、`human_approval: false`，研究约定确认仍由人执行。运行中手动切换审批方式优先于启动参数。非交互或 JSON 模式需要确认的命令必须加 `--yes`，缺少确认时直接返回可读错误，不读取标准输入。

配置中的 `context_length` 优先于能力档案；没有配置才使用实测容量，未体检默认 32768/弱档。Step1 预算 `budget.step1_minutes` 缺省 15 分钟，等待模型和等待审批不计时，预算耗尽中断并保留成果，可增加后继续。概览任务显示各阶段用时。Step1 模型调用限制输出和已配置的思考开关；方案修订仅输出变动字段，由程序保留其余字段并校验完整方案。

## CLI

```sh
mars --project /path/to/project ask '比较选中的实验' --json
mars --project /path/to/project research start tasks/research.yaml
mars --project /path/to/project research status RUN_ID --json
mars --project /path/to/project research approve RUN_ID --ids P00,P01
mars --project /path/to/project research note RUN_ID '检查这一轮的原始数据'
mars --project /path/to/project jobs list --json
mars --project /path/to/project jobs resume JOB_ID
mars --project /path/to/project tool list --json
mars --project /path/to/project batch params.json
mars --project /path/to/project plot chart.json --output runs/figures/chart.png
mars --project /path/to/project report report.json --output runs/reports/report.md
mars models check --role strong
mars update /path/to/update.zip --json
mars update --rollback --json
```

`project new/list/inspect`、`research continue/proposal/pause/budget/mode/stop`、`verify`、`hpo`、`survey`、`import`、`jobs status/stop` 同样可用。`--json` 输出结构化结果，`--yes` 用于已授权的算力确认。旧命令入口保留读取和调用兼容。

## 项目扩展与数据

项目声明 `.mars/project.yaml` 保持 schema_version 2。`tools` 声明命令、参数 schema、产物目录和算力标志。Skill 存在 `.mars/skills/<name>/SKILL.md`，可自动检索或在约定中指定。`mcp_servers` 声明 stdio / HTTP 服务与环境变量引用，任务启动时连接。数据集名和指标列来自项目声明。

实验库 `runs/mars.db` 由内核写入。实验记录不可变，旧 `history.jsonl` 首次读取时导入。派生量单独保存，带脚本、输入实验与条件来源。评测脚本通过 `{data_dir}` 输出原始序列和 manifest，图表、CLI 和报告共用数据处理。项目中的 `templates/` 可放置 docx / pptx 模板。完整字段与命令协议见项目接口文档。

分析脚本仅能读项目 runs 数据及 Python 运行库，写入本次任务产物目录。macOS 使用系统 sandbox-exec，Linux 使用部署沙箱的 bubblewrap。Windows 当前包装器会拒绝要求严格读取隔离的分析脚本。编码代理沙箱的平台限制与实机检查步骤见部署文档。

## 验证与跑分

```sh
cd mars-core
../.venv/bin/python -m pytest -q
cd ../mars-app
../.venv/bin/python -m pytest -q
cd web
npm ci
npm test
npm run build
```

应用测试与前端构建串行执行。`web/dist` 随源码入库，修改前端后需最后重新构建。无外部模型的跑分流程验证在仓库根目录运行以下命令。

```sh
.venv/bin/python bench/run.py --dry-run --out /tmp/mars-benchmark
```

默认每组重复三次，输出 `summary.md`、`summary.json` 以及逐次日志和实测产物。替身模型用于验证流程。真实模型的对照运行由使用者另行执行，配置与统计口径见跑分说明。

[项目接口](mars-core/docs/项目接口.md) · [跑分说明](bench/README.md) · [内网安装](mars-deploy/docs/install.md) · [更新与回滚](mars-deploy/docs/updates.md) · [Windows 检查](mars-deploy/docs/windows.md)
