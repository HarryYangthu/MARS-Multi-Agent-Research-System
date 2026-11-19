# 参与开发

使用 Python 3.11+、Git 和 Node.js 20.19+。在仓库根目录创建共用环境：

```sh
python3.12 -m venv .venv
.venv/bin/python -m pip install -e './mars-core[dev]' -e ./mars-app
cd mars-app/web
npm ci
```

## 目录与边界

| 目录 | 职责 |
| --- | --- |
| mars-core | 研究循环、模型、任务、实验库、记忆、CLI |
| mars-app/server | HTTP 服务；通过 mars.api 控制内核，只读研究产物 |
| mars-app/web | 六页工作台、交互图表、中英文文案 |
| mars-deploy | 离线安装、自检、更新、发布审计 |
| bench | 可重复的流程与效果对照协议 |
| docs | 使用与发布手册 |

内核 API 当前为 16。变更公开接口时同步更新应用支持版本、测试和迁移说明。项目声明保持 schema_version 2，新增字段提供缺省值，已有项目与 runs 保持读取兼容。实验记录不可改写。

仓库保持领域中立。项目代码、指标协议、数据和背景资料放在项目文件夹。服务地址、账号、Key、个人路径和内部材料不进入源码、测试、截图或构建产物。测试使用临时项目和回环协议替身。

界面只保留标签、状态、数值、操作和必要错误；沿用可拖动的工作台布局，中英文同步。每项修复增加回归用例，指标由真实评测命令产生，模型不负责判定门槛。

## 检查

在仓库根目录执行；各套件分别运行：

```sh
PYTHONPATH="$PWD/mars-core" .venv/bin/python -m pytest -q mars-core
PYTHONPATH="$PWD/mars-core" .venv/bin/python -m pytest -q mars-app
PYTHONPATH="$PWD/mars-core" .venv/bin/python -m pytest -q mars-deploy
cd mars-app/web
npm test
npm run build
```

前端构建放在应用测试之后，更新 web/dist，移除构建替换的旧哈希文件。Python 使用 Ruff，行宽 120；只格式化本次修改的文件，既有未格式化测试仅追加用例。

```sh
ruff format --config ruff.toml path/to/changed.py
ruff format --check --config ruff.toml path/to/changed.py
.venv/bin/python mars-deploy/build/release_audit.py --include-untracked
.venv/bin/python mars-deploy/build/release_audit.py --forbidden-words /path/to/local-words.txt
```

禁用词文件为 UTF-8，每行一个字面词，空行和 # 开头的行跳过；由发布者保存在本机。审计默认扫描 git ls-files 对应的当前内容，包括 dist，命中返回 1、执行错误返回 2，不输出匹配值。二进制图片另做目视核验，PDF 同时提取文本；新增发布文件在提交前使用 --include-untracked 检查。

## 提交与评审

一个提交解决一个具体问题，标题说明行为变化。评审材料写清触发条件、修复结果、测试命令和兼容影响。涉及界面附实际截图；涉及研究执行附临时项目、约定和产物路径。运行、缓存、本机配置和根目录 REPORT_*.md 不入库。

包含凭据或越权访问的问题，通过代码托管平台的私密安全报告入口提交最小复现；入口不可用时使用维护者指定的私密渠道。普通缺陷在 Issue 中提供版本、系统、命令、错误和脱敏日志。
