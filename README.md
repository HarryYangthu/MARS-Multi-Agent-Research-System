# MARS

[English](README.en.md)

MARS 是项目级自主研究工作台。给出目标、约束和预算，它组织分析、提案、候选实现和评测，用实测结果比较方案并保留研究记忆。代码、数据和评测协议由项目提供，实验与报告保存在项目文件夹。

使用 Python 3.11+ 与 Git，在源码根目录执行（前端已构建）：

```sh
python3.12 -m venv .venv
.venv/bin/python -m pip install -e ./mars-core -e ./mars-app
mkdir -p local
cp mars-core/configs/models.example.yaml local/models.yaml
export MARS_MODELS_CONFIG="$PWD/local/models.yaml"
.venv/bin/python -m uvicorn mars_app.main:app --app-dir mars-app/server --host 127.0.0.1 --port 8775
```

打开 <http://127.0.0.1:8775>，先点「模型连接」保存配置并「测试连接」，再点「新建项目」。向导依次填写「项目文件夹 → 模型连接 → 代码与资料 → 执行环境 → 研究数据 → 预检并创建」。远程 GPU 与服务器数据在后两步登记，数据保留原位置。

先按[使用指导书](docs/使用指导书.md)跑自带的一维拟合示例：准备项目、评测基线、确认研究约定、启动研究。工作台有「概览、研究、实验、图表与报告、资料、设置」六页，与 CLI 共用实验记录；当前内核 API 为 16。

[使用指导书 PDF](docs/使用指导书.pdf) · [离线安装](mars-deploy/docs/install.md) · [项目接口](mars-core/docs/项目接口.md) · [参与开发](CONTRIBUTING.md) · [1.0 发布说明](docs/发布/发布说明_1.0.md)
