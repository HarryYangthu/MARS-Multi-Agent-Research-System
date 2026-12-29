# MARS

[English](README.en.md)

MARS 是项目级自主研究工作台。给出目标、硬约束和预算，它完成分析、提案、改代码和实测，按实测结果决定下一步，全过程记录在项目文件夹里。代码、数据和评测命令由你的项目提供。

## 安装

需要 Python 3.11+ 和 Git。在源码根目录（macOS / Linux）：

```sh
./start.sh
```

第一次运行会建好 `.venv`、装上依赖、把模型配置样例复制到 `local/models.yaml`，然后启动并打开 <http://127.0.0.1:8775>；之后每次运行直接启动。换端口用 `MARS_APP_PORT=9000 ./start.sh`，按 Ctrl+C 停止。在「模型连接」填好模型并测试连接，再「新建项目」。

<details><summary>手动安装</summary>

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -e ./mars-core -e ./mars-app
mkdir -p local && cp mars-core/configs/models.example.yaml local/models.yaml
export MARS_MODELS_CONFIG="$PWD/local/models.yaml"
.venv/bin/python -m uvicorn mars_app.main:app --app-dir mars-app/server --host 127.0.0.1 --port 8775
```

</details>

Windows / Linux 离线包见 [离线安装](mars-deploy/docs/install.md)。

### 命令行查询研究

在离线包根目录启动工作台服务后，可在另一个 PowerShell 窗口运行以下命令。`--project` 指向工作台已打开的项目目录。先用前两条查询研究 ID、路线和轮次，再替换示例中的变量。

```powershell
.\mars.cmd --project .\P research list
.\mars.cmd --project .\P research rounds $run
.\mars.cmd --project .\P research diff $run $route $round
.\mars.cmd --project .\P research loss $run $route $round
.\mars.cmd --project .\P research spectrum $run $route $round --output-dir .\plots
.\mars.cmd --project .\P research compare $run $route $round
```

`--json` 输出结构化记录。`research loss` 省略路线和轮次可查看全研究曲线。`research spectrum --all-plots` 包含项目自定义名称的图和模型结构图。`research replay` 返回进化轨迹，`research followups` 列出补充实验。模型、图表、报告和其他工作台操作均可按服务自身公布的接口调用：

```powershell
.\mars.cmd workbench routes models
.\mars.cmd workbench describe PUT /api/models
.\mars.cmd --project .\P workbench call GET "/api/runs/$run/report" -o report.md
```

写入接口用 `--body-file request.json` 传入 UTF-8 请求体。服务地址自动识别本机 8020、8765、8775 端口，有多个实例或使用其他端口时，在命令开头指定 `--workbench-url http://127.0.0.1:端口`。原有内核命令仍可独立运行。

## 文档

- [使用指导书](docs/使用指导书.md)（[PDF](docs/使用指导书.pdf)）：装好、接项目、跑一次、看结果，半小时跑通自带示例
- [项目接口](mars-core/docs/项目接口.md)：项目声明、评测协议、远程执行
- [1.0 发布说明](docs/发布/发布说明_1.0.md) · [变更日志](CHANGELOG.md) · [参与开发](CONTRIBUTING.md)

## 许可证

[MIT](LICENSE)。第三方依赖见 [THIRD_PARTY_LICENSES.md](THIRD_PARTY_LICENSES.md)。
