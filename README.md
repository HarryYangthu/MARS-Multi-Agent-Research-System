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

## 文档

- [使用指导书](docs/使用指导书.md)（[PDF](docs/使用指导书.pdf)）：装好、接项目、跑一次、看结果，半小时跑通自带示例
- [项目接口](mars-core/docs/项目接口.md)：项目声明、评测协议、远程执行
- [1.0 发布说明](docs/发布/发布说明_1.0.md) · [变更日志](CHANGELOG.md) · [参与开发](CONTRIBUTING.md)

## 许可证

[MIT](LICENSE)。第三方依赖见 [THIRD_PARTY_LICENSES.md](THIRD_PARTY_LICENSES.md)。
