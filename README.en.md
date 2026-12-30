# MARS

[中文](README.md)

MARS is a project-level autonomous research workbench. Given goals, hard constraints and a budget, it analyzes, proposes, edits code and measures, decides the next step from measured results, and records the whole process in the project folder. Your project supplies the code, data and evaluation command.

## Install

Python 3.11+ and Git. From the source root (macOS / Linux):

```sh
./start.sh
```

On macOS you can also double-click `启动MARS.command`. The first run creates `.venv`, installs dependencies and initializes the local model configuration. Use `MARS_APP_PORT=9000 ./start.sh` for another port and Ctrl+C to stop.

1. MARS creates a sibling `MARS-Research` folder on first startup and discovers existing projects in place. If the parent is read-only, select a writable location in the workbench.
2. Create a project by choosing or naming a topic, entering the project name and choosing a knowledge section. Use **Skip to preflight** to check the setup, then create the project.
3. The project lives at `MARS-Research/<topic>/projects/<name>/`. It reads Common and its selected section from the topic's `context/`. Connect models, code, data and evaluation before starting research.

Project management lets you rescan the folder, import Context from a directory or ZIP, and import read-only history from a sibling `runs` folder. The Windows offline launcher stores per-user settings under `%LOCALAPPDATA%\MARS`. See the [Windows offline guide](docs/Windows内网部署.md).

<details><summary>Manual install</summary>

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -e ./mars-core -e ./mars-app
mkdir -p local && cp mars-core/configs/models.example.yaml local/models.yaml
export MARS_MODELS_CONFIG="$PWD/local/models.yaml"
.venv/bin/python -m uvicorn mars_app.main:app --app-dir mars-app/server --host 127.0.0.1 --port 8775
```

</details>

The default address is <http://127.0.0.1:8775>. See the [offline installation guide](mars-deploy/docs/install.md) for Windows and Linux packages.

## Documentation

- [User guide (Chinese)](docs/使用指导书.md) ([PDF](docs/使用指导书.pdf)): install, connect a project, run once, read results
- [Project interface](mars-core/docs/项目接口.md)
- [1.0 release notes](docs/发布/发布说明_1.0.md) · [Changelog](CHANGELOG.md) · [Contributing](CONTRIBUTING.md)

## License

[MIT](LICENSE). Third-party dependencies: [THIRD_PARTY_LICENSES.md](THIRD_PARTY_LICENSES.md).
