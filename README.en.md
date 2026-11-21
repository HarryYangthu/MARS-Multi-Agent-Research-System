# MARS

[中文](README.md)

MARS is a project-level autonomous research workbench. Given goals, hard constraints and a budget, it analyzes, proposes, edits code and measures, decides the next step from measured results, and records the whole process in the project folder. Your project supplies the code, data and evaluation command.

## Install

Python 3.11+ and Git. From the source root (macOS / Linux):

```sh
./start.sh
```

The first run creates `.venv`, installs the dependencies and copies the example model config to `local/models.yaml`, then starts the workbench; later runs start it directly. Use `MARS_APP_PORT=9000 ./start.sh` for another port and Ctrl+C to stop.

<details><summary>Manual install</summary>

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -e ./mars-core -e ./mars-app
mkdir -p local && cp mars-core/configs/models.example.yaml local/models.yaml
export MARS_MODELS_CONFIG="$PWD/local/models.yaml"
.venv/bin/python -m uvicorn mars_app.main:app --app-dir mars-app/server --host 127.0.0.1 --port 8775
```

</details>

Open <http://127.0.0.1:8775>, configure and test models under Model connections, then create a project. Offline Windows / Linux packages: [install](mars-deploy/docs/install.md).

## Documentation

- [User guide (Chinese)](docs/使用指导书.md) ([PDF](docs/使用指导书.pdf)): install, connect a project, run once, read results
- [Project interface](mars-core/docs/项目接口.md)
- [1.0 release notes](docs/发布/发布说明_1.0.md) · [Changelog](CHANGELOG.md) · [Contributing](CONTRIBUTING.md)

## License

[MIT](LICENSE). Third-party dependencies: [THIRD_PARTY_LICENSES.md](THIRD_PARTY_LICENSES.md).
