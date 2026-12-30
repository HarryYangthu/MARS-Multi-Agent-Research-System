# 内网安装与启动

使用 Git 克隆的 `MARS-Code` 和独立 `bundle` 时，按[Windows 内网部署](../../docs/Windows内网部署.md)操作。本页其余步骤适用于包含安装根目录和 `code` 目录的分发格式。

离线包支持 Windows x64 和 Linux x64。构建端准备依赖，目标机器运行安装器。网页服务仅监听 `127.0.0.1`。

## 构建两类包

在安装了构建依赖的外网环境，从 mars-deploy 目录执行。

```sh
python build/build_bundle.py --platform windows-x64 --out dist --split --version 0.2.0
```

依赖包包含 Python 分发环境、wheels、Node、编码代理、平台 Git 与安装脚本。代码更新包包含 mars-core、mars-app、已构建的 web/dist 和逐文件 SHA-256 清单，绑定依赖锁哈希。前端修改在应用测试结束后最后构建。版本号由发布者指定。

## 首次安装

1. 将依赖包解压到安装根目录，将匹配的代码包解压到其 `code/`。
2. Windows 双击根目录 `install.cmd`，Linux 执行 `./install.sh`。安装器校验包与依赖锁，并从附带 wheels 安装共享环境。
3. 在 `code/mars-deploy/local/models.yaml` 填模型连接，Key 保存在 `models.env` 或进程环境变量。远程评测信息在本机 machine 配置，模型服务和机器连接由使用者填写。
4. 先运行 `mars --project <项目文件夹> doctor`，检查结果也显示在设置页。需要检查部署包与离线依赖时，运行根目录 `mars-check.cmd` 或 `./mars-check`，检查文件锁、路径、沙箱、编码代理和应用。`--live --remote --sources --evaluate` 会实际访问模型、数据和项目命令，需在目标环境执行。
5. 使用 `mars-app.cmd` 或 `./mars-app` 启动工作台。在网页选择项目文件夹，运行预检并填写模型配置。

Windows 编码沙箱现有网络隔离限制和本机显式设置步骤见 Windows 文档。严格读取隔离的分析脚本在 macOS 使用 sandbox-exec，在 Linux 需要 bubblewrap，当前 Windows 包装器会返回明确错误。平台实机检查结果以本机输出为准。

## 日常操作

工作台有概览、研究、实验、图表与报告、资料、设置六页。底部指令栏整理研究约定或生成任务。研究约定含期望值、可接受值、硬约束、预算与审批方式，可选择关键节点审批、逐步审批或 AI 接管。

`stream: auto` 由设置页模型体检选择通道。默认重试窗为 30 分钟，随后等待模型并定时探测恢复，等待时间单独累计。每项任务有独立 worker，网页退出后继续执行。中断任务可从概览或 `mars jobs resume` 继续，启动时自动恢复在设置中开启。

项目通过 `.mars/project.yaml` 声明 tools 与 MCP，凭据引用环境变量名。Skill 位于 `.mars/skills/<name>/SKILL.md`。评测结果与原始数据在项目 runs 中，更新后继续读取同一批文件。

```sh
mars --project /path/to/project jobs list --json
mars --project /path/to/project jobs resume JOB_ID --yes
mars --project /path/to/project research status RUN_ID --json
mars --project /path/to/project tool list --json
```

代码升级和回滚使用 `mars update`。完整流程见更新说明。

[更新说明](updates.md) · [模型配置](models.md) · [Windows 检查](windows.md) · [项目接口](../../mars-core/docs/项目接口.md)

工作台首页的「本机执行沙箱」默认关闭。开关影响之后启动的 ZCode 主控、编码进程和本机评测，设置保存在 MARS_HOME 下的 execution-sandbox.json。工具权限、研究可改文件和生成式分析脚本的严格隔离仍按各自协议执行。
