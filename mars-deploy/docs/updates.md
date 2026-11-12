# 离线依赖包与代码更新

构建完整依赖时使用现有构建器，增加 `--split --version 0.2.0`，一次生成依赖包和代码更新包：

```sh
python build/build_bundle.py --platform windows-x64 --out dist --split --version 0.2.0
```

依赖包包含 Python 分发环境、wheels、Node、编码代理运行时、Windows Git 和安装脚本，不含内核、应用代码和前端静态文件。
代码更新包包含 mars-core、mars-app、已构建的 web/dist 以及 manifest.json。清单包含版本、每个文件的 SHA-256 与目标依赖锁 SHA-256。
本机配置、项目、运行、工作区和虚拟环境不进入代码更新包。

依赖不变时，只构建代码更新包。先提交代码并构建前端，再指定目标安装使用的依赖锁：

```sh
python build/releases.py --lock /path/to/pylock.windows-x64.toml --version 0.2.1 --out dist
```

也可对已暂存或解压的完整离线包运行 `python build/releases.py --bundle <目录> --version 0.2.0 --out dist`。
单仓和独立仓布局均按已提交的 HEAD 打包。前端 dist 来自本机构建，构建器检查是否晚于源码。
源码更新由使用者确认并提交后再构建发布包。应用测试结束后最后执行 npm run build，确保 dist 与所发代码一致。

首次安装：把依赖包解压到安装根目录，把代码更新包解压到其 `code/`，再运行根目录的 install.cmd 或 install.sh。
后续代码升级与回滚：

```sh
mars update /path/to/MARS-update-0.2.1.zip --json
mars update --rollback --json
```

升级在改动文件前验证完整清单、SHA-256 和实际已安装的 `bundle/pylock.*.toml`；依赖锁不一致时要求新的依赖包。
备份位于安装根目录的 `.mars-update/previous`，只保留上一版；被替换的旧代码会删除，配置、项目和 Python 环境保持原位。
更新失败会恢复刚才的代码快照。设置中的模型连接页显示当前版本。回滚同样保留本机文件。

Python 构建和更新路径可在 macOS 测试。Windows x64 的安装入口、解压、依赖安装和文件占用行为需要在 Windows 实机再验收。

## 更新后的功能核对

当前代码使用 API_VERSION 7，提供概览、研究、实验、图表与报告、资料、设置六页及底部指令栏。确认研究约定的目标、可接受值、预算与审批方式后启动独立 worker。中断任务从概览或 `mars jobs resume` 恢复，已完成步骤复用。schema_version 2 项目和旧 runs 可继续打开。

本机模型配置可使用 `stream: auto`，体检档案选择通道，断流后重试和等待恢复。项目声明的 tools、Skill 和 MCP 继续由原项目文件提供。更新完成后可通过 `mars tool list`、`mars jobs list` 和设置页版本号检查接口与配置。

本次分析脚本使用的 `--read` 严格沙箱入口同时涉及 mars-deploy。代码更新包只含 core/app，已有安装若使用旧版部署包装器，需要同步本版依赖包中的 mars-deploy 文件，才能识别该入口。Windows 当前严格读取分析会返回错误，macOS 与 Linux 的系统隔离需在目标机执行检查。

[首次安装](install.md) · [项目接口](../../mars-core/docs/项目接口.md)
