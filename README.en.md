# MARS

[中文](README.md)

MARS is an autonomous research workbench for project folders. It turns goals, constraints and budgets into analysis, proposals, candidate implementations and measured comparisons. Each project supplies its code, data and evaluation protocol; experiments, research memory and reports stay with the project.

With Python 3.11+ and Git, run from the source root (built frontend included):

```sh
python3.12 -m venv .venv
.venv/bin/python -m pip install -e ./mars-core -e ./mars-app
mkdir -p local
cp mars-core/configs/models.example.yaml local/models.yaml
export MARS_MODELS_CONFIG="$PWD/local/models.yaml"
.venv/bin/python -m uvicorn mars_app.main:app --app-dir mars-app/server --host 127.0.0.1 --port 8775
```

Open <http://127.0.0.1:8775>, select Model connections, save the configuration and test the connection. Select New project and follow Project folder → Model connections → Code and references → Execution environment → Research data → Check and create. Remote GPU execution and server datasets are configured in the corresponding steps; datasets remain in place.

Follow the [user guide](docs/使用指导书.md) to prepare the bundled fitting example, evaluate its baseline, confirm a research contract and start a study. The six pages are Overview, Research, Experiments, Charts and reports, Materials, and Settings. The workbench and CLI share experiment records; the kernel API version is 16.

[PDF guide](docs/使用指导书.pdf) · [Offline installation](mars-deploy/docs/install.md) · [Project interface](mars-core/docs/项目接口.md) · [Contributing](CONTRIBUTING.md) · [1.0 release notes](docs/发布/发布说明_1.0.md)
